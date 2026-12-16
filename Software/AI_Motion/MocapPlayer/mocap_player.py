"""
Imports
"""

import os, sys, time, subprocess
from pathlib import Path

from PyQt5 import QtWidgets
from PyQt5.QtCore import Qt
import pyqtgraph as pg
import pyqtgraph.opengl as gl

import motion_player 
import motion_sender
import motion_control
import motion_gui

"""
Setup Motion Player
"""

# CAS AIforMotion Mocap Files

"""
#motion_player.config["file_name"] = "data/mocap/Surma_50hz_04.12.2026.fbx"
#motion_player.config["file_name"] = "data/mocap/Milena_50hz_04.12.2026.fbx"
#motion_player.config["file_name"] = "data/mocap/Fatih_50hz_04.12.2026.fbx"
motion_player.config["fps"] = 50
motion_player.config["topology_file_name"] = None
"""

"""
# Example FBX
motion_player.config["file_name"] = "data/mocap/Muriel_Take4_Blumen_Baile.fbx"
motion_player.config["fps"] = 50
motion_player.config["topology_file_name"] = None
"""

"""
# Example NPZ
motion_player.config["file_name"] = "data/mocap/Muriel_Take2_Hibr_II.npz" 
motion_player.config["fps"] = 30
motion_player.config["topology_file_name"] = "data/configs/XSensLive_config.json"
"""

# Eleni
motion_player.config["file_name"] = "data/mocap/Eline_Session-002.npz" 
motion_player.config["fps"] = 30
motion_player.config["topology_file_name"] = "data/configs/XSensLive_config.json"


player = motion_player.MotionPlayer(motion_player.config)

"""
Setup OSC Sender
"""

motion_sender.config["ip"] = "127.0.0.1"
motion_sender.config["port"] = 9007

osc_sender = motion_sender.OscSender(motion_sender.config)

"""
Setup Motion GUI
"""

motion_gui.config["player"] = player
motion_gui.config["sender"] = osc_sender
motion_gui.config["view_scale"] = 1.0

app = QtWidgets.QApplication(sys.argv)
gui = motion_gui.MotionGui(motion_gui.config)

# set close event
def closeEvent():
    QtWidgets.QApplication.quit()
app.lastWindowClosed.connect(closeEvent) # myExitHandler is a callable

"""
Setup OSC Receiver
"""

motion_control.config["gui"] = gui
motion_control.config["ip"] = "0.0.0.0"
motion_control.config["port"] = 9002

osc_control = motion_control.MotionControl(motion_control.config)

"""
Start Application
"""

osc_control.start()
gui.show()
app.exec_()

osc_control.stop()