#!/usr/bin/env bash
# One-time setup per cloud session (about 30 s): Miai's own position checker, used by miai_position.py.
# The tool still works without it (link + advice), only the local "Miai check" is skipped.
set -euo pipefail
VIEWER="$HOME/.cache/miai-riichi-viewer"
VENV="$HOME/.cache/miai-venv"
[ -d "$VIEWER/.git" ] || git clone -q --depth 1 https://github.com/nanomena/miai-riichi-viewer "$VIEWER"
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install -q --disable-pip-version-check "riichienv==0.4.12" numpy pydantic fastapi
echo "ready: $VENV/bin/python tools/miai_position.py <table.json>"
