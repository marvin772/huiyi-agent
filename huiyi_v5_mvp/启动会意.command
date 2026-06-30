#!/bin/zsh
cd "$(dirname "$0")"
if [ -x /opt/anaconda3/bin/python ]; then
  /opt/anaconda3/bin/python -u scripts/start_desktop_app.py
else
  python3 -u scripts/start_desktop_app.py
fi
