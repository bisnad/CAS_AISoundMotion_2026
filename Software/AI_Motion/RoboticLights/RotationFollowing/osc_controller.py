import math
import re
import threading
import time
import numpy as np
from pythonosc import dispatcher, osc_server

config = {"dmx_controller": None,
          "ip": "127.0.0.1",
          "port": 9007}

LIGHT_ADDRESSES = {
    "/light/shutter": "shutter",
    "/light/white": "white",
    "/light/intensity": "intensity",
    "/light/red": "red",
    "/light/green": "green",
    "/light/blue": "blue",
}
ROT_WORLD_RE = re.compile(r"^/mocap/[^/]+/joint/rot_world$")


class OscController:
    def __init__(self, config):
        self.dmx_controller = config["dmx_controller"]
        self.mocap_joints_selected = [0]
        self.lights_selected = [0]
        self.follow_enabled = True
        self.pan_offset = 0.0
        self.tilt_offset = 0.0
        self.pan_sign = 1.0
        self.tilt_sign = 1.0
        self.quat_order = "xyzw"          # incoming order: "xyzw" or "wxyz"
        self.rotation_mode = "direction"  # "direction" or "euler" (legacy)
        self.up_axis = "y"                # world up axis: "y" or "z"
        self.pointing_axis = "+z"         # local axis that points along the light beam
        self.smoothing_enabled = False
        self.smoothing_time = 0.10        # time constant in seconds
        self.smoothing_reset_gap = 1.0    # restart smoothing after this long without data
        self._smooth_state = {}           # light -> (yaw_deg, pitch_deg, timestamp)
        self._smooth_lock = threading.Lock()
        self.selection_listeners = []   # callables(joints, lights)
        self.server = None
        self.th = None
        self.dispatcher = dispatcher.Dispatcher()
        self.dispatcher.set_default_handler(self._route)
        self.configure(config)

    def configure(self, config):
        self.osc_receive_ip = config["ip"]
        self.osc_receive_port = int(config["port"])

    @property
    def running(self):
        return self.server is not None

    def start_osc_server(self):
        if self.running:
            return
        self.server = osc_server.ThreadingOSCUDPServer(
            (self.osc_receive_ip, self.osc_receive_port), self.dispatcher)
        self.th = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.th.start()

    def stop_osc_server(self):
        if self.server is None:
            return
        self.server.shutdown()
        self.server.server_close()
        self.server = None
        self.th = None

    # ---------- routing ----------
    def _route(self, address, *args):
        try:
            if ROT_WORLD_RE.match(address):
                self.setMocapJointRotationsOsc(address, *args)
            elif address == "/mocap/joint/select":
                self.setMocapJointsSelectOsc(address, *args)
            elif address == "/light/select":
                self.setLightsSelectOsc(address, *args)
            elif address in LIGHT_ADDRESSES:
                self._set_light_param(LIGHT_ADDRESSES[address], args)
            elif address == "/dmx/close":
                self.setDmxCloseOsc(address, *args)
        except Exception as e:
            print(f"Error handling {address}: {e}")

    # ---------- mocap ----------
    @staticmethod
    def _quaternions_to_euler(q):
        """q: (N,4) [w,x,y,z] -> (N,3) [roll, pitch, yaw] in radians."""
        q = q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-9)
        w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
        roll = np.arctan2(2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y))
        pitch = np.arcsin(np.clip(2.0 * (w * y - z * x), -1.0, 1.0))
        yaw = np.arctan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))
        return np.stack([roll, pitch, yaw], axis=1)

    def _to_wxyz(self, q):
        return q[:, [3, 0, 1, 2]] if self.quat_order == "xyzw" else q

    def _pan_tilt_from_quaternions(self, q):
        """q: (N,4) [w,x,y,z] -> (pan_deg, tilt_deg) arrays."""
        if self.rotation_mode == "euler":
            e = self._quaternions_to_euler(q)
            return np.degrees(e[:, 2]), np.degrees(e[:, 1])
        q = q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-9)
        w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
        cols = {
            "x": np.stack([1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)], axis=1),
            "y": np.stack([2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)], axis=1),
            "z": np.stack([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)], axis=1),
        }
        sign = -1.0 if self.pointing_axis.startswith("-") else 1.0
        d = sign * cols[self.pointing_axis[-1]]       # pointing direction in world frame
        if self.up_axis == "y":
            pan = np.arctan2(d[:, 0], d[:, 2])
            tilt = np.arcsin(np.clip(d[:, 1], -1.0, 1.0))
        else:
            pan = np.arctan2(d[:, 1], d[:, 0])
            tilt = np.arcsin(np.clip(d[:, 2], -1.0, 1.0))
        return np.degrees(pan), np.degrees(tilt)

    @staticmethod
    def _wrap_deg(a):
        return (a + 180.0) % 360.0 - 180.0

    def _smooth(self, light, yaw, pitch, now):
        """Frame-rate independent exponential smoothing; yaw is wrap-aware."""
        tau = self.smoothing_time
        with self._smooth_lock:
            prev = self._smooth_state.get(light)
            if (not self.smoothing_enabled or tau <= 0 or prev is None
                    or now - prev[2] > self.smoothing_reset_gap):
                out = (yaw, pitch)
            else:
                alpha = 1.0 - math.exp(-(now - prev[2]) / tau)
                out = (self._wrap_deg(prev[0] + alpha * self._wrap_deg(yaw - prev[0])),
                       prev[1] + alpha * (pitch - prev[1]))
            self._smooth_state[light] = (out[0], out[1], now)
        return out

    def _update_pan_tilt(self, rotations):
        lights = list(self.lights_selected)
        n = min(len(rotations), len(lights))
        if n == 0:
            return
        yaws, pitches = self._pan_tilt_from_quaternions(self._to_wxyz(rotations[:n]))
        now = time.perf_counter()
        for light, yaw, pitch in zip(lights[:n], yaws, pitches):
            yaw, pitch = self._smooth(light, float(yaw), float(pitch), now)
            pan = yaw * self.pan_sign + self.pan_offset
            tilt = pitch * self.tilt_sign + self.tilt_offset
            self.dmx_controller.set_parameter("pan", light, pan, submit=False)
            self.dmx_controller.set_parameter("tilt", light, tilt, submit=False)
        self.dmx_controller.send()

    def setMocapJointRotationsOsc(self, address, *args):
        if not self.follow_enabled or len(args) % 4 != 0 or not args:
            return
        rotations = np.asarray(args, dtype=np.float32).reshape(-1, 4)
        joints = list(self.mocap_joints_selected)
        if not joints or max(joints) >= len(rotations) or min(joints) < 0:
            return
        self._update_pan_tilt(rotations[joints])

    def _notify_selection(self):
        for cb in list(self.selection_listeners):
            cb(list(self.mocap_joints_selected), list(self.lights_selected))

    def setMocapJointsSelectOsc(self, address, *args):
        self.mocap_joints_selected = [int(a) for a in args]
        self._notify_selection()

    def setLightsSelectOsc(self, address, *args):
        self.lights_selected = [int(a) for a in args]
        self._notify_selection()

    # ---------- light parameters ----------
    def _set_light_param(self, param, args):
        selected = list(self.lights_selected)
        if len(args) == 1:                       # one value -> all selected lights
            for light in selected:
                self.dmx_controller.set_parameter(param, light, args[0], submit=False)
        elif len(args) == 2:                     # light_nr, value
            self.dmx_controller.set_parameter(param, int(args[0]), args[1], submit=False)
        elif len(args) == len(selected):         # one value per selected light
            for light, v in zip(selected, args):
                self.dmx_controller.set_parameter(param, light, v, submit=False)
        else:
            return
        self.dmx_controller.send()

    def setDmxCloseOsc(self, address, *args):
        self.dmx_controller.disconnect()
