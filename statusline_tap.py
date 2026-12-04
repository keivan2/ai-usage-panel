#!/usr/bin/env python3
"""Claude Code statusLine command: saves the status JSON (model, context, rate limits) for the panel.
If STATUSLINE_NEXT is set in .env, that command gets the same input and prints the terminal status line,
so an existing status line keeps working; otherwise a short built-in line is printed."""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server import CLAUDE_LIMITS, load_env  # noqa: E402

raw = sys.stdin.buffer.read()
try:
    CLAUDE_LIMITS.parent.mkdir(parents=True, exist_ok=True)
    tmp = CLAUDE_LIMITS.with_suffix(".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, CLAUDE_LIMITS)
except OSError:
    pass  # the panel is optional; never break the terminal status line

nxt = load_env().get("STATUSLINE_NEXT")
if nxt:
    sys.exit(subprocess.run(["sh", "-c", nxt], input=raw).returncode)

try:
    d = json.loads(raw)
except ValueError:
    d = {}
five = ((d.get("rate_limits") or {}).get("five_hour") or {}).get("used_percentage")
print(" · ".join(filter(None, [(d.get("model") or {}).get("display_name"),
                               five is not None and f"5h {round(five)}%"])))
