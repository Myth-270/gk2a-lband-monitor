#!/usr/bin/env bash
# lrit-monitor launcher (Linux / macOS)
# First run: creates .venv and installs. Then starts the web app and opens the browser.
# If exactly one SDR is connected it starts receiving with your last settings;
# otherwise pick the device in the page. Extra options are passed through, e.g.
#   ./start.sh --bias-tee        (power the LNA when auto-starting)
#   ./start.sh --host 0.0.0.0    (reach the UI from other devices on your network)
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"

if ! command -v "$PY" >/dev/null 2>&1; then
  echo "Python 3.9+ is required (sudo apt install python3 python3-venv)"; exit 1
fi
if [ ! -x .venv/bin/python ] || [ pyproject.toml -nt .venv/.installed ]; then
  echo "Setting up Python environment (first run takes a minute)..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install -q --upgrade pip
  .venv/bin/python -m pip install -q -e ".[plots]"
  touch .venv/.installed
fi

for t in rtl_sdr rtl_test hackrf_transfer hackrf_info; do
  command -v "$t" >/dev/null 2>&1 || echo "note: $t not found (Debian/Ubuntu: sudo apt install rtl-sdr hackrf)"
done

exec .venv/bin/python -m lritmon app --auto --open "$@"
