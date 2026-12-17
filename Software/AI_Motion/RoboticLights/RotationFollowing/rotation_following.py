import os
import sys
from PyQt5 import QtCore, QtWidgets

import dmx_controller as dmx
import osc_controller as osc
from skeleton import Skeleton
from gui_control import MainWindow

CONFIG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "configs")


class OrderedList(QtWidgets.QGroupBox):
    """Ordered list of ints (drag to reorder), mirroring OSC selection semantics."""
    changed = QtCore.pyqtSignal(list)

    def __init__(self, title, label_fn):
        super().__init__(title)
        self.label_fn = label_fn
        self._updating = False
        v = QtWidgets.QVBoxLayout(self)
        self.list = QtWidgets.QListWidget()
        self.list.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
        self.list.model().rowsMoved.connect(self._emit)
        self.combo = QtWidgets.QComboBox()
        add = QtWidgets.QPushButton("Add")
        rem = QtWidgets.QPushButton("Remove")
        clr = QtWidgets.QPushButton("Clear")
        add.clicked.connect(self.add_current)
        rem.clicked.connect(self.remove_selected)
        clr.clicked.connect(lambda: self.set_values([], emit=True))
        h = QtWidgets.QHBoxLayout()
        h.addWidget(self.combo, 1)
        h.addWidget(add)
        h2 = QtWidgets.QHBoxLayout()
        h2.addWidget(rem)
        h2.addWidget(clr)
        v.addWidget(self.list)
        v.addLayout(h)
        v.addLayout(h2)

    def set_choices(self, values):
        self.combo.clear()
        for val in values:
            self.combo.addItem(self.label_fn(val), val)

    def values(self):
        return [self.list.item(i).data(QtCore.Qt.UserRole)
                for i in range(self.list.count())]

    def set_values(self, values, emit=False):
        self._updating = True
        self.list.clear()
        for val in values:
            item = QtWidgets.QListWidgetItem(self.label_fn(val))
            item.setData(QtCore.Qt.UserRole, int(val))
            self.list.addItem(item)
        self._updating = False
        if emit:
            self._emit()

    def add(self, value):
        self.set_values(self.values() + [int(value)], emit=True)

    def add_current(self):
        if self.combo.currentData() is not None:
            self.add(self.combo.currentData())

    def remove_selected(self):
        rows = sorted((self.list.row(i) for i in self.list.selectedItems()), reverse=True)
        vals = self.values()
        for r in rows:
            vals.pop(r)
        self.set_values(vals, emit=True)

    def _emit(self, *args):
        if not self._updating:
            self.changed.emit(self.values())


class FollowWindow(MainWindow):
    selection_received = QtCore.pyqtSignal(object, object)

    def __init__(self, dmx_ctrl, osc_ctrl):
        super().__init__(dmx_ctrl, osc_ctrl)
        self.setWindowTitle("Mocap Rotation Following - DMX / OSC")
        self.skeleton = Skeleton()

        lay = self.centralWidget().layout()
        lay.insertWidget(2, self._build_follow_group())
        lay.insertWidget(3, self._build_mapping_widget())

        self.selection_received.connect(self._on_selection_received)
        self.osc.selection_listeners.append(
            lambda j, l: self.selection_received.emit(j, l))
        self._refresh_joint_choices()
        self.joint_list.set_values(self.osc.mocap_joints_selected)
        self.light_list.set_values(self.osc.lights_selected)

    # ---------- follow settings ----------
    def _build_follow_group(self):
        box = QtWidgets.QGroupBox("Rotation to pan/tilt (yaw -> pan, pitch -> tilt)")
        g = QtWidgets.QGridLayout(box)
        self.follow_check = QtWidgets.QCheckBox("Follow mocap rotations")
        self.follow_check.setChecked(self.osc.follow_enabled)
        self.follow_check.toggled.connect(
            lambda c: setattr(self.osc, "follow_enabled", c))
        g.addWidget(self.follow_check, 0, 0, 1, 4)

        def make_offset(label, row, attr, sign_attr):
            spin = QtWidgets.QDoubleSpinBox()
            spin.setRange(-360, 360)
            spin.setSuffix(" deg")
            spin.valueChanged.connect(lambda v: setattr(self.osc, attr, v))
            inv = QtWidgets.QCheckBox("Invert")
            inv.toggled.connect(
                lambda c: setattr(self.osc, sign_attr, -1.0 if c else 1.0))
            g.addWidget(QtWidgets.QLabel(label), row, 0)
            g.addWidget(spin, row, 1)
            g.addWidget(inv, row, 2)

        make_offset("Pan offset", 1, "pan_offset", "pan_sign")
        make_offset("Tilt offset", 2, "tilt_offset", "tilt_sign")

        self.smooth_check = QtWidgets.QCheckBox("Smooth rotations")
        self.smooth_check.setChecked(self.osc.smoothing_enabled)
        self.smooth_check.toggled.connect(
            lambda c: setattr(self.osc, "smoothing_enabled", c))
        self.smooth_spin = QtWidgets.QDoubleSpinBox()
        self.smooth_spin.setRange(0, 2000)
        self.smooth_spin.setSingleStep(10)
        self.smooth_spin.setDecimals(0)
        self.smooth_spin.setSuffix(" ms")
        self.smooth_spin.setToolTip("Smoothing time constant (larger = smoother but slower)")
        self.smooth_spin.setValue(self.osc.smoothing_time * 1000.0)
        self.smooth_spin.valueChanged.connect(
            lambda v: setattr(self.osc, "smoothing_time", v / 1000.0))
        g.addWidget(self.smooth_check, 3, 0)
        g.addWidget(QtWidgets.QLabel("Time constant"), 3, 1)
        g.addWidget(self.smooth_spin, 3, 2)

        def make_combo(label, row, attr, items):
            combo = QtWidgets.QComboBox()
            combo.addItems(items)
            combo.setCurrentText(getattr(self.osc, attr))
            combo.currentTextChanged.connect(lambda t: setattr(self.osc, attr, t))
            g.addWidget(QtWidgets.QLabel(label), row, 0)
            g.addWidget(combo, row, 1)

        make_combo("Quaternion order", 4, "quat_order", ["xyzw", "wxyz"])
        make_combo("Conversion", 5, "rotation_mode", ["direction", "euler"])
        make_combo("World up axis", 6, "up_axis", ["y", "z"])
        make_combo("Beam axis (local)", 7, "pointing_axis",
                   ["+x", "-x", "+y", "-y", "+z", "-z"])
        return box

    # ---------- skeleton + mapping ----------
    def _build_mapping_widget(self):
        w = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)

        sk = QtWidgets.QGroupBox("Skeleton topology")
        v = QtWidgets.QVBoxLayout(sk)
        btn = QtWidgets.QPushButton("Load skeleton file...")
        btn.clicked.connect(self.load_skeleton)
        self.sk_label = QtWidgets.QLabel("No skeleton loaded (joints shown by index)")
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(["Joint", "Index"])
        self.tree.itemDoubleClicked.connect(self._tree_double_clicked)
        v.addWidget(btn)
        v.addWidget(self.sk_label)
        v.addWidget(self.tree)
        v.addWidget(QtWidgets.QLabel("Double-click a joint to add it to the mapping."))

        self.joint_list = OrderedList("Mocap joints (OSC: /mocap/joint/select)",
                                      lambda i: self.skeleton.label(i)
                                      if hasattr(self, "skeleton") else str(i))
        self.light_list = OrderedList("Lights (OSC: /light/select)",
                                      lambda i: f"Light {i}")
        self.light_list.set_choices(range(32))
        self.joint_list.changed.connect(
            lambda v: setattr(self.osc, "mocap_joints_selected", v))
        self.light_list.changed.connect(
            lambda v: setattr(self.osc, "lights_selected", v))

        h.addWidget(sk, 2)
        h.addWidget(self.joint_list, 1)
        h.addWidget(self.light_list, 1)
        return w

    def load_skeleton(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Skeleton topology", CONFIG_DIR, "JSON (*.json)")
        if not path:
            return
        try:
            self.skeleton = Skeleton.load(path)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Invalid skeleton file", str(e))
            return
        self.sk_label.setText(f"{path}  ({self.skeleton.joint_count} joints)")
        self._refresh_joint_choices()
        self._build_tree()
        self.joint_list.set_values(self.joint_list.values())   # relabel
        if self.skeleton.warnings:
            QtWidgets.QMessageBox.warning(
                self, "Skeleton warnings", "\n".join(self.skeleton.warnings))

    def _refresh_joint_choices(self):
        n = self.skeleton.joint_count or 64
        self.joint_list.set_choices(range(n))

    def _build_tree(self):
        self.tree.clear()
        sk = self.skeleton
        seen = set()

        def add(parent_item, idx):
            if idx in seen:
                return
            seen.add(idx)
            item = QtWidgets.QTreeWidgetItem([sk.names[idx], str(idx)])
            item.setData(0, QtCore.Qt.UserRole, idx)
            (parent_item or self.tree.invisibleRootItem()).addChild(item)
            for c in sk.children[idx]:
                add(item, c)

        for r in sk.roots():
            add(None, r)
        for i in range(sk.joint_count):          # orphans / cycles
            if i not in seen:
                add(None, i)
        self.tree.expandAll()

    def _tree_double_clicked(self, item, column):
        idx = item.data(0, QtCore.Qt.UserRole)
        if idx is not None:
            self.joint_list.add(idx)

    @QtCore.pyqtSlot(object, object)
    def _on_selection_received(self, joints, lights):
        self.joint_list.set_values(joints)
        self.light_list.set_values(lights)


def main():
    app = QtWidgets.QApplication(sys.argv)

    dmx_cfg = dict(dmx.config)
    dmx_cfg["port"] = ""
    dmx_ctrl = dmx.DMXController(dmx_cfg)

    osc_cfg = dict(osc.config)
    osc_cfg["dmx_controller"] = dmx_ctrl
    osc_ctrl = osc.OscController(osc_cfg)

    win = FollowWindow(dmx_ctrl, osc_ctrl)
    win.resize(1000, 900)
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
