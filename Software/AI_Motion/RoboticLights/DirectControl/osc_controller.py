import threading
from functools import partial
from pythonosc import dispatcher, osc_server

config = {"dmx_controller": None,
          "ip": "127.0.0.1",
          "port": 9004}

# OSC address -> parameter name. Messages: <address> <light_nr:int> <value:float>
OSC_ADDRESSES = {
    "/light/pan": "pan",            # degrees, centred on 0
    "/light/tilt": "tilt",          # degrees, centred on 0
    "/light/shutter": "shutter",    # 0..1
    "/light/white": "white",        # 0..1
    "/light/intensity": "intensity",
    "/light/red": "red",
    "/light/green": "green",
    "/light/blue": "blue",
}


class OscController:
    def __init__(self, config):
        self.dmx_controller = config["dmx_controller"]
        self.server = None
        self.th = None
        self.configure(config)

    def configure(self, config):
        self.osc_receive_ip = config["ip"]
        self.osc_receive_port = int(config["port"])
        self.dispatcher = dispatcher.Dispatcher()
        for address, param in OSC_ADDRESSES.items():
            self.dispatcher.map(address, partial(self._handle_light, param))
        self.dispatcher.map("/dmx/close", self._handle_close)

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

    def _handle_light(self, param, address, *args):
        if len(args) < 2:
            print(f"{address}: expected <light_nr> <value>, got {args}")
            return
        try:
            self.dmx_controller.set_parameter(param, int(args[0]), float(args[1]))
        except Exception as e:
            print(f"Error handling {address} {args}: {e}")

    def _handle_close(self, address, *args):
        self.dmx_controller.disconnect()