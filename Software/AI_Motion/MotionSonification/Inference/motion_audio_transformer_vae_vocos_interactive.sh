#!/bin/bash

# Set the path of the directory that contains the python script
SCRIPT_PATH=$(cd "$(dirname "$0")"; pwd -P)

# Change into the directory that contains the python script
cd "$SCRIPT_PATH"

# Run the Python script
uv run motion_audio_transformer_vae_vocos_interactive.py

# Exit shell
exit 0