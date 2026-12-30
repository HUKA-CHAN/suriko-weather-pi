#!/bin/sh
cd "$(dirname "$0")" || exit 1
if pgrep -f "suriko_weathe[r]" >/dev/null; then exit 0; fi
export PATH=$PWD/.local-bin:$PATH
export PYTHONPATH=src
nohup .venv/bin/python -m suriko_weather --transport usb >> daemon.log 2>&1 &
