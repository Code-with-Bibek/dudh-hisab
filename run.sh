#!/bin/sh
# Run Dudh Hisab locally. No dependencies to install.
cd "$(dirname "$0")"
python3 server.py "$@"
