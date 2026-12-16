"""
motion_audio_transformer_audiovae_vocos.py
"""

import os, math, time, csv, json
import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader
import torch.nn.functional as F
import matplotlib.pyplot as plt

import torchaudio
from vocos import Vocos

from common import utils
from common import bvh_tools as bvh
from common import fbx_tools as fbx
from common import npz_tools as npz
from common import mocap_tools as mocap
from common.rotation_utils_numpy import RotationUtilsNumpy as rot_np
from common.pose_renderer import PoseRenderer

torch.manual_seed(0)
np.random.seed(0)

# -------------------------------------------------------------------------------------------------
# Compute Device
# -------------------------------------------------------------------------------------------------

device = 'cuda' if torch.cuda.is_available() else 'cpu'
print('Using {} device'.format(device))

for _d in ("results/stat", "results/weights", "results/histories", "results/anims", "results/audio"):
    os.makedirs(_d, exist_ok=True)

# -------------------------------------------------------------------------------------------------
# Mocap Settings
# -------------------------------------------------------------------------------------------------

"""
# Muriel Double Bind
mocap_data_path = "data/mocap/"
mocap_data_files = ["Muriel_Take1_double_Bind.npz"]                  # TODO: check file name
mocap_topology_files = ["data/configs/XSensLive_config.json"]    # TODO: topology json, one per file (None for bvh / fbx)
mocap_valid_ranges = [[288, 10313]]    
"""

"""
# Muriel Hibr II
mocap_data_path = "data/mocap/"
mocap_data_files = ["Muriel_Take2_Hibr_II.npz"]                  # TODO: check file name
mocap_topology_files = ["data/configs/XSensLive_config.json"]    # TODO: topology json, one per file (None for bvh / fbx)
mocap_valid_ranges = [[273, 7197]]    
"""

"""
# Muriel RO 37 4 1
mocap_data_path = "data/mocap/"
mocap_data_files = ["Muriel_Take3_RO_37-4-1.npz"]                  # TODO: check file name
mocap_topology_files = ["data/configs/XSensLive_config.json"]    # TODO: topology json, one per file (None for bvh / fbx)
mocap_valid_ranges = [[561, 7985]]    
"""

# Muriel Blumen Baile
mocap_data_path = "data/mocap/"
mocap_data_files = ["Muriel_Take4_Blumen_Baile.npz"]                  # TODO: check file name
mocap_topology_files = ["data/configs/XSensLive_config.json"]    # TODO: topology json, one per file (None for bvh / fbx)
mocap_valid_ranges = [[358, 3361]]    

"""
# Elenie
mocap_data_path = "data/mocap/"
mocap_data_files = ["Eline_Session-002.npz"]                  # TODO: check file name
mocap_topology_files = ["data/configs/XSensLive_config.json"]    # TODO: topology json, one per file (None for bvh / fbx)
mocap_valid_ranges = [[389, 25080]]                           # TODO: re-check for the .npz data, [-1, -1] = whole file
"""

mocap_pos_scale = 1.0
mocap_fps = 30
mocap_context_frames = 30 # mocap frames visible to the model (shorter than before: less room for memorisation)
load_mocap_stat = False # must be False when the rotation representation or the mocap data has changed
mocap_mean_file = "results/stat/mocap_mean.pt"
mocap_std_file = "results/stat/mocap_std.pt"
mocap_std_min = 1e-4

# -------------------------------------------------------------------------------------------------
# Audio Settings
# -------------------------------------------------------------------------------------------------

"""
# Muriel Double Bind
audio_data_path = "data/audio/"
audio_data_files = ["Take1__double_Bind_HQ_audio_crop_48khz.wav"]
audio_valid_ranges = [[-1, -1]] # seconds
"""

"""
# Muriel Hibr II
audio_data_path = "data/audio/"
audio_data_files = ["Take2_Hibr_II_HQ_audio_crop_48khz.wav"]
audio_valid_ranges = [[-1, -1]] # seconds
"""

"""
# Muriel RO 37 4 1
audio_data_path = "data/audio/"
audio_data_files = ["Take3_RO_37-4-1_HQ_audio_crop_48khz.wav"]
audio_valid_ranges = [[-1, -1]] # seconds
"""

# Muriel Blumen Baile
audio_data_path = "data/audio/"
audio_data_files = ["Take4_Blumen_Baile_HQ_audio_crop_48khz.wav"]
audio_valid_ranges = [[-1, -1]] # seconds

"""
# Eleni
audio_data_path = "data/audio/"
audio_data_files = ["4_5870821179501060412.wav"]
audio_valid_ranges = [[2.71, 825.75]] # seconds
"""

audio_sample_rate = 48000

load_audio_latents_stat = False # must be False after the audio autoencoder has changed
audio_latents_mean_file = "results/stat/latents_mean.pt"
audio_latents_std_file = "results/stat/latents_std.pt"

load_token_timeline_cache = False # must be False after the audio autoencoder or the audio data has changed
token_timeline_cache_file = "results/stat/token_timeline_raw.pt"
token_encode_chunk = 256 # tokens per encoder chunk when building the timeline
token_encode_margin = 2 # context tokens on both sides of a chunk (removes STFT edge effects)

# -------------------------------------------------------------------------------------------------
# Audio Autoencoder Settings (must be identical to audio_vae_vocos_cnn.py used for training the weights)
# -------------------------------------------------------------------------------------------------

vocos_pretrained_config = "kittn/vocos-mel-48khz-alpha1" # frozen, NOT fine-tuned by the autoencoder training

latent_dim = 32 # latent channels per latent step
vae_conv_channel_counts = [32, 64, 128, 256]
vae_conv_strides = [(2, 1), (2, 2), (2, 1), (2, 2)]  # (freq, time)
vae_bottleneck_width = 512
time_downsample = 4 # product of the time strides in vae_conv_strides
audio_mel_count_vae = 8 # mel frames per encoder group = one transformer token
mel_floor = -11.5 # log-mels are clamped to this value before they are fed to the encoder
audio_latent_steps_per_group = audio_mel_count_vae // time_downsample # latent steps per group (2)
audio_dim = latent_dim * audio_latent_steps_per_group # one transformer audio token (64)

"""
# Muriel Double Bind
encoder_weights_file = "results/Muriel_DoubleBind_audio_vae_vocos_cnn_ld32_kld0.1/weights/encoder_weights_epoch_400.pt"
decoder_weights_file = "results/Muriel_DoubleBind_audio_vae_vocos_cnn_ld32_kld0.1/weights/decoder_weights_epoch_400.pt"
"""

"""
# Muriel Hibr II
encoder_weights_file = "results/Muriel_HibrII_audio_vae_vocos_cnn_ld32_kld0.1/weights/encoder_weights_epoch_400.pt"
decoder_weights_file = "results/Muriel_HibrII_audio_vae_vocos_cnn_ld32_kld0.1/weights/decoder_weights_epoch_400.pt"
"""

"""
# Muriel RO 37 4 1
encoder_weights_file = "results/Muriel_RO37-4-1_audio_vae_vocos_cnn_ld32_kld0.1/weights/encoder_weights_epoch_400.pt"
decoder_weights_file = "results/Muriel_RO37-4-1_audio_vae_vocos_cnn_ld32_kld0.1/weights/decoder_weights_epoch_400.pt"
"""

# Muriel Blumen Baile
encoder_weights_file = "results/Muriel_Blumen_Baile_audio_vae_vocos_cnn_ld32_kld0.1/weights/encoder_weights_epoch_400.pt"
decoder_weights_file = "results/Muriel_Blumen_Baile_audio_vae_vocos_cnn_ld32_kld0.1/weights/decoder_weights_epoch_400.pt"

"""
# Eleni
encoder_weights_file = "results/Eleni_audio_vae_vocos_cnn_ld32_kld0.1/weights/encoder_weights_epoch_400.pt"
decoder_weights_file = "/results/Eleni_audio_vae_vocos_cnn_ld32_kld0.1/weights/decoder_weights_epoch_400.pt"
"""

audio_context_tokens = 10 # Ta: audio tokens the decoder sees (about 0.8 s for a 480 sample hop)

# -------------------------------------------------------------------------------------------------
# Dataset Settings
# -------------------------------------------------------------------------------------------------

rollout_steps = 12 # R: training rollout length in tokens; the first step is teacher forced, later steps feed back own samples
freerun_steps = 30 # length of the closed-loop diagnostic in tokens
token_stride = 1 # stride (tokens) between training windows
batch_size = 128
test_percentage = 0.1
split_block_seconds = 20.0 # contiguous blocks that are assigned completely to train or test
split_seed = 1

# -------------------------------------------------------------------------------------------------
# Model Settings
# -------------------------------------------------------------------------------------------------

transformer_encoder_layer_count = 2
transformer_decoder_layer_count = 4
transformer_head_count = 6
transformer_embed_dim = 192
transformer_ff_dim = 768
transformer_dropout = 0.2

flow_head_width = 256
flow_head_depth = 3
flow_feedback_steps = 4 # Euler steps of the sample that is fed back during training rollouts
flow_sample_steps = 6 # Euler steps for evaluation and inference
sample_noise_scale = 1.0 # scale of the initial noise at inference (lower = less random)

# -------------------------------------------------------------------------------------------------
# Control Settings (motion influence alpha)
# -------------------------------------------------------------------------------------------------

alpha_max = 1.5 # largest trained / usable alpha (> 1 exaggerates the motion influence); 1.0 disables extrapolation
p_null_motion = 0.25 # fraction of samples with null motion (alpha = 0), trained against the true velocity
p_alpha_one = 0.20 # fraction of samples with motion and alpha = 1 exactly
p_alpha_zero = 0.15 # fraction of samples with motion present and alpha = 0 (must ignore the motion)
                    # the remaining samples draw alpha uniformly from [0, alpha_max]

# training-time corruption of the audio context
audio_corrupt_prob = 0.3 # fraction of samples whose audio context is corrupted
audio_noise_max = 0.3 # max std of Gaussian noise on the normalised audio tokens
audio_mask_max = 0.3 # max fraction of masked audio tokens

# mocap augmentation (training only)
mocap_aug_noise = 0.15 # max std of Gaussian noise on the normalised mocap
mocap_aug_joint_drop = 0.05 # probability that a joint is set to its mean rotation

# -------------------------------------------------------------------------------------------------
# Training Settings
# -------------------------------------------------------------------------------------------------

learning_rate = 2e-4
weight_decay = 0.05
warmup_epochs = 2
min_lr_ratio = 0.05
grad_clip_norm = 1.0
epochs = 200
early_stop_patience = 0 # epochs without improvement of the selection metric (0 = off)
selection_metric = "null" # "motion": fm_motion, "null": fm_null, "sum": fm_motion + fm_null
eval_ensemble = 4 # samples for the mean estimate in the log
freerun_interval = 5 # epochs between the closed-loop diagnostics

train_model = True
load_weights = False
transformer_load_weights_path = None # e.g. "results/weights/transformer_best.pt"
best_weights_file = "results/weights/transformer_best.pt"
last_weights_file = "results/weights/transformer_last.pt"
model_save_interval = 25 # additional numbered checkpoints

# -------------------------------------------------------------------------------------------------
# Inference Settings
# -------------------------------------------------------------------------------------------------

inference_alphas = [0.0, 0.5, 1.0, alpha_max]
inference_render_ramp = True # additionally render a ramp alpha: 0 -> alpha_max over the excerpt
test_mocap_start_times = [20, 240, 480, 780] # seconds
test_mocap_duration = 20 # seconds

# -------------------------------------------------------------------------------------------------
# Mocap Visualisation Settings
# -------------------------------------------------------------------------------------------------

view_ele = 0.0
view_azi = -90.0
view_line_width = 1.0
view_size = 4.0

# -------------------------------------------------------------------------------------------------
# Load Data - Mocap
# -------------------------------------------------------------------------------------------------

bvh_tools = bvh.BVH_Tools()
fbx_tools = fbx.FBX_Tools()
npz_tools = npz.NPZ_Tools()
mocap_tools = mocap.Mocap_Tools()

def remove_root_motion(mocap_data, root_joint_index):
    motion = mocap_data["motion"]
    motion["pos_local"][:, root_joint_index, :] = 0.0
    motion["rot_local"][:, root_joint_index, :] = np.array((0.0, 0.0, 0.0, 1.0))

def load_mocap_file(file_name, topology_file, valid_range, data_path=None):
    # returns a mocap dictionary with skeleton and motion["rot_local"] (F, J, 6) as 6D rotations
    path = os.path.join(mocap_data_path if data_path is None else data_path, file_name)
    ext = os.path.splitext(file_name)[1].lower()
    use_range = valid_range[0] >= 0 and valid_range[1] > 0

    def crop(motion, keys):
        if use_range:
            for key in keys:
                motion[key] = motion[key][valid_range[0]:valid_range[1], ...]

    if ext == ".npz":
        if topology_file is None:
            raise ValueError("NPZ file {} requires a topology json file in mocap_topology_files".format(file_name))
        npz_data, topo_data = npz_tools.load(path, topology_file)
        mocap_data = mocap_tools.npz_to_mocap(npz_data, topo_data, mocap_fps)[0] # first skeleton only

        motion = mocap_data["motion"]
        mocap_data["skeleton"]["offsets"] = mocap_data["skeleton"]["offsets"] * mocap_pos_scale
        motion["pos_local"] = motion["pos_local"] * mocap_pos_scale

        crop(motion, ["pos_local", "rot_local"])

        root_joint_index = mocap_data["skeleton"]["joints"].index(mocap_data["skeleton"]["root"])
        remove_root_motion(mocap_data, root_joint_index)

    elif ext in (".bvh", ".fbx"):
        if ext == ".bvh":
            mocap_data = mocap_tools.bvh_to_mocap(bvh_tools.load(path))
        else:
            mocap_data = mocap_tools.fbx_to_mocap(fbx_tools.load(path))[0] # first skeleton only

        motion = mocap_data["motion"]
        mocap_data["skeleton"]["offsets"] = mocap_data["skeleton"]["offsets"] * mocap_pos_scale
        motion["pos_local"] = motion["pos_local"] * mocap_pos_scale
        crop(motion, ["pos_local", "rot_local_euler"])

        mocap_data["skeleton"]["offsets"][0, 0] = 0.0
        mocap_data["skeleton"]["offsets"][0, 2] = 0.0

        if ext == ".bvh":
            motion["rot_local"] = mocap_tools.euler_to_quat_bvh(motion["rot_local_euler"], mocap_data["rot_sequence"])
        else:
            motion["rot_local"] = mocap_tools.euler_to_quat(motion["rot_local_euler"], mocap_data["rot_sequence"])
        root_joint_index = mocap_data["skeleton"]["joints"].index(mocap_data["skeleton"]["root"])
        motion["rot_local"][:, root_joint_index, :] = np.array((0.0, 0.0, 0.0, 1.0))
    else:
        raise ValueError("Unsupported mocap format: {}".format(file_name))

    motion["rot_local"] = np.asarray(rot_np.quat_to_r6d(motion["rot_local"]), dtype=np.float32)

    return mocap_data

if len(mocap_topology_files) != len(mocap_data_files):
    raise ValueError("mocap_topology_files must have the same length as mocap_data_files")

mocap_all_data = [load_mocap_file(f, t, r) for f, t, r in zip(mocap_data_files, mocap_topology_files, mocap_valid_ranges)]

mocap_skeleton = mocap_all_data[0]["skeleton"]

offsets = mocap_skeleton["offsets"].astype(np.float32)
parents = mocap_skeleton["parents"]
children = mocap_skeleton["children"]
mocap_root_joint_index = mocap_skeleton["joints"].index(mocap_skeleton["root"])

mocap_motion = mocap_all_data[0]["motion"]["rot_local"]

joint_count = mocap_motion.shape[1]
joint_dim = mocap_motion.shape[2]
assert joint_dim == 6, "expected 6D rotations"
pose_dim = joint_count * joint_dim
mocap_dim = pose_dim

print("joint_count ", joint_count, " joint_dim ", joint_dim, " pose_dim ", pose_dim)

def get_edge_list(children):
    edge_list = []
    for parent_joint_index in range(len(children)):
        for child_joint_index in children[parent_joint_index]:
            edge_list.append([parent_joint_index, child_joint_index])
    return edge_list

edge_list = get_edge_list(children)
poseRenderer = PoseRenderer(edge_list)

if load_mocap_stat == True:
    mocap_mean = torch.load(mocap_mean_file).to(device)
    mocap_std = torch.load(mocap_std_file).to(device)
else:
    mocap_sequences_concat = [mocap_data["motion"]["rot_local"].reshape(-1, pose_dim) for mocap_data in mocap_all_data]
    mocap_sequences_concat = np.concatenate(mocap_sequences_concat, axis=0)

    mocap_mean = torch.from_numpy(np.mean(mocap_sequences_concat, axis=0, keepdims=True)).to(dtype=torch.float32)
    mocap_std = torch.from_numpy(np.std(mocap_sequences_concat, axis=0, keepdims=True)).to(dtype=torch.float32)

    torch.save(mocap_mean, mocap_mean_file)
    torch.save(mocap_std, mocap_std_file)

    mocap_mean = mocap_mean.to(device)
    mocap_std = mocap_std.to(device)

mocap_std = mocap_std.clamp(min=mocap_std_min)

def normalize_mocap(x):
    return (x - mocap_mean) / mocap_std

# -------------------------------------------------------------------------------------------------
# Load Data - Audio
# -------------------------------------------------------------------------------------------------

def load_mono(path):
    w, sr = torchaudio.load(path)
    if sr != audio_sample_rate:
        w = torchaudio.functional.resample(w, sr, audio_sample_rate)
    return w[0:1].contiguous()

audio_all_data = []

for audio_data_file, audio_valid_range in zip(audio_data_files, audio_valid_ranges):

    audio_data = load_mono(audio_data_path + audio_data_file)
    print("audio_data s ", audio_data.shape, " valid range [s] ", audio_valid_range)

    if audio_valid_range[0] > 0 and audio_valid_range[1] > 0:
        audio_valid_range_sample = [int(audio_valid_range[0] * audio_sample_rate), int(audio_valid_range[1] * audio_sample_rate)]
    else:
        audio_valid_range_sample = [0, audio_data.shape[-1]]

    audio_data = audio_data[:, audio_valid_range_sample[0]:audio_valid_range_sample[1]]
    print("audio_data cropped s ", audio_data.shape)

    audio_all_data.append(audio_data)

if len(audio_all_data) != len(mocap_all_data):
    raise ValueError("audio_data_files and mocap_data_files must have the same length")

# -------------------------------------------------------------------------------------------------
# Load Vocos (frozen, original weights) and detect the token grid
# -------------------------------------------------------------------------------------------------

vocos = Vocos.from_pretrained(vocos_pretrained_config).to(device)
vocos.eval()
for _p in vocos.parameters():
    _p.requires_grad = False

def get_mels(wave):
    # wave (B, N) -> log-mels (B, n_mels, T)
    m = vocos.feature_extractor(wave)
    if m.ndim == 4:
        m = m[:, 0]
    return m

def vocos_decode(mels):
    return vocos.decode(mels)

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
token_samples = audio_mel_count_vae * mel_hop # samples per token
token_seconds = token_samples / audio_sample_rate
tokens_per_second = audio_sample_rate / token_samples
mocap_frames_per_token = token_samples * mocap_fps / audio_sample_rate

with torch.no_grad():
    audio_mels_probe = get_mels(torch.zeros(1, token_samples * audio_context_tokens, device=device))
    audio_mel_filter_count = audio_mels_probe.shape[1]
    probe_wave = vocos_decode(get_mels(torch.zeros(1, token_samples * (audio_context_tokens + 1), device=device))[:, :, :audio_mel_count_vae * (audio_context_tokens + 1)])

assert audio_mels_probe.shape[-1] >= audio_mel_count_vae * audio_context_tokens, "unexpected number of mel frames"
assert probe_wave.shape[-1] >= 2 * token_samples, "decoded waveform is shorter than two tokens"
assert audio_mel_count_vae % time_downsample == 0, "audio_mel_count_vae must be divisible by time_downsample"
assert mocap_context_frames >= int(math.ceil((audio_context_tokens - 1) * mocap_frames_per_token)) + 2, \
    "mocap_context_frames ({}) too small for audio_context_tokens ({}): every audio position needs at least one visible mocap frame".format(mocap_context_frames, audio_context_tokens)

print("mel hop ", mel_hop, " token_samples ", token_samples, " token duration [ms] {:.1f}".format(1000.0 * token_seconds),
      " mocap frames per token {:.3f}".format(mocap_frames_per_token))
print("mel frames for a Ta window ", audio_mels_probe.shape[-1], " decoded samples for Ta+1 tokens ", probe_wave.shape[-1], " expected about ", token_samples * (audio_context_tokens + 1))

# -------------------------------------------------------------------------------------------------
# Load Audio Autoencoder (identical to audio_vae_vocos_cnn.py)
# -------------------------------------------------------------------------------------------------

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
    @staticmethod
    def reparameterize(mu, std):
        return mu + std * torch.randn_like(std)

class FrameGroupNorm(nn.Module):
    """GroupNorm computed independently for every time step: required for causal streaming."""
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

class Decoder(nn.Module): # causal, streaming-capable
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
    def forward(self, z):
        h = self.inp(z)
        h = h.reshape(h.shape[0], self.c0, self.f0, h.shape[-1])
        return self.out(self.up(h))
    def _stateful(self):
        return [m for m in self.modules() if isinstance(m, (CausalConv1d, CausalConv2d))]
    def set_streaming(self, flag):
        for m in self._stateful():
            m.streaming = flag
            m.cache = None
    def reset_state(self):
        for m in self._stateful():
            m.cache = None

encoder = Encoder(latent_dim, audio_mel_filter_count, vae_conv_channel_counts, vae_conv_strides, vae_bottleneck_width).to(device)
decoder = Decoder(latent_dim, audio_mel_filter_count, vae_conv_channel_counts, vae_conv_strides, vae_bottleneck_width).to(device)

encoder.load_state_dict(torch.load(os.path.abspath(encoder_weights_file), map_location=device))
decoder.load_state_dict(torch.load(os.path.abspath(decoder_weights_file), map_location=device))

encoder.eval()
decoder.eval()
decoder.set_streaming(False)

for _p in list(encoder.parameters()) + list(decoder.parameters()):
    _p.requires_grad = False

print("params enc/dec:", [sum(p.numel() for p in m.parameters()) for m in (encoder, decoder)])

def encode_mels_to_tokens(mels, sample=False):
    # mels: (B, mel_filter_count, T) with T a multiple of audio_mel_count_vae -> tokens (B, G, audio_dim)
    mels = mels.clamp(min=mel_floor)
    B, n_mels, T = mels.shape
    G = T // audio_mel_count_vae
    grouped = mels[:, :, :G * audio_mel_count_vae].reshape(B, n_mels, G, audio_mel_count_vae).permute(0, 2, 1, 3).reshape(B * G, 1, n_mels, audio_mel_count_vae)
    mu, std = encoder(grouped)
    z = Encoder.reparameterize(mu, std) if sample else mu
    return z.reshape(B, G, audio_dim)

def decode_tokens_to_mels(tokens):
    # tokens: (G, audio_dim) or (B, G, audio_dim) -> mels (B, mel_filter_count, G * audio_mel_count_vae)
    if tokens.ndim == 2:
        tokens = tokens.unsqueeze(0)
    B, G, _ = tokens.shape
    z = tokens.reshape(B, G, latent_dim, audio_latent_steps_per_group).permute(0, 2, 1, 3).reshape(B, latent_dim, G * audio_latent_steps_per_group)
    return decoder(z)[:, 0]

@torch.no_grad()
def verify_autoencoder():
    wave = audio_all_data[0][:, :token_samples * audio_context_tokens].to(device)
    mels = get_mels(wave)[:, :, :audio_mel_count_vae * audio_context_tokens].clamp(min=mel_floor)
    tokens = encode_mels_to_tokens(mels, sample=False)
    assert tokens.shape == (1, audio_context_tokens, audio_dim), "unexpected token shape {}".format(tuple(tokens.shape))
    mels_hat = decode_tokens_to_mels(tokens)
    assert mels_hat.shape == mels.shape, "decoded mel shape {} != mel shape {}".format(tuple(mels_hat.shape), tuple(mels.shape))
    print("autoencoder check: tokens {} | mel L1 reconstruction error {:.4f} (mel std {:.4f})".format(
        tuple(tokens.shape), F.l1_loss(mels_hat, mels).item(), mels.std().item()))

verify_autoencoder()

# -------------------------------------------------------------------------------------------------
# Token timeline: audio encoded once on the global token grid (token g = samples [g * token_samples, (g + 1) * token_samples))
# -------------------------------------------------------------------------------------------------

@torch.no_grad()
def build_raw_token_timeline(waveform):
    # waveform (N,) -> (G, audio_dim) with G = N // token_samples. Chunk starts are multiples of token_samples, hence of the
    # mel hop, so the mel frames of a chunk are aligned with the global mel frames; margins remove the STFT edge effects
    G = waveform.shape[0] // token_samples
    out = []
    for g0 in range(0, G, token_encode_chunk):
        g1 = min(g0 + token_encode_chunk, G)
        m0 = min(token_encode_margin, g0)
        m1 = min(token_encode_margin, G - g1)
        seg = waveform[(g0 - m0) * token_samples:(g1 + m1) * token_samples].unsqueeze(0).to(device)
        mels = get_mels(seg)
        f0 = m0 * audio_mel_count_vae
        mels = mels[:, :, f0:f0 + (g1 - g0) * audio_mel_count_vae]
        out.append(encode_mels_to_tokens(mels, sample=False)[0].cpu())
        print("token timeline: tokens ", g1, " of ", G)
    return torch.cat(out, dim=0)

if load_token_timeline_cache and os.path.exists(token_timeline_cache_file):
    raw_timelines = torch.load(token_timeline_cache_file)
    print("loaded token timeline cache ", token_timeline_cache_file)
else:
    raw_timelines = [build_raw_token_timeline(a[0]) for a in audio_all_data]
    torch.save(raw_timelines, token_timeline_cache_file)

if load_audio_latents_stat == True:
    audio_latents_mean = torch.load(audio_latents_mean_file).to(device)
    audio_latents_std = torch.load(audio_latents_std_file).to(device)
else:
    all_tokens = torch.cat([b.reshape(-1, audio_dim) for b in raw_timelines], dim=0)
    audio_latents_mean = all_tokens.mean(dim=0, keepdim=True)
    audio_latents_std = all_tokens.std(dim=0, keepdim=True)
    torch.save(audio_latents_mean, audio_latents_mean_file)
    torch.save(audio_latents_std, audio_latents_std_file)
    audio_latents_mean = audio_latents_mean.to(device)
    audio_latents_std = audio_latents_std.to(device)
    del all_tokens

audio_latents_std = audio_latents_std.clamp(min=1e-4)

def normalize_tokens(tokens):
    return (tokens - audio_latents_mean) / audio_latents_std

def denormalize_tokens(tokens_norm):
    return tokens_norm * audio_latents_std + audio_latents_mean

# -------------------------------------------------------------------------------------------------
# Dataset: concatenated normalised mocap and token timelines on the device, windows are gathered on the fly
# -------------------------------------------------------------------------------------------------
# A window is defined by an anchor token g (local to the session): the decoder input are the tokens g-Ta+1 .. g, the targets
# (position i predicts token i+1) are g-Ta+2 .. g+1. The mocap window ends at the last mocap frame that exists at the end of token g.

Ta = audio_context_tokens
Tm = mocap_context_frames
n_ahead = max(rollout_steps, freerun_steps)

bank_sessions = [normalize_tokens(b.to(device)) for b in raw_timelines]
mocap_sessions = [normalize_mocap(torch.from_numpy(m["motion"]["rot_local"].reshape(-1, pose_dim)).to(torch.float32).to(device)) for m in mocap_all_data]
del raw_timelines

token_bank = torch.cat(bank_sessions, dim=0)        # (G_total, audio_dim) normalised
mocap_norm_all = torch.cat(mocap_sessions, dim=0)   # (N_total, pose_dim) normalised

def np_mocap_end(g):
    # number of mocap frames that exist at the end of token g (frame index < result)
    return ((g + 1) * token_samples * mocap_fps) // audio_sample_rate

rows = []
token_offset = 0
mocap_offset = 0
for sI in range(len(bank_sessions)):
    Gs = bank_sessions[sI].shape[0]
    Ns = mocap_sessions[sI].shape[0]
    g = np.arange(Gs, dtype=np.int64)
    me = np_mocap_end(g)
    me_last = np_mocap_end(g + n_ahead - 1)
    valid = (g >= Ta - 1) & (me - Tm >= 0) & (g + n_ahead <= Gs - 1) & (me_last <= Ns)
    ids = g[valid][::token_stride]
    print("session ", sI, " tokens ", Gs, " mocap frames ", Ns, " windows ", len(ids))
    for gl in ids:
        rows.append((gl, token_offset, mocap_offset))
    token_offset += Gs
    mocap_offset += Ns

win_table = np.array(rows, dtype=np.int64) # (W, 3): local anchor token, token offset, mocap offset
win_anchor_global = win_table[:, 0] + win_table[:, 1]

def make_block_split():
    n = len(win_table)
    block_windows = max(1, int(split_block_seconds * tokens_per_second / token_stride))
    block_id = np.arange(n) // block_windows
    n_blocks = int(block_id.max()) + 1
    if n_blocks < 3:
        raise ValueError("too little data for a block split: reduce split_block_seconds")
    n_test_blocks = max(1, int(round(test_percentage * n_blocks)))
    rng = np.random.RandomState(split_seed)
    test_blocks = rng.choice(n_blocks, n_test_blocks, replace=False)
    is_test = np.isin(block_id, test_blocks)

    test_a = win_anchor_global[is_test]
    train_a = win_anchor_global[~is_test]

    # purge train windows whose audio or mocap span overlaps a test window
    purge_tokens = Ta + n_ahead + int(math.ceil(Tm / mocap_frames_per_token)) + 2
    pos = np.searchsorted(test_a, train_a)
    left = test_a[np.clip(pos - 1, 0, len(test_a) - 1)]
    right = test_a[np.clip(pos, 0, len(test_a) - 1)]
    dist = np.minimum(np.abs(train_a - left), np.abs(train_a - right))
    keep_train = dist >= purge_tokens

    return win_table[~is_test][keep_train], win_table[is_test]

train_rows, test_rows = make_block_split()
print("train windows ", len(train_rows), " test windows ", len(test_rows))

train_loader = DataLoader(torch.from_numpy(train_rows), batch_size=batch_size, shuffle=True, drop_last=True)
test_loader = DataLoader(torch.from_numpy(test_rows), batch_size=batch_size, shuffle=False)
freerun_rows = torch.from_numpy(test_rows[::max(1, len(test_rows) // 64)][:64])

ar_Ta = torch.arange(Ta, device=device)
ar_Tm = torch.arange(Tm, device=device)

def bank_tokens(start):
    # start (B,) global token index -> tokens start .. start + Ta - 1 (B, Ta, audio_dim)
    return token_bank[start[:, None] + ar_Ta[None, :]]

def get_mocap_window(src, moff, gk):
    # src (N, pose_dim) normalised mocap; moff (B,) offset into src; gk (B,) local anchor token
    # returns the mocap window (B, Tm, pose_dim) and the causal visibility mask (B, Ta, Tm): position i may only see the
    # mocap frames that exist at the end of its token
    me = torch.div((gk + 1) * token_samples * mocap_fps, audio_sample_rate, rounding_mode='floor')
    idx = (moff + me)[:, None] - Tm + ar_Tm[None, :]
    x = src[idx]
    pos = gk[:, None] - Ta + 2 + ar_Ta[None, :]
    me_i = torch.div(pos * token_samples * mocap_fps, audio_sample_rate, rounding_mode='floor')
    vis_count = me_i - (me[:, None] - Tm)
    vis = ar_Tm[None, None, :] < vis_count[:, :, None]
    return x, vis

tab0 = torch.from_numpy(win_table[:4]).to(device)
x_dbg, vis_dbg = get_mocap_window(mocap_norm_all, tab0[:, 2], tab0[:, 0])
print("window check: mocap ", tuple(x_dbg.shape), " visibility ", tuple(vis_dbg.shape), " min visible frames per position ", int(vis_dbg.sum(-1).min().item()))

# -------------------------------------------------------------------------------------------------
# Model
# -------------------------------------------------------------------------------------------------
# BEGIN MODEL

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
    """Pre-norm decoder layer with adaptive layer norm: the control vector gives shift, scale and a residual gate for the
    self-attention, cross-attention (motion path) and feed-forward sub-blocks."""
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
    """Predicts the flow-matching velocity of the next audio token. x_t = (1 - t) * x0 + t * x1 with x0 ~ N(0, I), x1 = data token,
    velocity target x1 - x0. Conditioned on the hidden state of the transformer body and on the control vector."""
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
        # x_t (B, L, token_dim), t (B, L, 1), h (B, L, embed_dim), cond (B, embed_dim)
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
        # mocap_data (B, Tm, mocap_dim), audio_data (B, Ta, token_dim), alpha (B,) or float,
        # motion_keep (B,) bool (False: motion replaced by the null embedding), audio_mask (B, Ta) bool (True: masked token),
        # cross_vis (B, Ta, Tm) bool: mocap frames each audio position may attend to
        # returns the hidden states (B, Ta, embed_dim) and the control embedding (B, embed_dim)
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
        # samples the next token from the last position: Euler integration of the flow from noise (t = 0) to data (t = 1)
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

# END MODEL

transformer = Transformer(mocap_dim=mocap_dim,
                          token_dim=audio_dim,
                          embed_dim=transformer_embed_dim,
                          num_heads=transformer_head_count,
                          num_encoder_layers=transformer_encoder_layer_count,
                          num_decoder_layers=transformer_decoder_layer_count,
                          ff_dim=transformer_ff_dim,
                          dropout_p=transformer_dropout,
                          pos_encoding_max_length=max(Ta, Tm),
                          head_width=flow_head_width,
                          head_depth=flow_head_depth).to(device)

print(transformer)
print("transformer parameters: ", sum(p.numel() for p in transformer.parameters()))

if load_weights and transformer_load_weights_path:
    transformer.load_state_dict(torch.load(transformer_load_weights_path, map_location=device))

# -------------------------------------------------------------------------------------------------
# Training
# -------------------------------------------------------------------------------------------------

decay_params = [p for n, p in transformer.named_parameters() if p.ndim >= 2]
no_decay_params = [p for n, p in transformer.named_parameters() if p.ndim < 2]
optimizer = torch.optim.AdamW([{"params": decay_params, "weight_decay": weight_decay},
                               {"params": no_decay_params, "weight_decay": 0.0}], lr=learning_rate)

def lr_at_epoch(epoch):
    warm = min(1.0, (epoch + 1) / max(1, warmup_epochs))
    cosine = 0.5 * (1.0 + math.cos(math.pi * epoch / max(1, epochs)))
    return learning_rate * warm * (min_lr_ratio + (1.0 - min_lr_ratio) * cosine)

def sample_control(B):
    # alpha (B,) float and motion_keep (B,) bool; constant for the whole rollout of a sample
    u = torch.rand(B, device=device)
    alpha = torch.rand(B, device=device) * alpha_max
    alpha = torch.where(u < p_alpha_one + p_alpha_zero, torch.ones_like(alpha), alpha)
    alpha = torch.where(u < p_alpha_zero, torch.zeros_like(alpha), alpha)
    null = torch.rand(B, device=device) < p_null_motion
    alpha = torch.where(null, torch.zeros_like(alpha), alpha)
    return alpha, ~null

def corrupt_audio(tokens):
    B, T, _ = tokens.shape
    active = (torch.rand(B, device=device) < audio_corrupt_prob).float()
    noise_std = torch.rand(B, device=device) * audio_noise_max * active
    mask_ratio = torch.rand(B, device=device) * audio_mask_max * active
    noisy = tokens + torch.randn_like(tokens) * noise_std[:, None, None]
    mask = torch.rand(B, T, device=device) < mask_ratio[:, None]
    return noisy, mask

def augment_mocap(x):
    B, T, _ = x.shape
    std = torch.rand(B, 1, 1, device=device) * mocap_aug_noise
    x = x + torch.randn_like(x) * std
    if mocap_aug_joint_drop > 0.0:
        keep = (torch.rand(B, 1, joint_count, 1, device=device) >= mocap_aug_joint_drop).float()
        x = (x.reshape(B, T, joint_count, joint_dim) * keep).reshape(B, T, pose_dim)
    return x

def unpack_rows(tab):
    tab = tab.to(device)
    gl, toff, moff = tab[:, 0], tab[:, 1], tab[:, 2]
    return gl, toff, moff, gl + toff

def train_batch(tab):
    gl, toff, moff, ga = unpack_rows(tab)
    B = gl.shape[0]
    alpha, keep = sample_control(B)
    blend = torch.where(keep, alpha, torch.ones_like(alpha))[:, None, None]
    zero_alpha = torch.zeros_like(alpha)
    zero_keep = torch.zeros_like(keep)

    ctx = bank_tokens(ga - Ta + 1)
    total = 0.0

    for k in range(rollout_steps):
        xm, vis = get_mocap_window(mocap_norm_all, moff, gl + k)
        xm = augment_mocap(xm)
        ctx_in, amask = corrupt_audio(ctx)

        h, cond = transformer(xm, ctx_in, alpha, keep, amask, vis)

        x1 = bank_tokens(ga - Ta + 2 + k) # targets: position i predicts token (g + k - Ta + 2 + i)
        x0 = torch.randn_like(x1)
        t = torch.rand((B, Ta, 1), device=device)
        x_t = (1.0 - t) * x0 + t * x1
        v_true = x1 - x0

        v = transformer.head(x_t, t, h, cond)

        with torch.no_grad():
            transformer.eval()
            h0, cond0 = transformer(xm, ctx_in, zero_alpha, zero_keep, amask, vis) # audio-only field
            v0 = transformer.head(x_t, t, h0, cond0)
            transformer.train()
        v_target = v0 + blend * (v_true - v0)

        loss = F.mse_loss(v, v_target)

        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(transformer.parameters(), grad_clip_norm)
        optimizer.step()

        total = total + loss.detach()

        new = transformer.sample_last(h.detach(), cond.detach(), flow_feedback_steps) # own token fed back
        ctx = torch.cat([ctx[:, 1:], new], dim=1)

    return (total / rollout_steps).item()

@torch.no_grad()
def eval_batch(tab):
    transformer.eval()
    gl, toff, moff, ga = unpack_rows(tab)
    B = gl.shape[0]

    ctx = bank_tokens(ga - Ta + 1)
    tgt = bank_tokens(ga - Ta + 2)
    xm, vis = get_mocap_window(mocap_norm_all, moff, gl)
    shift = max(1, B // 2)
    xm_s = torch.roll(xm, shifts=shift, dims=0)
    vis_s = torch.roll(vis, shifts=shift, dims=0)

    gen = torch.Generator(device=device)
    gen.manual_seed(1234)
    x0 = torch.randn(tgt.shape, device=device, generator=gen)
    t = torch.rand((B, Ta, 1), device=device, generator=gen)
    x_t = (1.0 - t) * x0 + t * tgt
    v_true = tgt - x0

    ones = torch.ones(B, device=device)
    zeros = torch.zeros(B, device=device)
    keep_t = torch.ones(B, dtype=torch.bool, device=device)
    keep_f = torch.zeros(B, dtype=torch.bool, device=device)

    modes = {"null": (xm, vis, zeros, keep_f),
             "motion": (xm, vis, ones, keep_t),
             "alpha0": (xm, vis, zeros, keep_t),
             "shuffled": (xm_s, vis_s, ones, keep_t)}

    out = {}
    hs = {}
    for name, (xm_, vis_, a_, k_) in modes.items():
        h, cond = transformer(xm_, ctx, a_, k_, None, vis_)
        v = transformer.head(x_t, t, h, cond)
        out["fm_" + name] = F.mse_loss(v, v_true).item()
        hs[name] = (h, cond)

    last_in = ctx[:, -1]
    last_tgt = tgt[:, -1]
    out["persist_mse"] = F.mse_loss(last_in, last_tgt).item()
    out["mean0_mse"] = last_tgt.pow(2).mean().item()

    for name in ("null", "motion"):
        h, cond = hs[name]
        g2 = torch.Generator(device=device)
        g2.manual_seed(99)
        samples = [transformer.sample_last(h, cond, flow_sample_steps, 1.0, generator=g2) for _ in range(eval_ensemble)]
        out["mean_est_" + name] = F.mse_loss(torch.stack(samples).mean(0)[:, 0], last_tgt).item()

    x0_last = x0[:, -1:]
    for name, a in (("a0", 0.0), ("a1", 1.0), ("amax", alpha_max)):
        al = torch.full((B,), float(a), device=device)
        h_r, c_r = transformer(xm, ctx, al, keep_t, None, vis)
        h_s, c_s = transformer(xm_s, ctx, al, keep_t, None, vis_s)
        s_r = transformer.sample_last(h_r, c_r, flow_sample_steps, x0=x0_last)
        s_s = transformer.sample_last(h_s, c_s, flow_sample_steps, x0=x0_last)
        out["sens_" + name] = (s_r - s_s).abs().mean().item()

    transformer.train()
    return out

def mean_dicts(dicts):
    return {key: float(np.mean([d[key] for d in dicts])) for key in dicts[0].keys()}

def evaluate(loader):
    return mean_dicts([eval_batch(tab) for tab in loader])

@torch.no_grad()
def free_run_stats(tab, alphas=(0.0, 1.0)):
    # closed loop: only the first context is real, afterwards the model feeds on its own samples (real motion all the time)
    transformer.eval()
    gl, toff, moff, ga = unpack_rows(tab)
    B = gl.shape[0]
    L = freerun_steps
    real = token_bank[ga[:, None] + 1 + torch.arange(L, device=device)[None, :]] # tokens g+1 .. g+L
    result = {}
    for a in alphas:
        alpha = torch.full((B,), float(a), device=device)
        keep = torch.full((B,), a > 0.0, dtype=torch.bool, device=device)
        ctx = bank_tokens(ga - Ta + 1)
        gen_tokens = []
        for k in range(L):
            xm, vis = get_mocap_window(mocap_norm_all, moff, gl + k)
            h, cond = transformer(xm, ctx, alpha, keep, None, vis)
            new = transformer.sample_last(h, cond, flow_sample_steps)
            gen_tokens.append(new)
            ctx = torch.cat([ctx[:, 1:], new], dim=1)
        gen = torch.cat(gen_tokens, dim=1)
        tag = "a1" if a == 1.0 else ("a0" if a == 0.0 else "a{:g}".format(a))
        result["fr_std_ratio_" + tag] = (gen.std(dim=1).mean() / real.std(dim=1).mean()).item()
        half = L // 2
        d_gen = (gen[:, half + 1:] - gen[:, half:-1]).abs().mean()
        d_real = (real[:, half + 1:] - real[:, half:-1]).abs().mean()
        result["fr_late_delta_ratio_" + tag] = (d_gen / d_real).item()
    transformer.train()
    return result

def save_history_csv(history, csv_file_name):
    keys = list(history.keys())
    with open(csv_file_name, 'w') as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=keys, delimiter=',', lineterminator='\n')
        writer.writeheader()
        for row in range(len(history[keys[0]])):
            writer.writerow({key: history[key][row] for key in keys})

def save_history_plot(history, image_file_name):
    groups = [("Flow-matching loss (test, paired noise)", ["train", "fm_null", "fm_motion", "fm_alpha0", "fm_shuffled"]),
              ("MSE of the mean estimate (last position)", ["persist_mse", "mean0_mse", "mean_est_null", "mean_est_motion"]),
              ("Motion sensitivity (same noise)", ["sens_a0", "sens_a1", "sens_amax"]),
              ("Free run: variation ratio (1 = like real audio)", ["fr_std_ratio_a0", "fr_std_ratio_a1", "fr_late_delta_ratio_a0", "fr_late_delta_ratio_a1"])]
    fig, axes = plt.subplots(2, 2, figsize=(14, 8))
    for ax, (title, keys) in zip(axes.reshape(-1), groups):
        for key in keys:
            if key in history:
                ax.plot(range(len(history[key])), history[key], label=key)
        ax.set_title(title); ax.set_xlabel("Epochs"); ax.legend(fontsize=7)
    plt.tight_layout()
    plt.savefig(image_file_name)
    plt.show()

def selection_value(ev):
    if selection_metric == "null":
        return ev["fm_null"]
    if selection_metric == "sum":
        return ev["fm_motion"] + ev["fm_null"]
    return ev["fm_motion"]

def train():
    history = {}
    best_value = float("inf")
    best_epoch = -1

    for epoch in range(epochs):
        start = time.time()
        lr = lr_at_epoch(epoch)
        for group in optimizer.param_groups:
            group["lr"] = lr

        transformer.train()
        train_loss = float(np.mean([train_batch(tab) for tab in train_loader]))

        ev = evaluate(test_loader)
        ev["train"] = train_loss
        ev["lr"] = lr

        fr_keys = ["fr_std_ratio_a0", "fr_late_delta_ratio_a0", "fr_std_ratio_a1", "fr_late_delta_ratio_a1"]
        if epoch % freerun_interval == 0:
            ev.update(free_run_stats(freerun_rows))
        else:
            for key in fr_keys:
                ev[key] = float("nan")

        for key, value in ev.items():
            history.setdefault(key, []).append(value)

        value = selection_value(ev)
        improved = value < best_value
        if improved:
            best_value, best_epoch = value, epoch
            torch.save(transformer.state_dict(), best_weights_file)
        torch.save(transformer.state_dict(), last_weights_file)
        if model_save_interval > 0 and epoch % model_save_interval == 0:
            torch.save(transformer.state_dict(), "results/weights/transformer_weights_epoch_{}.pt".format(epoch))

        msg = ("epoch {} | train {:.4f} | fm null {:.4f} motion {:.4f} (gain {:+.4f}) a0 {:.4f} shuffled {:.4f} | "
               "mean-est mse null {:.4f} motion {:.4f} persist {:.4f} mean0 {:.4f} | sens a0 {:.4f} a1 {:.4f} amax {:.4f} | {:.1f}s{}").format(
            epoch + 1, train_loss, ev["fm_null"], ev["fm_motion"], ev["fm_null"] - ev["fm_motion"], ev["fm_alpha0"], ev["fm_shuffled"],
            ev["mean_est_null"], ev["mean_est_motion"], ev["persist_mse"], ev["mean0_mse"],
            ev["sens_a0"], ev["sens_a1"], ev["sens_amax"], time.time() - start, "  <- best" if improved else "")
        if epoch % freerun_interval == 0:
            msg += " | free run std-ratio a0 {:.3f} a1 {:.3f} late-delta-ratio a0 {:.3f} a1 {:.3f}".format(
                ev["fr_std_ratio_a0"], ev["fr_std_ratio_a1"], ev["fr_late_delta_ratio_a0"], ev["fr_late_delta_ratio_a1"])
        print(msg)

        if early_stop_patience > 0 and epoch - best_epoch >= early_stop_patience:
            print("early stopping: no improvement for {} epochs (best epoch {})".format(early_stop_patience, best_epoch + 1))
            break

    print("best epoch ", best_epoch + 1, " selection value ", best_value)
    return history

if train_model == True:
    history = train()
    save_history_csv(history, "results/histories/history_v6.csv")
    save_history_plot(history, "results/histories/history_v6.png")

"""
if os.path.exists(best_weights_file):
    transformer.load_state_dict(torch.load(best_weights_file, map_location=device))
    print("loaded best weights ", best_weights_file)
transformer.eval()
"""

if os.path.exists(last_weights_file):
    transformer.load_state_dict(torch.load(last_weights_file, map_location=device))
    print("loaded last weights ", last_weights_file)
transformer.eval()


# -------------------------------------------------------------------------------------------------
# Inference
# -------------------------------------------------------------------------------------------------

ola_window = torch.hann_window(2 * token_samples, periodic=True) # hop = 1 token -> windows sum to 1

def poses6d_to_world_positions(pose_sequence_6d):
    rot_quat = rot_np.r6d_to_quat(pose_sequence_6d)

    pos_local = np.repeat(np.expand_dims(offsets, axis=0), pose_sequence_6d.shape[0], axis=0).copy()
    pos_local[:, mocap_root_joint_index, :] = 0.0

    pos_world, _ = mocap_tools.local_to_world(rot_quat, pos_local, mocap_skeleton)

    theta = np.radians(90.0)
    cos_t, sin_t = np.cos(theta), np.sin(theta)
    rot_x_mat = np.array([[1.0, 0.0, 0.0],
                          [0.0, cos_t, -sin_t],
                          [0.0, sin_t, cos_t]], dtype=np.float32)
    pos_vis = np.dot(pos_world, rot_x_mat.T).astype(np.float32)
    pos_vis[..., 0] *= -1.0

    return pos_vis

def export_mocap_data(mocap_data, mocap_start_frame_index, mocap_frame_count, file_name):
    np.save(file_name, mocap_data[mocap_start_frame_index:mocap_start_frame_index + mocap_frame_count])

def create_mocap_anim(mocap_data, mocap_start_frame_index, mocap_frame_count, file_name):
    pose_sequence = np.asarray(mocap_data[mocap_start_frame_index:mocap_start_frame_index + mocap_frame_count], dtype=np.float32)
    pose_count = pose_sequence.shape[0]
    pose_sequence = np.reshape(pose_sequence, (pose_count, joint_count, joint_dim))

    skel_sequence = poses6d_to_world_positions(pose_sequence)

    view_min, view_max = utils.get_equal_mix_max_positions(skel_sequence)
    skel_images = poseRenderer.create_pose_images(skel_sequence, view_min, view_max, view_ele, view_azi, view_line_width, view_size, view_size)
    skel_images[0].save(file_name, save_all=True, append_images=skel_images[1:], optimize=False, duration=1000 / mocap_fps, loop=0)

class LiveMotionToAudio:
    """Token-by-token generation. One transformer body pass and flow_sample_steps head steps per token.
    step() takes the newest mocap window and its visibility mask (see live_mocap_window) and the current motion influence alpha
    (alpha = 0 uses the null-motion path), samples the next token, decodes the context plus the new token and returns the
    Hann-windowed chunk of 2 * token_samples samples that has to be overlap-added by the caller with a hop of token_samples."""

    def __init__(self, init_context_tokens_norm):
        # (Ta, audio_dim) normalised tokens g0 - Ta + 1 .. g0
        self.ctx = init_context_tokens_norm.unsqueeze(0).to(device)

    @torch.no_grad()
    def step(self, mocap_window_norm, vis, alpha, steps=None, noise_scale=None):
        transformer.eval()
        steps = flow_sample_steps if steps is None else steps
        noise_scale = sample_noise_scale if noise_scale is None else noise_scale
        keep = torch.full((1,), float(alpha) > 0.0, dtype=torch.bool, device=device)
        a = torch.full((1,), float(alpha), device=device)
        h, cond = transformer(mocap_window_norm, self.ctx, a, keep, None, vis)
        new = transformer.sample_last(h, cond, steps, noise_scale)
        seq = torch.cat([self.ctx, new], dim=1)
        mels = decode_tokens_to_mels(denormalize_tokens(seq))
        wave = vocos_decode(mels).reshape(-1)[-2 * token_samples:].detach().cpu()
        self.ctx = seq[:, 1:]
        return wave * ola_window

def live_mocap_window(mocap_norm_full, gk):
    # mocap_norm_full (N, pose_dim) normalised on the device; gk: absolute anchor token on the same time base as the mocap.
    # returns (window (1, Tm, pose_dim), visibility (1, Ta, Tm)) or (None, None) if the mocap does not cover the token yet
    me = ((int(gk) + 1) * token_samples * mocap_fps) // audio_sample_rate
    if me - Tm < 0 or me > mocap_norm_full.shape[0]:
        return None, None
    g = torch.full((1,), int(gk), dtype=torch.int64, device=device)
    moff = torch.zeros(1, dtype=torch.int64, device=device)
    return get_mocap_window(mocap_norm_full, moff, g)

@torch.no_grad()
def create_gen_audio(mocap_norm_full, bank_norm, g0, step_count, file_name, alpha=1.0, steps=None, noise_scale=None):
    # bank_norm: (G, audio_dim) normalised token timeline that supplies the first audio context (original material);
    # alpha: float or function step_index -> float. Saves the samples of tokens g0 + 1 .. g0 + step_count - 1.
    transformer.eval()
    live = LiveMotionToAudio(bank_norm[g0 - Ta + 1:g0 + 1])
    buf = torch.zeros((step_count + 2) * token_samples)
    done = 0
    for k in range(step_count):
        xm, vis = live_mocap_window(mocap_norm_full, g0 + k)
        if xm is None:
            break
        a = alpha(k) if callable(alpha) else alpha
        buf[k * token_samples:(k + 2) * token_samples] += live.step(xm, vis, a, steps, noise_scale)
        done = k + 1
    out = buf[token_samples:done * token_samples]
    torchaudio.save(file_name, out.unsqueeze(0), audio_sample_rate)

def render_gen_audio_variants(mocap_norm_full, bank_norm, g0, step_count, tag, prefix):
    for a in inference_alphas:
        create_gen_audio(mocap_norm_full, bank_norm, g0, step_count, "results/audio/{}_{}_alpha_{:.2f}.wav".format(prefix, tag, a), alpha=a)
    if inference_render_ramp:
        last = max(1, step_count - 1)
        create_gen_audio(mocap_norm_full, bank_norm, g0, step_count, "results/audio/{}_{}_alpha_ramp.wav".format(prefix, tag),
                         alpha=lambda i: alpha_max * i / last)

@torch.no_grad()
def create_reference_audio(waveform_data, bank_norm, g0, step_count, tag):
    # the saved generated excerpt covers tokens g0 + 1 .. g0 + step_count - 1
    s0 = (g0 + 1) * token_samples
    s1 = (g0 + step_count) * token_samples
    orig = waveform_data[s0:s1]
    torchaudio.save("results/audio/orig_audio_{}.wav".format(tag), orig.unsqueeze(0), audio_sample_rate)
    mels = get_mels(orig.unsqueeze(0).to(device))
    torchaudio.save("results/audio/vocos_audio_{}.wav".format(tag), vocos_decode(mels).detach().cpu().reshape(1, -1), audio_sample_rate)
    tokens = bank_norm[g0 + 1:g0 + step_count]
    vae_wave = vocos_decode(decode_tokens_to_mels(denormalize_tokens(tokens)))
    torchaudio.save("results/audio/vae_audio_{}.wav".format(tag), vae_wave.detach().cpu().reshape(1, -1), audio_sample_rate)

# -------------------------------------------------------------------------------------------------
# Generate audio with original mocap data
# -------------------------------------------------------------------------------------------------

test_audio_data = audio_all_data[0][0]
test_bank_norm = bank_sessions[0]
test_mocap_raw = mocap_all_data[0]["motion"]["rot_local"].reshape(-1, pose_dim)
test_mocap_norm = mocap_sessions[0]

for start_time in test_mocap_start_times:
    g0 = int(math.ceil(start_time * tokens_per_second))
    step_count = int(test_mocap_duration * tokens_per_second)
    if g0 + step_count >= test_bank_norm.shape[0]:
        print("skip excerpt at ", start_time, " s: beyond the audio")
        continue
    tag = "{}-{}".format(start_time, start_time + test_mocap_duration)

    start_frame = int(round((g0 + 1) * token_seconds * mocap_fps))
    export_mocap_data(test_mocap_raw, start_frame, int(test_mocap_duration * mocap_fps), "results/anims/orig_mocap_{}.npy".format(tag))
    create_mocap_anim(test_mocap_raw, start_frame, int(test_mocap_duration * mocap_fps), "results/anims/orig_mocap_{}.gif".format(tag))
    create_reference_audio(test_audio_data, test_bank_norm, g0, step_count, tag)
    render_gen_audio_variants(test_mocap_norm, test_bank_norm, g0, step_count, tag, "gen_audio_orig")

# -------------------------------------------------------------------------------------------------
# Generate audio with alternative mocap data (audio context from the training recording)
# -------------------------------------------------------------------------------------------------

# Muriel Double bind
alt_mocap_data_path = "data/mocap/"
alt_mocap_data_files = ["Muriel_Take1_double_Bind.npz"]   
alt_mocap_topology_files = ["data/configs/XSensLive_config.json"] 
alt_mocap_valid_ranges = [[288, 10313]]    
alt_mocap_start_times = [[20, 240]]

for fI in range(len(alt_mocap_data_files)):

    alt_file = alt_mocap_data_files[fI]
    alt_mocap_dict = load_mocap_file(alt_file, alt_mocap_topology_files[fI], alt_mocap_valid_ranges[fI], data_path=alt_mocap_data_path)

    alt_mocap_raw = alt_mocap_dict["motion"]["rot_local"].reshape(-1, pose_dim)
    alt_mocap_norm = normalize_mocap(torch.from_numpy(alt_mocap_raw).to(torch.float32).to(device))

    for start_time in alt_mocap_start_times[fI]:
        g0 = int(math.ceil(start_time * tokens_per_second))
        step_count = int(test_mocap_duration * tokens_per_second)
        if g0 + step_count >= test_bank_norm.shape[0]:
            continue
        tag = "{}_{}-{}".format(alt_file, start_time, start_time + test_mocap_duration)

        start_frame = int(round((g0 + 1) * token_seconds * mocap_fps))
        export_mocap_data(alt_mocap_raw, start_frame, int(test_mocap_duration * mocap_fps), "results/anims/test_mocap_{}.npy".format(tag))
        create_mocap_anim(alt_mocap_raw, start_frame, int(test_mocap_duration * mocap_fps), "results/anims/test_mocap_{}.gif".format(tag))
        render_gen_audio_variants(alt_mocap_norm, test_bank_norm, g0, step_count, tag, "test_gen_audio")
