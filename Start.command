#!/bin/bash
# Opens Orchestra Personnel in its own window on a Mac, running from source with Python 3.11+.
# (Most people should use the Mac app from the GitHub releases instead.)
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Setting up for the first time..."
  python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt || {
    echo "Setup failed. Is Python 3.11 or newer installed? (python.org/downloads)"; read -r; exit 1; }
fi
exec .venv/bin/python desktop.py
