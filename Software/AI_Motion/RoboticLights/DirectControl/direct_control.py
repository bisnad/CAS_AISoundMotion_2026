"""
Simple python script from controlling a Robotic Light
The controls are accessible through a GUI and OSC
The script depends on the DMXEnttecPro Python Package, which can be installed using "uv add DMXEnttecPro"
"""

import sys
from PyQt5 import QtCore, QtWidgets

import dmx_controller as dmx
import osc_controller as osc

SLIDER_STEPS = 1000

PARAM_LABELS = [
    ("pan", "Pan (°)"), ("tilt", "Tilt (°)"),
    ("intensity", "Intensity"), ("shutter", "Shutter"),
    ("white", "White"), ("red", "Red"), ("green", "Green"), ("blue", "Blue"),
]


class ParamRow:
    def __init__(self, name, label, controller, on_change):
        self.name = name
        self.controller = controller
        self.label = QtWidgets.QLabel(label)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setRange(0, SLIDER_STEPS)
        self.spin = QtWidgets.QDoubleSpinBox()
        self.spin.setDecimals(3)
        self.slider.valueChanged.connect(self._from_slider)
        self.spin.valueChanged.connect(self._from_spin)
        self.on_change = on_change
        self.configure_range()

    def configure_range(self):
        c = self.controller
        if self.name in dmx.ANGLE_PARAMS:
            r = c.pan_range if self.name == "pan" else c.tilt_range
            self.lo, self.hi = -r / 2.0, r / 2.0
        else:
            self.lo, self.hi = 0.0, 1.0
        self.spin.blockSignals(True)
        self.spin.setRange(self.lo, self.hi)
        self.spin.setSingleStep((self.hi - self.lo) / 100)
        self.spin.blockSignals(False)
        enabled = c.has_parameter(self.name)
        for w in (self.label, self.slider, self.spin):
            w.setEnabled(enabled)

    def _value_to_step(self, v):
        return int(round((v - self.lo) / (self.hi - self.lo) * SLIDER_STEPS))

    def _from_slider(self, step):
        v = self.lo + step / SLIDER_STEPS * (self.hi - self.lo)
        self.spin.blockSignals(True)
        self.spin.setValue(v)
        self.spin.blockSignals(False)
        self.on_change(self.name, v)

    def _from_spin(self, v):
        self.slider.blockSignals(True)
        self.slider.setValue(self._value_to_step(v))
        self.slider.blockSignals(False)
        self.on_change(self.name, v)

    def display(self, v):
        """Update widgets without sending anything."""
        self.slider.blockSignals(True)
        self.spin.blockSignals(True)
        self.slider.setValue(self._value_to_step(v))
        self.spin.setValue(v)
        self.slider.blockSignals(False)
        self.spin.blockSignals(False)


class MainWindow(QtWidgets.QMainWindow):
    # emitted from OSC/worker threads, handled in the GUI thread
    parameter_received = QtCore.pyqtSignal(int, str, float)

    def __init__(self, dmx_ctrl, osc_ctrl):
        super().__init__()
        self.setWindowTitle("DMX / OSC Light Controller")
        self.dmx = dmx_ctrl
        self.osc = osc_ctrl
        self.rows = {}

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)
        layout.addWidget(self._build_dmx_group())
        layout.addWidget(self._build_osc_group())
        layout.addWidget(self._build_light_group())
        self.status = self.statusBar()

        self.parameter_received.connect(self._on_parameter_received)
        self.dmx.listeners.append(
            lambda l, n, v: self.parameter_received.emit(l, n, v))
        self.refresh_ports()
        self.update_connection_state()
        self.update_osc_state()
        self.show_light(0)

    # ---------- DMX group ----------
    def _build_dmx_group(self):
        box = QtWidgets.QGroupBox("DMX interface")
        grid = QtWidgets.QGridLayout(box)
        self.port_combo = QtWidgets.QComboBox()
        self.port_combo.setMinimumWidth(320)
        self.refresh_btn = QtWidgets.QPushButton("Refresh")
        self.connect_btn = QtWidgets.QPushButton("Connect")
        self.refresh_btn.clicked.connect(self.refresh_ports)
        self.connect_btn.clicked.connect(self.toggle_connection)
        self.conn_label = QtWidgets.QLabel()

        self.props_edit = QtWidgets.QLineEdit(
            self.dmx.light_properties_file if hasattr(self.dmx, "light_properties_file")
            else dmx.config["light_properties_file"])
        self.props_edit.setReadOnly(True)
        browse = QtWidgets.QPushButton("Load fixture file…")
        browse.clicked.connect(self.browse_properties)

        grid.addWidget(QtWidgets.QLabel("Port"), 0, 0)
        grid.addWidget(self.port_combo, 0, 1)
        grid.addWidget(self.refresh_btn, 0, 2)
        grid.addWidget(self.connect_btn, 0, 3)
        grid.addWidget(self.conn_label, 1, 1, 1, 3)
        grid.addWidget(QtWidgets.QLabel("Fixture"), 2, 0)
        grid.addWidget(self.props_edit, 2, 1)
        grid.addWidget(browse, 2, 2, 1, 2)
        return box

    def refresh_ports(self):
        current = self.port_combo.currentData() or self.dmx.port
        self.port_combo.clear()
        for device, desc in self.dmx.list_ports():
            self.port_combo.addItem(f"{device} – {desc}", device)
        if current:
            idx = self.port_combo.findData(current)
            if idx >= 0:
                self.port_combo.setCurrentIndex(idx)
        if self.port_combo.count() == 0:
            self.port_combo.addItem("(no ports found)", None)

    def toggle_connection(self):
        if self.dmx.connected:
            self.dmx.disconnect()
        else:
            port = self.port_combo.currentData()
            if not port:
                self.status.showMessage("No port selected", 4000)
                return
            try:
                self.dmx.connect(port)
                self.status.showMessage(f"Connected to {port}", 4000)
                self.resend_all_state()
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Connection failed", str(e))
        self.update_connection_state()

    def resend_all_state(self):
        for (light, name), v in list(self.dmx.state.items()):
            self.dmx.set_parameter(name, light, v, submit=False)
        self.dmx.send()

    def update_connection_state(self):
        c = self.dmx.connected
        self.connect_btn.setText("Disconnect" if c else "Connect")
        self.port_combo.setEnabled(not c)
        self.conn_label.setText(f"Connected: {self.dmx.port}" if c else "Not connected")

    def browse_properties(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Light properties", "configs", "JSON (*.json)")
        if not path:
            return
        try:
            self.dmx.load_light_properties(path)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Invalid file", str(e))
            return
        self.props_edit.setText(path)
        for row in self.rows.values():
            row.configure_range()
        self.show_light(self.light_spin.value())

    # ---------- OSC group ----------
    def _build_osc_group(self):
        box = QtWidgets.QGroupBox("OSC server")
        h = QtWidgets.QHBoxLayout(box)
        self.ip_edit = QtWidgets.QLineEdit(self.osc.osc_receive_ip)
        self.osc_port_spin = QtWidgets.QSpinBox()
        self.osc_port_spin.setRange(1, 65535)
        self.osc_port_spin.setValue(self.osc.osc_receive_port)
        self.osc_btn = QtWidgets.QPushButton("Start")
        self.osc_btn.clicked.connect(self.toggle_osc)
        h.addWidget(QtWidgets.QLabel("IP"))
        h.addWidget(self.ip_edit)
        h.addWidget(QtWidgets.QLabel("Port"))
        h.addWidget(self.osc_port_spin)
        h.addWidget(self.osc_btn)
        return box

    def toggle_osc(self):
        try:
            if self.osc.running:
                self.osc.stop_osc_server()
            else:
                self.osc.configure({"ip": self.ip_edit.text().strip(),
                                    "port": self.osc_port_spin.value()})
                self.osc.start_osc_server()
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "OSC error", str(e))
        self.update_osc_state()

    def update_osc_state(self):
        r = self.osc.running
        self.osc_btn.setText("Stop" if r else "Start")
        self.ip_edit.setEnabled(not r)
        self.osc_port_spin.setEnabled(not r)
        self.status.showMessage(
            f"OSC listening on {self.osc.osc_receive_ip}:{self.osc.osc_receive_port}"
            if r else "OSC stopped")

    # ---------- light controls ----------
    def _build_light_group(self):
        box = QtWidgets.QGroupBox("Light controls (OSC: /light/<name> <light_nr> <value>)")
        grid = QtWidgets.QGridLayout(box)
        self.light_spin = QtWidgets.QSpinBox()
        self.light_spin.setRange(0, 31)
        self.light_spin.valueChanged.connect(self.show_light)
        grid.addWidget(QtWidgets.QLabel("Light nr"), 0, 0)
        grid.addWidget(self.light_spin, 0, 1)
        for i, (name, label) in enumerate(PARAM_LABELS, start=1):
            row = ParamRow(name, label, self.dmx, self._on_ui_change)
            self.rows[name] = row
            grid.addWidget(row.label, i, 0)
            grid.addWidget(row.slider, i, 1)
            grid.addWidget(row.spin, i, 2)
        grid.setColumnStretch(1, 1)
        blackout = QtWidgets.QPushButton("Blackout (intensity 0, all lights)")
        blackout.clicked.connect(self.blackout)
        grid.addWidget(blackout, len(PARAM_LABELS) + 1, 0, 1, 3)
        return box

    def _on_ui_change(self, name, value):
        self.dmx.set_parameter(name, self.light_spin.value(), value)

    def show_light(self, light_nr):
        for name, row in self.rows.items():
            default = 0.0
            row.display(self.dmx.get_parameter(light_nr, name, default))

    def blackout(self):
        lights = {l for (l, _) in self.dmx.state} | {self.light_spin.value()}
        for l in lights:
            self.dmx.set_parameter("intensity", l, 0.0, submit=False)
        self.dmx.send()

    @QtCore.pyqtSlot(int, str, float)
    def _on_parameter_received(self, light_nr, name, value):
        if light_nr == self.light_spin.value() and name in self.rows:
            row = self.rows[name]
            lo, hi = row.lo, row.hi
            row.display(max(lo, min(hi, value)))

    def closeEvent(self, event):
        self.osc.stop_osc_server()
        self.dmx.close()
        super().closeEvent(event)


def main():
    app = QtWidgets.QApplication(sys.argv)

    dmx_cfg = dict(dmx.config)
    dmx_cfg["port"] = ""     # choose in the GUI
    dmx_ctrl = dmx.DMXController(dmx_cfg)

    osc_cfg = dict(osc.config)
    osc_cfg["dmx_controller"] = dmx_ctrl
    osc_ctrl = osc.OscController(osc_cfg)

    win = MainWindow(dmx_ctrl, osc_ctrl)
    win.resize(560, 560)
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()