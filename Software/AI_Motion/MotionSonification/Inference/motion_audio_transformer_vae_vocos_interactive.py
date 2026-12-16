"""
motion_audio_realtime_gui_6_0.py

Real-time motion -> audio generation with the model trained by motion_audio_transformer_audiovae_vocos_6_0.py,
with a PyQt5 control window.

GUI (PyQt5)
- Audio output device pull-down (all output devices; can be changed while running, the output stream is then re-opened)
- Alpha (motion influence): slider + spin box, 0 .. alpha_max (0 = audio only / null motion, 1 = normal)
- Flow sample steps: slider + spin box
- Sample noise scale: slider + spin box
- Start / Stop buttons: Start opens the audio output stream and starts the producer thread (model generation),
  Stop ends both. The mocap OSC receiver runs as long as the application is open, so the mocap buffer is always current.
- Status line: state, producer step time versus token duration, queue fill, underruns, mocap frame rate
- The values in the window follow changes that arrive via OSC, and OSC messages and the GUI control the same parameters.

OSC control messages (same port as the mocap stream)
    /control/alpha <float>              motion influence, 0 = audio only (null motion), 1 = normal, up to alpha_max
    /control/flow_steps <int>           Euler steps of the flow head (fewer = faster, rougher)
    /control/noise_scale <float>        scale of the initial noise of the flow (lower = less random)
    /control/reset_context [<float>]    re-initialise the audio context from the audio file (optionally at the given time in seconds)

Model: one token per generation step (token_samples / audio_sample_rate seconds), flow-matching head, overlap-add of 2 token long
Hann windowed chunks with a hop of one token. See the training script for the model definition (the classes below must stay identical).
"""

import sys
import math
import numpy as np
import threading
import queue
import time
import traceback
import sounddevice as sd
import torch
import torchaudio
from torch import nn
import torch.nn.functional as F

# osc specific imports
from pythonosc import dispatcher
from pythonosc import osc_server

# vocos specific
from vocos import Vocos

# mocap specific
from common.rotation_utils_numpy import RotationUtilsNumpy as rot_np

# gui specific (imported after torch)
from PyQt5 import QtWidgets, QtCore

# -------------------------------------------------------
# Settings
# -------------------------------------------------------

# compute device
device = 'cuda' if torch.cuda.is_available() else 'cpu'
print(f'using {device} device')

# working directory of the training script (contains results/stat and results/weights)

"""
# Muriel Hibr II
audio_file = "../Training/data/audio/Take2_Hibr_II_HQ_audio_crop_48khz.wav"
audiovae_training_dir = "../Training/results/Muriel_HibrII_audio_vae_vocos_cnn_ld32_kld0.1/"
motion2audio_training_dir = "../Training/results/Muriel_HibrII_motion2audio_vae_vocos_cnn_ld32_kld01_v6.0/"
"""

# Eleni
audio_file = "../Training/data/audio/4_5870821179501060412.wav"
audiovae_training_dir = "../Training/results/Eleni_audio_vae_vocos_cnn_ld32_kld0.1/"
motion2audio_training_dir = "../Training/results/Eleni_motion2audio_vae_vocos_cnn_ld32_kld0.1_v6_0/"


# mocap parameters

mocap_fps = 30 # must be the rate of the incoming OSC stream and the rate used for training
mocap_context_frames = 30 # must be identical to the training (mocap_context_frames)
mocap_joint_count = 23 # must match the skeleton used for training the transformer
mocap_joint_dim = 6 # the transformer works on 6D rotations
mocap_root_joint_index = 0 # root rotation is set to identity (as in the training data)
mocap_pose_dim = mocap_joint_count * mocap_joint_dim

# the incoming OSC messages contain one quaternion per joint; the training data uses (x, y, z, w)
osc_quaternion_order = "xyzw" # "wxyz" or "xyzw": check against your OSC stream

# mocap statistics
mocap_mean_file = motion2audio_training_dir + "stat/mocap_mean.pt"
mocap_std_file = motion2audio_training_dir + "stat/mocap_std.pt"
mocap_std_min = 1e-4 # as in the training

# audio parameters

print(sd.query_devices())

audio_context_start_seconds = 20.0 # position in the audio file that initialises the audio context
audio_output_device = 8 # initially selected output device in the GUI (index as printed above)
audio_sample_rate = 48000
audio_channels = 1

# audio context: number of tokens, must be identical to the training (audio_context_tokens)
audio_context_tokens = 10

# number of most recent tokens (context + new token) that are decoded to audio in every step; a longer context gives a better
# decoded start (zero initial state of the causal decoder) but costs time. Training/offline rendering used audio_context_tokens + 1.
decode_context_tokens = audio_context_tokens + 1

# playback and queue settings (these determine the latency)
play_buffer_divisor = 4 # audio callback block size = token_samples // play_buffer_divisor
playback_latency = 0.05 # requested output latency in seconds ('low' selects the device default)
max_fifo_queue_length = 2 # maximum number of generated tokens waiting for playback
playback_arm_timeout = 1.0 # s: playback starts when the queue is full, or after this time when at least one chunk is available

# OSC parameters
osc_receive_ip = "0.0.0.0"
osc_receive_port = 9007

# live control defaults and GUI ranges
alpha_max = 1.5 # must be identical to the training
initial_alpha = 1.0
flow_sample_steps = 6
sample_noise_scale = 1.0
flow_steps_max = 32 # GUI maximum of the flow sample steps
noise_scale_max = 2.0 # GUI maximum of the sample noise scale

# Vocos pre-trained model
vocos_pretrained_config = "kittn/vocos-mel-48khz-alpha1"

# Audio autoencoder parameters (must be identical to audio_vae_vocos_cnn.py and to the transformer training script)
latent_dim = 32 # latent channels per latent step
vae_conv_channel_counts = [32, 64, 128, 256]
vae_conv_strides = [(2, 1), (2, 2), (2, 1), (2, 2)] # (freq, time)
vae_bottleneck_width = 512
time_downsample = 4 # product of the time strides in vae_conv_strides
vae_audio_mel_count = 8 # mel frames per encoder group = one transformer token
mel_floor = -11.5 # log-mels are clamped to this value before they are fed to the encoder
audio_latent_steps_per_group = vae_audio_mel_count // time_downsample # latent steps per group (2)
audio_dim = latent_dim * audio_latent_steps_per_group # one transformer audio token (64)

# Vocos is the original frozen model (it is not fine-tuned by the autoencoder training)

# audio vae model weights
encoder_weights_file = audiovae_training_dir + "weights/encoder_weights_epoch_400.pt"
decoder_weights_file = audiovae_training_dir + "weights/decoder_weights_epoch_400.pt"

# audio vae latent statistics
audio_latents_mean_file = motion2audio_training_dir + "stat/latents_mean.pt"
audio_latents_std_file = motion2audio_training_dir + "stat/latents_std.pt"
audio_latents_std_min = 1e-4 # as in the training

# Transformer parameters (must be identical to the training script)

transformer_encoder_layer_count = 2
transformer_decoder_layer_count = 4
transformer_head_count = 6
transformer_embed_dim = 192
transformer_ff_dim = 768
transformer_dropout = 0.2 # no effect in eval mode, needed to build the model

flow_head_width = 256
flow_head_depth = 3

# motion2audio transformer model weights
transformer_weights_file = motion2audio_training_dir + "weights/transformer_last.pt" # or transformer_best.pt

# -------------------------------------------------------
# Data Loading Functions
# -------------------------------------------------------

def load_mono(path):
    # (1, N) first channel at audio_sample_rate (same loading as in the training scripts)
    w, sr = torchaudio.load(path)
    if sr != audio_sample_rate:
        w = torchaudio.functional.resample(w, sr, audio_sample_rate)
    return w[0:1].contiguous()

# -------------------------------------------------------
# Model Definitions: audio autoencoder (identical to the training script)
# -------------------------------------------------------

def gn(ch):
    return nn.GroupNorm(8, ch)


class ResBlock2d(nn.Module):
    def __init__(self, ch):
        super().__init__()
        self.net = nn.Sequential(gn(ch), nn.SiLU(), nn.Conv2d(ch, ch, 3, padding=1),
                                 gn(ch), nn.SiLU(), nn.Conv2d(ch, ch, 3, padding=1))
    def forward(self, x):
        return x + self.net(x)


class Encoder(nn.Module):
    def __init__(self, latent_channels, mel_filter_count, channels, strides, width):
        super().__init__()
        self.stem = nn.Conv2d(1, channels[0], 3, padding=1)
        layers, c_in = [], channels[0]
        for c_out, s in zip(channels, strides):
            layers += [ResBlock2d(c_in), gn(c_in), nn.SiLU(), nn.Conv2d(c_in, c_out, 3, stride=s, padding=1)]
            c_in = c_out
        self.down = nn.Sequential(*layers)
        f_red = int(np.prod([s[0] for s in strides]))
        self.flat_ch = channels[-1] * (mel_filter_count // f_red)
        self.head = nn.Sequential(nn.Conv1d(self.flat_ch, width, 3, padding=1), nn.GroupNorm(8, width), nn.SiLU(),
                                  nn.Conv1d(width, width, 3, padding=1), nn.GroupNorm(8, width), nn.SiLU(),
                                  nn.Conv1d(width, 2 * latent_channels, 3, padding=1))
    def forward(self, x): # x: (B,1,F,T)
        h = self.down(self.stem(x))
        h = h.flatten(1, 2)
        mu, raw = self.head(h).chunk(2, dim=1)
        std = F.softplus(raw) + 1e-4
        return mu, std


class FrameGroupNorm(nn.Module):
    def __init__(self, groups, ch):
        super().__init__()
        self.gn = nn.GroupNorm(groups, ch)
    def forward(self, x):
        if x.ndim == 3: # (B,C,T)
            B, C, T = x.shape
            y = self.gn(x.permute(0, 2, 1).reshape(B * T, C, 1))
            return y.reshape(B, T, C).permute(0, 2, 1)
        B, C, Fq, T = x.shape # (B,C,F,T)
        y = self.gn(x.permute(0, 3, 1, 2).reshape(B * T, C, Fq))
        return y.reshape(B, T, C, Fq).permute(0, 2, 3, 1)


def fgn(ch):
    return FrameGroupNorm(8, ch)


class CausalConv1d(nn.Module):
    def __init__(self, c_in, c_out, k=3):
        super().__init__()
        self.k = k
        self.conv = nn.Conv1d(c_in, c_out, k)
        self.streaming = False
        self.cache = None
    def forward(self, x):
        if self.streaming:
            if self.cache is None or self.cache.shape[0] != x.shape[0]:
                self.cache = x.new_zeros(x.shape[0], x.shape[1], self.k - 1)
            x = torch.cat([self.cache, x], dim=-1)
            self.cache = x[..., -(self.k - 1):].detach().clone()
        else:
            x = F.pad(x, (self.k - 1, 0))
        return self.conv(x)


class CausalConv2d(nn.Module):
    def __init__(self, c_in, c_out, k_f=3, k_t=3):
        super().__init__()
        self.k_f, self.k_t = k_f, k_t
        self.conv = nn.Conv2d(c_in, c_out, (k_f, k_t))
        self.streaming = False
        self.cache = None
    def forward(self, x):
        if self.streaming:
            if self.cache is None or self.cache.shape[0] != x.shape[0]:
                self.cache = x.new_zeros(x.shape[0], x.shape[1], x.shape[2], self.k_t - 1)
            x = torch.cat([self.cache, x], dim=-1)
            self.cache = x[..., -(self.k_t - 1):].detach().clone()
        else:
            x = F.pad(x, (self.k_t - 1, 0))
        x = F.pad(x, (0, 0, self.k_f // 2, self.k_f // 2))
        return self.conv(x)


class CausalResBlock2d(nn.Module):
    def __init__(self, ch):
        super().__init__()
        self.net = nn.Sequential(fgn(ch), nn.SiLU(), CausalConv2d(ch, ch),
                                 fgn(ch), nn.SiLU(), CausalConv2d(ch, ch))
    def forward(self, x):
        return x + self.net(x)


class Decoder(nn.Module):
    def __init__(self, latent_channels, mel_filter_count, channels, strides, width):
        super().__init__()
        rc, rs = channels[::-1], strides[::-1]
        f_red = int(np.prod([s[0] for s in strides]))
        self.c0, self.f0 = rc[0], mel_filter_count // f_red
        self.inp = nn.Sequential(CausalConv1d(latent_channels, width), fgn(width), nn.SiLU(),
                                 CausalConv1d(width, width), fgn(width), nn.SiLU(),
                                 CausalConv1d(width, self.c0 * self.f0))
        layers = []
        for i, s in enumerate(rs):
            c_in = rc[i]
            c_out = rc[i + 1] if i + 1 < len(rc) else rc[-1]
            layers += [CausalResBlock2d(c_in), fgn(c_in), nn.SiLU(), nn.Upsample(scale_factor=s, mode="nearest"),
                       CausalConv2d(c_in, c_out)]
        self.up = nn.Sequential(*layers)
        self.out = nn.Sequential(fgn(rc[-1]), nn.SiLU(), CausalConv2d(rc[-1], 1))
    def forward(self, z): # z: (B,Cz,T')
        h = self.inp(z)
        h = h.reshape(h.shape[0], self.c0, self.f0, h.shape[-1])
        return self.out(self.up(h)) # (B,1,F,T)
    def _stateful(self):
        return [m for m in self.modules() if isinstance(m, (CausalConv1d, CausalConv2d))]
    def set_streaming(self, flag):
        for m in self._stateful():
            m.streaming = flag
            m.cache = None
    def reset_state(self):
        for m in self._stateful():
            m.cache = None

# -------------------------------------------------------
# Model Definitions: motion -> audio transformer (identical to the training script)
# -------------------------------------------------------

class PositionalEncoding(nn.Module):
    def __init__(self, dim_model, dropout_p, max_len):
        super().__init__()
        self.dropout = nn.Dropout(dropout_p)

        pos_encoding = torch.zeros(max_len, dim_model)
        positions_list = torch.arange(0, max_len, dtype=torch.float).view(-1, 1)
        division_term = torch.exp(torch.arange(0, dim_model, 2).float() * (-math.log(10000.0)) / dim_model)
        pos_encoding[:, 0::2] = torch.sin(positions_list * division_term)
        pos_encoding[:, 1::2] = torch.cos(positions_list * division_term)

        pos_encoding = pos_encoding.unsqueeze(0)
        self.register_buffer("pos_encoding", pos_encoding)

    def forward(self, token_embedding):
        seq_len = token_embedding.size(1)
        return self.dropout(token_embedding + self.pos_encoding[:, :seq_len, :])

def causal_mask(size, device):
    return torch.triu(torch.full((size, size), float('-inf'), device=device), diagonal=1)

class ControlledDecoderLayer(nn.Module):
    def __init__(self, dim, heads, ff_dim, dropout):
        super().__init__()
        self.dim = dim
        self.norm1 = nn.LayerNorm(dim, elementwise_affine=False)
        self.norm2 = nn.LayerNorm(dim, elementwise_affine=False)
        self.norm3 = nn.LayerNorm(dim, elementwise_affine=False)
        self.self_attn = nn.MultiheadAttention(dim, heads, dropout=dropout, batch_first=True)
        self.cross_attn = nn.MultiheadAttention(dim, heads, dropout=dropout, batch_first=True)
        self.ff = nn.Sequential(nn.Linear(dim, ff_dim), nn.GELU(), nn.Dropout(dropout), nn.Linear(ff_dim, dim))
        self.drop = nn.Dropout(dropout)
        self.ada = nn.Sequential(nn.SiLU(), nn.Linear(dim, 9 * dim))
        nn.init.zeros_(self.ada[1].weight)
        nn.init.zeros_(self.ada[1].bias)
        with torch.no_grad():
            for g in (2, 5, 8):
                self.ada[1].bias[g * dim:(g + 1) * dim] = 1.0

    def forward(self, x, memory, cond, tgt_mask, cross_mask):
        s1, b1, g1, s2, b2, g2, s3, b3, g3 = [t.unsqueeze(1) for t in self.ada(cond).chunk(9, dim=-1)]
        h = self.norm1(x) * (1.0 + s1) + b1
        x = x + g1 * self.drop(self.self_attn(h, h, h, attn_mask=tgt_mask, need_weights=False)[0])
        h = self.norm2(x) * (1.0 + s2) + b2
        x = x + g2 * self.drop(self.cross_attn(h, memory, memory, attn_mask=cross_mask, need_weights=False)[0])
        h = self.norm3(x) * (1.0 + s3) + b3
        x = x + g3 * self.drop(self.ff(h))
        return x

class FlowBlock(nn.Module):
    def __init__(self, width):
        super().__init__()
        self.norm = nn.LayerNorm(width, elementwise_affine=False)
        self.mlp = nn.Sequential(nn.Linear(width, 4 * width), nn.SiLU(), nn.Linear(4 * width, width))
        self.ada = nn.Sequential(nn.SiLU(), nn.Linear(width, 3 * width))
        nn.init.zeros_(self.ada[1].weight)
        nn.init.zeros_(self.ada[1].bias)

    def forward(self, x, c):
        shift, scale, gate = self.ada(c).chunk(3, dim=-1)
        return x + gate * self.mlp(self.norm(x) * (1.0 + scale) + shift)

class FlowHead(nn.Module):
    def __init__(self, token_dim, embed_dim, width, depth):
        super().__init__()
        self.in_x = nn.Linear(token_dim, width)
        self.in_h = nn.Linear(embed_dim, width)
        self.in_c = nn.Linear(embed_dim, width)
        self.register_buffer("t_freqs", 2.0 * math.pi * torch.arange(1, 17, dtype=torch.float32))
        self.t_mlp = nn.Sequential(nn.Linear(32, width), nn.SiLU(), nn.Linear(width, width))
        self.blocks = nn.ModuleList([FlowBlock(width) for _ in range(depth)])
        self.out_norm = nn.LayerNorm(width, elementwise_affine=False)
        self.out_ada = nn.Linear(width, 2 * width)
        self.out = nn.Linear(width, token_dim)
        nn.init.zeros_(self.out_ada.weight)
        nn.init.zeros_(self.out_ada.bias)
        nn.init.zeros_(self.out.weight)
        nn.init.zeros_(self.out.bias)

    def forward(self, x_t, t, h, cond):
        f = t * self.t_freqs
        te = self.t_mlp(torch.cat([torch.sin(f), torch.cos(f)], dim=-1))
        c = self.in_h(h) + self.in_c(cond).unsqueeze(1) + te
        x = self.in_x(x_t)
        for block in self.blocks:
            x = block(x, c)
        shift, scale = self.out_ada(F.silu(c)).chunk(2, dim=-1)
        return self.out(self.out_norm(x) * (1.0 + scale) + shift)

class Transformer(nn.Module):

    def __init__(self, mocap_dim, token_dim, embed_dim, num_heads, num_encoder_layers, num_decoder_layers,
                 ff_dim, dropout_p, pos_encoding_max_length, head_width, head_depth):
        super().__init__()

        self.embed_dim = embed_dim
        self.num_heads = num_heads
        self.token_dim = token_dim
        self.scale = math.sqrt(embed_dim)

        self.mocap2embed = nn.Linear(mocap_dim, embed_dim)
        self.audio2embed = nn.Linear(token_dim, embed_dim)

        self.null_motion = nn.Parameter(torch.randn(embed_dim))
        self.audio_mask_embed = nn.Parameter(torch.randn(embed_dim))

        self.positional_encoder = PositionalEncoding(dim_model=embed_dim, dropout_p=dropout_p, max_len=pos_encoding_max_length)

        enc_layer = nn.TransformerEncoderLayer(d_model=embed_dim, nhead=num_heads, dim_feedforward=ff_dim, dropout=dropout_p,
                                               activation="gelu", batch_first=True, norm_first=True)
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers=num_encoder_layers, norm=nn.LayerNorm(embed_dim),
                                             enable_nested_tensor=False)

        self.decoder_layers = nn.ModuleList([ControlledDecoderLayer(embed_dim, num_heads, ff_dim, dropout_p) for _ in range(num_decoder_layers)])
        self.decoder_norm = nn.LayerNorm(embed_dim)

        self.register_buffer("alpha_freqs", math.pi * torch.arange(1, 17, dtype=torch.float32))
        self.cond_mlp = nn.Sequential(nn.Linear(1 + 2 * 16 + 1, embed_dim), nn.SiLU(), nn.Linear(embed_dim, embed_dim))

        self.head = FlowHead(token_dim, embed_dim, head_width, head_depth)

    def control_features(self, alpha, motion_keep):
        a = alpha[:, None]
        f = a * self.alpha_freqs[None, :]
        return torch.cat([a, torch.sin(f), torch.cos(f), (~motion_keep).float()[:, None]], dim=-1)

    def forward(self, mocap_data, audio_data, alpha, motion_keep=None, audio_mask=None, cross_vis=None):
        B = mocap_data.shape[0]
        dev = mocap_data.device
        if motion_keep is None:
            motion_keep = torch.ones(B, dtype=torch.bool, device=dev)
        if not torch.is_tensor(alpha):
            alpha = torch.full((B,), float(alpha), device=dev)

        mocap_embedded = self.mocap2embed(mocap_data) * self.scale
        mocap_embedded = torch.where(motion_keep[:, None, None], mocap_embedded, self.null_motion.expand_as(mocap_embedded))
        mocap_embedded = self.positional_encoder(mocap_embedded)
        memory = self.encoder(mocap_embedded, mask=causal_mask(mocap_embedded.shape[1], dev))

        audio_embedded = self.audio2embed(audio_data) * self.scale
        if audio_mask is not None:
            audio_embedded = torch.where(audio_mask[..., None], self.audio_mask_embed.expand_as(audio_embedded), audio_embedded)
        x = self.positional_encoder(audio_embedded)

        cross_mask = None
        if cross_vis is not None:
            cm = torch.zeros(cross_vis.shape, device=dev).masked_fill(~cross_vis, float('-inf'))
            cross_mask = cm.repeat_interleave(self.num_heads, dim=0)

        cond = self.cond_mlp(self.control_features(alpha, motion_keep))
        tgt_mask = causal_mask(x.shape[1], dev)
        for layer in self.decoder_layers:
            x = layer(x, memory, cond, tgt_mask, cross_mask)

        return self.decoder_norm(x), cond

    @torch.no_grad()
    def sample_last(self, h, cond, steps, noise_scale=1.0, x0=None, generator=None):
        h_last = h[:, -1:]
        B = h.shape[0]
        if x0 is None:
            x = torch.randn((B, 1, self.token_dim), device=h.device, generator=generator) * noise_scale
        else:
            x = x0.clone()
        dt = 1.0 / steps
        for i in range(steps):
            t = torch.full((B, 1, 1), i * dt, device=h.device)
            x = x + dt * self.head(x, t, h_last, cond)
        return x

# -------------------------------------------------------
# Load Statistics and Audio Data
# -------------------------------------------------------

mocap_mean = torch.load(mocap_mean_file, map_location=device)
mocap_std = torch.load(mocap_std_file, map_location=device).clamp(min=mocap_std_min)
assert mocap_mean.shape[-1] == mocap_pose_dim, "mocap statistics have {} dimensions, expected mocap_joint_count * 6 = {}".format(mocap_mean.shape[-1], mocap_pose_dim)

audio_waveform = load_mono(audio_file)[0]

# -------------------------------------------------------
# Load Models and detect the token grid
# -------------------------------------------------------

vocos = Vocos.from_pretrained(vocos_pretrained_config).to(device).eval()
for _p in vocos.parameters():
    _p.requires_grad = False

def get_mels(wave):
    # wave (B, N) -> log-mels (B, n_mels, T)
    m = vocos.feature_extractor(wave)
    if m.ndim == 4:
        m = m[:, 0]
    return m

def detect_mel_hop():
    fe = vocos.feature_extractor
    hop = getattr(getattr(fe, "mel_spec", None), "hop_length", None)
    if hop is None:
        n1, n2 = audio_sample_rate * 4, audio_sample_rate * 8
        with torch.no_grad():
            f1 = get_mels(torch.zeros(1, n1, device=device)).shape[-1]
            f2 = get_mels(torch.zeros(1, n2, device=device)).shape[-1]
        hop = int(round((n2 - n1) / (f2 - f1)))
    return int(hop)

mel_hop = detect_mel_hop()
token_samples = vae_audio_mel_count * mel_hop # samples per token
token_seconds = token_samples / audio_sample_rate
mocap_frames_per_token = token_samples * mocap_fps / audio_sample_rate

Ta = audio_context_tokens
Tm = mocap_context_frames
decode_context_tokens = int(min(max(decode_context_tokens, 1), Ta + 1))

with torch.no_grad():
    audio_mels_probe = get_mels(torch.zeros(1, token_samples * Ta, device=device))
    audio_mel_filter_count = audio_mels_probe.shape[1]
    probe_wave = vocos.decode(get_mels(torch.zeros(1, token_samples * (Ta + 1), device=device))[:, :, :vae_audio_mel_count * (Ta + 1)])

assert audio_mels_probe.shape[-1] >= vae_audio_mel_count * Ta, "unexpected number of mel frames"
assert probe_wave.shape[-1] >= 2 * token_samples, "decoded waveform is shorter than two tokens"
assert vae_audio_mel_count % time_downsample == 0, "vae_audio_mel_count must be divisible by time_downsample"
assert Tm >= int(math.ceil((Ta - 1) * mocap_frames_per_token)) + 2, "mocap_context_frames too small for audio_context_tokens"

print("mel hop ", mel_hop, " token_samples ", token_samples, " token duration [ms] {:.1f}".format(1000.0 * token_seconds),
      " mocap frames per token {:.3f}".format(mocap_frames_per_token))
print("mel filter count ", audio_mel_filter_count)

encoder = Encoder(latent_dim, audio_mel_filter_count, vae_conv_channel_counts, vae_conv_strides, vae_bottleneck_width).to(device)
decoder = Decoder(latent_dim, audio_mel_filter_count, vae_conv_channel_counts, vae_conv_strides, vae_bottleneck_width).to(device)

encoder.load_state_dict(torch.load(encoder_weights_file, map_location=device))
decoder.load_state_dict(torch.load(decoder_weights_file, map_location=device))

encoder.eval()
decoder.eval()
decoder.set_streaming(False) # offline decoding of the token context with zero initial state (as in the training)

audio_latents_mean = torch.load(audio_latents_mean_file, map_location=device)
audio_latents_std = torch.load(audio_latents_std_file, map_location=device).clamp(min=audio_latents_std_min)
assert audio_latents_mean.shape[-1] == audio_dim, "audio latent statistics have {} dimensions, expected {}".format(audio_latents_mean.shape[-1], audio_dim)

transformer = Transformer(
    mocap_dim=mocap_pose_dim,
    token_dim=audio_dim,
    embed_dim=transformer_embed_dim,
    num_heads=transformer_head_count,
    num_encoder_layers=transformer_encoder_layer_count,
    num_decoder_layers=transformer_decoder_layer_count,
    ff_dim=transformer_ff_dim,
    dropout_p=transformer_dropout,
    pos_encoding_max_length=max(Ta, Tm),
    head_width=flow_head_width,
    head_depth=flow_head_depth
).to(device)

transformer.load_state_dict(torch.load(transformer_weights_file, map_location=device))
transformer.eval() # no dropout during inference

print("transformer parameters: ", sum(p.numel() for p in transformer.parameters()))

# -------------------------------------------------------
# Audio Token Helper Functions
# -------------------------------------------------------

def normalize_tokens(tokens):
    return (tokens - audio_latents_mean) / audio_latents_std

def denormalize_tokens(tokens_norm):
    return tokens_norm * audio_latents_std + audio_latents_mean

@torch.no_grad()
def encode_mels_to_tokens(mels):
    # mels (B, n_mels, T), T a multiple of vae_audio_mel_count -> deterministic tokens (B, G, audio_dim)
    mels = mels.clamp(min=mel_floor)
    B, n_mels, T = mels.shape
    G = T // vae_audio_mel_count
    grouped = mels[:, :, :G * vae_audio_mel_count].reshape(B, n_mels, G, vae_audio_mel_count).permute(0, 2, 1, 3).reshape(B * G, 1, n_mels, vae_audio_mel_count)
    mu, std = encoder(grouped)
    return mu.reshape(B, G, audio_dim)

@torch.no_grad()
def decode_tokens_to_mels(tokens):
    # tokens (B, G, audio_dim) -> mels (B, n_mels, G * vae_audio_mel_count); the tokens are concatenated along time
    # into one latent timeline that is decoded offline (zero initial state) by the causal decoder, as in the training
    B, G, _ = tokens.shape
    z = tokens.reshape(B, G, latent_dim, audio_latent_steps_per_group).permute(0, 2, 1, 3).reshape(B, latent_dim, G * audio_latent_steps_per_group)
    return decoder(z)[:, 0]

@torch.no_grad()
def init_audio_context(start_seconds):
    # Ta normalised tokens (1, Ta, audio_dim) from the audio file, start aligned to the token grid
    start = int(start_seconds * audio_sample_rate) // token_samples * token_samples
    start = max(0, min(start, audio_waveform.shape[0] - Ta * token_samples))
    wave = audio_waveform[start:start + Ta * token_samples].reshape(1, -1).float().to(device)
    mels = get_mels(wave)[:, :, :vae_audio_mel_count * Ta]
    return normalize_tokens(encode_mels_to_tokens(mels))

def make_visibility(g):
    # causal visibility (1, Ta, Tm): audio position i (token g - Ta + 1 + i) may only see the mocap frames that exist at the end of
    # its token (same formula as get_mocap_window of the training script; g is a running token counter)
    pos = g - Ta + 2 + np.arange(Ta, dtype=np.int64)
    me = ((g + 1) * token_samples * mocap_fps) // audio_sample_rate
    me_i = (pos * token_samples * mocap_fps) // audio_sample_rate
    vis_count = np.minimum(me_i - (me - Tm), Tm)
    vis = np.arange(Tm, dtype=np.int64)[None, :] < vis_count[:, None]
    return torch.from_numpy(vis).unsqueeze(0).to(device)

@torch.no_grad()
def generate_token(ctx, mocap_window, g, alpha, flow_steps, noise_scale):
    """One generation step. ctx (1, Ta, audio_dim) normalised tokens, mocap_window (Tm, pose_dim) raw 6D rotations.
    Returns the new context (the Ta newest tokens including the new one) and the audio chunk (2 * token_samples samples, not windowed)."""
    m_in = ((mocap_window.to(torch.float32) - mocap_mean.reshape(1, -1)) / mocap_std.reshape(1, -1)).unsqueeze(0)
    vis = make_visibility(g)
    a = torch.full((1,), float(alpha), device=device)
    keep = torch.full((1,), float(alpha) > 0.0, dtype=torch.bool, device=device)

    h, cond = transformer(m_in, ctx, a, keep, None, vis)
    new = transformer.sample_last(h, cond, int(flow_steps), float(noise_scale))
    seq = torch.cat([ctx, new], dim=1) # (1, Ta + 1, audio_dim)

    mels = decode_tokens_to_mels(denormalize_tokens(seq[:, -decode_context_tokens:]))
    wave = vocos.decode(mels).reshape(-1)[-2 * token_samples:]

    return seq[:, 1:].clone(), wave.detach().cpu().numpy().astype(np.float32)

# =========================================================
# Shared State
# =========================================================

audio_queue = queue.Queue(maxsize=max_fifo_queue_length) # generated audio chunks waiting for playback
export_audio_buffer = [] # played audio blocks (exported as wav when the application is closed)

mocap_lock = threading.Lock() # protects input_mocap_sequence
mocap_frames_received = 0 # diagnostics: total number of OSC mocap frames received

class ControlState:
    """Live parameters, set by OSC messages and by the GUI, read by the producer thread."""
    def __init__(self):
        self.lock = threading.Lock()
        self.alpha = float(initial_alpha)
        self.flow_steps = int(flow_sample_steps)
        self.noise_scale = float(sample_noise_scale)
        self.reset_requested = False
        self.reset_start_seconds = audio_context_start_seconds

    def set_alpha(self, address, *args):
        with self.lock:
            self.alpha = float(np.clip(float(args[0]), 0.0, alpha_max))

    def set_flow_steps(self, address, *args):
        with self.lock:
            self.flow_steps = int(max(1, int(args[0])))

    def set_noise_scale(self, address, *args):
        with self.lock:
            self.noise_scale = float(max(0.0, float(args[0])))

    def request_reset(self, address, *args):
        with self.lock:
            if len(args) > 0:
                self.reset_start_seconds = float(args[0])
            self.reset_requested = True

    def values(self):
        # current parameter values (does not touch the reset flag), used by the GUI
        with self.lock:
            return self.alpha, self.flow_steps, self.noise_scale

    def snapshot(self):
        with self.lock:
            reset = self.reset_requested
            self.reset_requested = False
            return self.alpha, self.flow_steps, self.noise_scale, reset, self.reset_start_seconds

control = ControlState()

# =========================================================
# Motion Capture Receiver
# =========================================================

class MocapReceiver:
    """Receives mocap OSC messages and writes them directly into the shared rolling mocap buffer
    (input_mocap_sequence), so that the producer always sees the newest mocap_context_frames frames.
    The same server also receives the /control/... messages."""

    def __init__(self, ip, port):
        self.ip, self.port = ip, port
        self.dispatcher = dispatcher.Dispatcher()
        self.dispatcher.map("/mocap/0/joint/rot_local", self.updateMocapBuffer)
        self.dispatcher.map("/control/alpha", control.set_alpha)
        self.dispatcher.map("/control/flow_steps", control.set_flow_steps)
        self.dispatcher.map("/control/noise_scale", control.set_noise_scale)
        self.dispatcher.map("/control/reset_context", control.request_reset)
        self.server = osc_server.ThreadingOSCUDPServer((self.ip, self.port), self.dispatcher)
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def join(self):
        if self.thread is not None:
            self.thread.join(timeout=2.0)

    def updateMocapBuffer(self, address, *args):
        """OSC handler: converts one mocap frame to a 6D pose and appends it to the rolling buffer."""
        global input_mocap_sequence, mocap_frames_received

        mocap_frame = np.asarray(args, dtype=np.float32).reshape((mocap_joint_count, 4))

        # to (x, y, z, w) and unit length
        if osc_quaternion_order == "wxyz":
            mocap_frame = mocap_frame[:, [1, 2, 3, 0]]
        mocap_frame = mocap_frame / np.maximum(np.linalg.norm(mocap_frame, axis=-1, keepdims=True), 1e-8)

        # set root rotation to identity
        mocap_frame[mocap_root_joint_index, :] = np.array((0.0, 0.0, 0.0, 1.0), dtype=np.float32)

        # quaternions -> 6D rotations, flattened to (mocap_pose_dim,)
        mocap_frame = np.asarray(rot_np.quat_to_r6d(mocap_frame), dtype=np.float32).reshape(-1)

        mocap_frame = torch.from_numpy(mocap_frame).to(device)

        # drop the oldest frame, append the newest one
        with mocap_lock:
            input_mocap_sequence = torch.cat([input_mocap_sequence[1:], mocap_frame.unsqueeze(0)], dim=0)
            mocap_frames_received += 1

# =========================================================
# Init Mocap and Audio Context
# =========================================================

identity_pose_6d = np.asarray(rot_np.quat_to_r6d(np.tile(np.array((0.0, 0.0, 0.0, 1.0), dtype=np.float32), (mocap_joint_count, 1))), dtype=np.float32).reshape(-1)
input_mocap_sequence = torch.from_numpy(np.tile(identity_pose_6d, (Tm, 1))).to(device) # identity pose until mocap arrives

print("input_mocap_sequence s ", input_mocap_sequence.shape)

audio_context = init_audio_context(audio_context_start_seconds)
print("audio_context s ", audio_context.shape)

token_counter = 100000 # running token index (only its phase relative to the mocap frame grid matters)

# warm-up (GPU kernels, cudnn autotune): a few steps whose results are discarded
_ctx_warm = audio_context.clone()
for _i in range(3):
    _ctx_warm, _ = generate_token(_ctx_warm, input_mocap_sequence, token_counter + _i, initial_alpha, flow_sample_steps, sample_noise_scale)
if device == 'cuda':
    torch.cuda.synchronize()

# =========================================================
# Audio Producer Thread
# =========================================================

producer_step_ms = 0.0 # running mean of the producer step time (for the GUI)
producer_error = "" # last error of the producer thread (for the GUI)

def producer_thread(stop_event):
    """Generates one token (2 token long audio chunk) whenever the short audio queue needs it, always from the newest mocap buffer."""
    global audio_context, token_counter, producer_step_ms, producer_error
    step_times = []

    try:
        while not stop_event.is_set():
            if audio_queue.full():
                time.sleep(0.001) # avoid busy-waiting, but react quickly when the callback has consumed a chunk
                continue

            start = time.perf_counter()

            alpha, flow_steps, noise_scale, reset, reset_start = control.snapshot()
            if reset:
                audio_context = init_audio_context(reset_start)
                print("audio context re-initialised at {:.2f} s".format(reset_start))

            # snapshot of the newest mocap frames (the OSC handler does the rolling)
            with mocap_lock:
                mocap_snapshot = input_mocap_sequence.clone()

            audio_context, chunk = generate_token(audio_context, mocap_snapshot, token_counter, alpha, flow_steps, noise_scale)
            token_counter += 1

            audio_queue.put(chunk)

            # diagnostics: the step time must stay well below the token duration
            step_ms = 1000.0 * (time.perf_counter() - start)
            producer_step_ms = step_ms if producer_step_ms == 0.0 else 0.9 * producer_step_ms + 0.1 * step_ms
            step_times.append(step_ms)
            if len(step_times) == 50:
                print("producer step {:.1f} ms (mean of 50), token duration {:.1f} ms, alpha {:.2f}, flow steps {}, mocap frames received {}, underruns {}".format(
                    float(np.mean(step_times)), 1000.0 * token_seconds, alpha, flow_steps, mocap_frames_received, underrun_count))
                step_times = []
    except Exception:
        producer_error = traceback.format_exc()
        traceback.print_exc()
        stop_event.set()

# =========================================================
# Audio Callback (playback)
# =========================================================

# Overlap-add state, maintained across audio_callback calls:
# every generated chunk is 2 tokens long and is windowed with a periodic Hann window (hop = 1 token: the windows sum to 1).
# ola_buffer holds the not yet finished part of the overlapping chunks, ready_samples holds finished samples that have not been
# played yet (allows any callback block size).
audio_window_size = 2 * token_samples
audio_window_offset = token_samples
hann_window_np = (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(audio_window_size) / audio_window_size)).astype(np.float32)
ola_buffer = np.zeros(audio_window_size, dtype=np.float32)
ready_samples = np.zeros(0, dtype=np.float32)
underrun_count = 0
playback_armed = False # the callback outputs silence until the queue has been prefilled
playback_arm_deadline = 0.0

play_buffer_size = max(64, token_samples // play_buffer_divisor)

print("token_samples ", token_samples)
print("play_buffer_size ", play_buffer_size)
print("max_fifo_queue_length ", max_fifo_queue_length)

def reset_playback_state():
    """Clears the queue and the overlap-add state. Must only be called while the output stream is closed."""
    global ola_buffer, ready_samples, underrun_count, playback_armed, playback_arm_deadline
    while True:
        try:
            audio_queue.get_nowait()
        except queue.Empty:
            break
    ola_buffer = np.zeros(audio_window_size, dtype=np.float32)
    ready_samples = np.zeros(0, dtype=np.float32)
    underrun_count = 0
    playback_armed = False
    playback_arm_deadline = time.time() + playback_arm_timeout

def audio_callback(out_data, frames, time_info, status):
    """Overlap-add from audio_queue to the output: every chunk is windowed and added at the current position,
    after which audio_window_offset finished samples are released and the buffer is shifted by one hop."""
    global ola_buffer, ready_samples, underrun_count, playback_armed

    if status:
        print("audio callback status:", status)

    if not playback_armed:
        if audio_queue.full() or (time.time() > playback_arm_deadline and not audio_queue.empty()):
            playback_armed = True
        else:
            out_data[:] = 0.0
            return

    while ready_samples.shape[0] < frames:

        try:
            chunk = audio_queue.get_nowait() * hann_window_np
        except queue.Empty:
            chunk = np.zeros(audio_window_size, dtype=np.float32) # output silence for this hop
            underrun_count += 1

        ola_buffer += chunk

        # release one hop of finished samples and shift the overlap buffer
        ready_samples = np.concatenate([ready_samples, ola_buffer[:audio_window_offset]])
        ola_buffer = np.concatenate([ola_buffer[audio_window_offset:], np.zeros(audio_window_offset, dtype=np.float32)])

    output = ready_samples[:frames]
    ready_samples = ready_samples[frames:]

    out_data[:, 0] = output
    export_audio_buffer.append(output.copy())

# =========================================================
# Audio Engine: start / stop of the generation and of the output stream
# =========================================================

class AudioEngine:
    """Owns the producer thread and the output stream. start() and stop() can be called repeatedly."""

    def __init__(self):
        self.stream = None
        self.producer = None
        self.stop_event = threading.Event()
        self.running = False
        self.device = None
        self.last_error = ""

    def _open_stream(self):
        self.stream = sd.OutputStream(
            samplerate=audio_sample_rate,
            device=self.device,
            channels=audio_channels,
            callback=audio_callback,
            blocksize=play_buffer_size,
            latency=playback_latency
        )
        self.stream.start()
        print("stream latency [s]: {}, blocksize: {}".format(self.stream.latency, self.stream.blocksize))

    def _close_stream(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                traceback.print_exc()
            self.stream = None

    def start(self, device_index):
        if self.running:
            return True
        global producer_error
        self.device = device_index
        self.last_error = ""
        producer_error = ""
        reset_playback_state()
        self.stop_event = threading.Event()
        try:
            self._open_stream()
        except Exception as e:
            self.last_error = "Could not open the audio output device: {}".format(e)
            self._close_stream()
            return False
        self.producer = threading.Thread(target=producer_thread, args=(self.stop_event,), daemon=True)
        self.producer.start()
        self.running = True
        return True

    def stop(self):
        if not self.running:
            return
        self.stop_event.set()
        if self.producer is not None:
            self.producer.join(timeout=3.0)
            self.producer = None
        self._close_stream()
        reset_playback_state()
        self.running = False

    def set_device(self, device_index):
        """Selects another output device; while running the output stream is re-opened (short gap, the generation continues)."""
        self.device = device_index
        if not self.running:
            return True
        self._close_stream()
        try:
            self._open_stream()
        except Exception as e:
            self.last_error = "Could not open the audio output device: {}".format(e)
            self.stop()
            return False
        return True

    def producer_alive(self):
        return self.producer is not None and self.producer.is_alive()

def export_audio():
    # Save streamed audio to WAV
    if len(export_audio_buffer) > 0:
        export_audio_buffer_np = np.concatenate(export_audio_buffer, axis=0)
        export_audio_buffer_tensor = torch.from_numpy(export_audio_buffer_np).unsqueeze(0)
        torchaudio.save("audio_export.wav", export_audio_buffer_tensor, audio_sample_rate)
        print("saved audio_export.wav")

# =========================================================
# GUI (PyQt5)
# =========================================================

def list_output_devices():
    """(index, label) of all audio devices that can output at least audio_channels channels."""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    result = []
    for idx, d in enumerate(devices):
        if d['max_output_channels'] >= audio_channels:
            result.append((idx, "{}: {} [{}]".format(idx, d['name'], hostapis[d['hostapi']]['name'])))
    return result

class SliderSpin(QtWidgets.QWidget):
    """A horizontal slider and a spin box that show and edit the same value. valueChanged is emitted with the new value (float)."""
    valueChanged = QtCore.pyqtSignal(float)

    def __init__(self, minimum, maximum, step, decimals, value, parent=None):
        super().__init__(parent)
        self._min = float(minimum)
        self._step = float(step)

        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setRange(0, int(round((maximum - minimum) / step)))

        self.spin = QtWidgets.QDoubleSpinBox()
        self.spin.setRange(minimum, maximum)
        self.spin.setSingleStep(step)
        self.spin.setDecimals(decimals)
        self.spin.setMinimumWidth(80)

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.spin)

        self.setValue(value)
        self.slider.valueChanged.connect(self._on_slider)
        self.spin.valueChanged.connect(self._on_spin)

    def _on_slider(self, position):
        value = self._min + position * self._step
        self.spin.blockSignals(True)
        self.spin.setValue(value)
        self.spin.blockSignals(False)
        self.valueChanged.emit(float(self.spin.value()))

    def _on_spin(self, value):
        self.slider.blockSignals(True)
        self.slider.setValue(int(round((value - self._min) / self._step)))
        self.slider.blockSignals(False)
        self.valueChanged.emit(float(value))

    def setValue(self, value):
        """Sets the value without emitting valueChanged."""
        self.slider.blockSignals(True)
        self.spin.blockSignals(True)
        self.spin.setValue(value)
        self.slider.setValue(int(round((self.spin.value() - self._min) / self._step)))
        self.slider.blockSignals(False)
        self.spin.blockSignals(False)

    def value(self):
        return float(self.spin.value())

    def isBusy(self):
        # True while the user is dragging the slider or typing in the spin box
        return self.slider.isSliderDown() or self.spin.hasFocus()

class MainWindow(QtWidgets.QMainWindow):

    def __init__(self, engine, receiver):
        super().__init__()
        self.engine = engine
        self.receiver = receiver
        self.last_frame_count = mocap_frames_received
        self.last_frame_time = time.time()
        self.mocap_fps_estimate = 0.0

        self.setWindowTitle("Motion to Audio")
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main_layout = QtWidgets.QVBoxLayout(central)

        # parameters
        form = QtWidgets.QFormLayout()

        self.device_combo = QtWidgets.QComboBox()
        self.device_combo.setMinimumWidth(420)
        self.devices = list_output_devices()
        for idx, label in self.devices:
            self.device_combo.addItem(label, idx)
        self.select_initial_device()
        form.addRow("Audio output device", self.device_combo)

        alpha, steps, noise = control.values()
        self.alpha_ctrl = SliderSpin(0.0, alpha_max, 0.01, 2, alpha)
        self.steps_ctrl = SliderSpin(1, flow_steps_max, 1, 0, steps)
        self.noise_ctrl = SliderSpin(0.0, noise_scale_max, 0.01, 2, noise)
        form.addRow("Alpha (motion influence)", self.alpha_ctrl)
        form.addRow("Flow sample steps", self.steps_ctrl)
        form.addRow("Sample noise scale", self.noise_ctrl)
        main_layout.addLayout(form)

        # start / stop
        button_layout = QtWidgets.QHBoxLayout()
        self.start_button = QtWidgets.QPushButton("Start")
        self.stop_button = QtWidgets.QPushButton("Stop")
        self.stop_button.setEnabled(False)
        button_layout.addWidget(self.start_button)
        button_layout.addWidget(self.stop_button)
        main_layout.addLayout(button_layout)

        # status
        self.state_label = QtWidgets.QLabel("Stopped")
        self.perf_label = QtWidgets.QLabel("")
        self.mocap_label = QtWidgets.QLabel("")
        for label in (self.state_label, self.perf_label, self.mocap_label):
            main_layout.addWidget(label)

        # connections
        self.device_combo.currentIndexChanged.connect(self.on_device_changed)
        self.alpha_ctrl.valueChanged.connect(lambda v: control.set_alpha("gui", v))
        self.steps_ctrl.valueChanged.connect(lambda v: control.set_flow_steps("gui", int(round(v))))
        self.noise_ctrl.valueChanged.connect(lambda v: control.set_noise_scale("gui", v))
        self.start_button.clicked.connect(self.on_start)
        self.stop_button.clicked.connect(self.on_stop)

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update_status)
        self.timer.start(200)

        self.update_status()

    def select_initial_device(self):
        index = self.device_combo.findData(audio_output_device)
        if index < 0:
            default_output = sd.default.device[1]
            index = self.device_combo.findData(default_output) if default_output is not None and default_output >= 0 else -1
        if index >= 0:
            self.device_combo.setCurrentIndex(index)

    def current_device(self):
        return self.device_combo.currentData()

    def show_error(self, message):
        self.state_label.setText("Error: " + message.strip().splitlines()[-1] if message.strip() else "Error")
        QtWidgets.QMessageBox.critical(self, "Motion to Audio", message)

    def on_start(self):
        if self.current_device() is None:
            self.show_error("No audio output device available.")
            return
        if not self.engine.start(self.current_device()):
            self.show_error(self.engine.last_error)
        self.update_buttons()

    def on_stop(self):
        self.engine.stop()
        self.update_buttons()

    def on_device_changed(self, index):
        if index < 0:
            return
        if not self.engine.set_device(self.current_device()):
            self.show_error(self.engine.last_error)
        self.update_buttons()

    def update_buttons(self):
        running = self.engine.running
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)

    def update_status(self):
        # the producer thread has ended by itself (error): stop the engine and report
        if self.engine.running and not self.engine.producer_alive():
            message = producer_error if producer_error else "The generation thread has stopped."
            self.engine.stop()
            self.update_buttons()
            self.show_error(message)

        # follow parameter changes that arrive via OSC
        alpha, steps, noise = control.values()
        for ctrl, value in ((self.alpha_ctrl, alpha), (self.steps_ctrl, steps), (self.noise_ctrl, noise)):
            if not ctrl.isBusy() and abs(ctrl.value() - value) > 1e-6:
                ctrl.setValue(value)

        # status lines
        now = time.time()
        if now - self.last_frame_time >= 1.0:
            self.mocap_fps_estimate = (mocap_frames_received - self.last_frame_count) / (now - self.last_frame_time)
            self.last_frame_count = mocap_frames_received
            self.last_frame_time = now

        if self.engine.running:
            self.state_label.setText("Running")
            self.perf_label.setText("Producer step {:.1f} ms (token {:.1f} ms) | queue {}/{} | underruns {}".format(
                producer_step_ms, 1000.0 * token_seconds, audio_queue.qsize(), max_fifo_queue_length, underrun_count))
        else:
            if not self.state_label.text().startswith("Error"):
                self.state_label.setText("Stopped")
            self.perf_label.setText("Token duration {:.1f} ms".format(1000.0 * token_seconds))
        self.mocap_label.setText("Mocap frames received {} ({:.1f} fps)".format(mocap_frames_received, self.mocap_fps_estimate))

    def closeEvent(self, event):
        self.timer.stop()
        self.engine.stop()
        if self.receiver is not None:
            try:
                self.receiver.stop()
                self.receiver.join()
            except Exception:
                traceback.print_exc()
        export_audio()
        event.accept()

# =========================================================
# Main Runtime
# =========================================================

if __name__ == "__main__":

    app = QtWidgets.QApplication(sys.argv)

    # the mocap / control OSC server runs as long as the application is open
    mocap_receiver = None
    try:
        mocap_receiver = MocapReceiver(osc_receive_ip, osc_receive_port)
        mocap_receiver.start()
    except Exception as e:
        traceback.print_exc()
        QtWidgets.QMessageBox.warning(None, "Motion to Audio", "The OSC server could not be started on port {}:\n{}\n\nNo mocap data will be received.".format(osc_receive_port, e))
        mocap_receiver = None

    audio_engine = AudioEngine()

    window = MainWindow(audio_engine, mocap_receiver)
    window.show()

    sys.exit(app.exec_())
