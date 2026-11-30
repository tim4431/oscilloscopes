#!/bin/bash
# Launch the oscilloscope window from the project venv (create it with ./setup.sh).
#   ./run.sh                 the scope on the bus (asks which if there are several)
#   ./run.sh --name rigol    that one;  ./run.sh --sim  a simulated scope
cd "$(dirname "$(readlink -f "$0")")"
if [ ! -x .venv/bin/python ]; then
    echo "No .venv found - run ./setup.sh first." >&2
    exit 1
fi
# Started from the desktop icon there is no terminal: keep a log instead.
if [ ! -t 1 ]; then
    mkdir -p data
    exec >> data/launcher.log 2>&1
    echo "=== $(date '+%F %T') ==="
fi
exec .venv/bin/python -m scopes_gui "$@"
