import json
import os
import threading
import numpy as np
from serial.tools import list_ports

try:
    from DMXEnttecPro import Controller
except ImportError:
    Controller = None

config = {"port": "",
          "light_properties_file": "configs/light_properties_beamZ_Panther15.json"}

CHANNEL_KEYS = {
    "pan": "dmx_pan_channel",
    "tilt": "dmx_tilt_channel",
    "intensity": "dmx_intensity_channel",
    "shutter": "dmx_shutter_channel",
    "white": "dmx_color_white_channel",
    "red": "dmx_color_red_channel",
    "green": "dmx_color_green_channel",
    "blue": "dmx_color_blue_channel",
}
ANGLE_PARAMS = ("pan", "tilt")


class DMXController:
    def __init__(self, config):
        self._lock = threading.RLock()
        self.dmx_controller = None
        self.port = None
        self.state = {}          # (light_nr, param) -> last value
        self.listeners = []      # callables(light_nr, param, value)
        self.light_properties = {}
        self.load_light_properties(config["light_properties_file"])
        port = config.get("port")
        if port:
            try:
                self.connect(port)
            except Exception as e:
                print(f"Could not open DMX port {port}: {e}")

    # ---------- ports / connection ----------
    @staticmethod
    def list_ports():
        """Return [(device, description), ...] for all serial ports."""
        return [(p.device, p.description) for p in
                sorted(list_ports.comports(), key=lambda p: p.device)]

    @property
    def connected(self):
        return self.dmx_controller is not None

    def connect(self, port):
        if Controller is None:
            raise RuntimeError("DMXEnttecPro is not installed (pip install DMXEnttecPro)")
        with self._lock:
            self.disconnect()
            self.dmx_controller = Controller(port, auto_submit=False)
            self.port = port
            self.send()

    def disconnect(self):
        with self._lock:
            if self.dmx_controller is not None:
                try:
                    self.dmx_controller.close()
                except Exception as e:
                    print("Error closing DMX port:", e)
            self.dmx_controller = None
            self.port = None

    def close(self):
        self.disconnect()

    # ---------- light properties ----------
    def load_light_properties(self, file_path):
        if not os.path.isabs(file_path) and not os.path.exists(file_path):
            file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), file_path)
        with open(file_path) as json_data:
            props = json.load(json_data)
        with self._lock:
            self.light_properties = props
            self.light_properties_file = file_path
            self.pan_range = props["pan_angle_range"]
            self.tilt_range = props["tilt_angle_range"]
            self.channel_count = props["dmx_channel_count"]
            self.channels = {name: props.get(key, -1) for name, key in CHANNEL_KEYS.items()}
            self.pan_channel = self.channels["pan"]
            self.tilt_channel = self.channels["tilt"]
            self.intensity_channel = self.channels["intensity"]
            self.shutter_channel = self.channels["shutter"]
            self.color_white_channel = self.channels["white"]
            self.color_red_channel = self.channels["red"]
            self.color_green_channel = self.channels["green"]
            self.color_blue_channel = self.channels["blue"]

    def has_parameter(self, name):
        return self.channels.get(name, -1) != -1

    # ---------- core setter ----------
    def _to_dmx(self, name, value):
        value = float(value)
        if name in ANGLE_PARAMS:
            rng = self.pan_range if name == "pan" else self.tilt_range
            dmx_value = int((value + rng / 2) / rng * 255)
        else:
            dmx_value = int(value * 255)
        return max(0, min(255, dmx_value))

    def set_parameter(self, name, light_nr, value, submit=True):
        light_nr = int(light_nr)
        value = float(value)
        with self._lock:
            self.state[(light_nr, name)] = value
            channel = self.channels.get(name, -1)
            if channel == -1 or self.dmx_controller is None:
                return False
            address = light_nr * self.channel_count + channel
            if not 1 <= address <= 512:
                print(f"DMX address {address} out of range (light {light_nr}, {name})")
                return False
            self.dmx_controller.set_channel(address, self._to_dmx(name, value))
            if submit:
                self.dmx_controller.submit()
        for cb in list(self.listeners):
            cb(light_nr, name, value)
        return True

    def set_parameters(self, name, values, submit=True):
        for light_nr, v in enumerate(np.atleast_1d(values)):
            self.set_parameter(name, light_nr, v, submit=False)
        if submit:
            self.send()

    def get_parameter(self, light_nr, name, default=0.0):
        return self.state.get((int(light_nr), name), default)

    # ---------- backwards-compatible API ----------
    def set_shutter(self, l, v): return self.set_parameter("shutter", l, v, submit=False)
    def set_white(self, l, v): return self.set_parameter("white", l, v, submit=False)
    def set_intensity(self, l, v): return self.set_parameter("intensity", l, v, submit=False)
    def set_color_red(self, l, v): return self.set_parameter("red", l, v, submit=False)
    def set_color_green(self, l, v): return self.set_parameter("green", l, v, submit=False)
    def set_color_blue(self, l, v): return self.set_parameter("blue", l, v, submit=False)
    def set_pan_angle(self, l, v): return self.set_parameter("pan", l, v, submit=False)
    def set_tilt_angle(self, l, v): return self.set_parameter("tilt", l, v, submit=False)

    def set_shutters(self, v): self.set_parameters("shutter", v, submit=False)
    def set_whites(self, v): self.set_parameters("white", v, submit=False)
    def set_intensities(self, v): self.set_parameters("intensity", v, submit=False)
    def set_pan_angles(self, v): self.set_parameters("pan", v, submit=False)
    def set_tilt_angles(self, v): self.set_parameters("tilt", v, submit=False)

    def send(self):
        with self._lock:
            if self.dmx_controller is not None:
                self.dmx_controller.submit()
