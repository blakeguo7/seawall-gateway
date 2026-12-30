#!/usr/bin/env python3
"""Writes .env with fresh random secrets. Leaves an existing one alone.

    python3 scripts/setup.py            # for a server, behind HTTPS
    python3 scripts/setup.py --local    # to try it on your own machine, over plain http
"""

import base64
import os
import secrets
import sys
from pathlib import Path

target = Path(__file__).resolve().parents[1] / ".env"
if target.exists():
    sys.exit(f"{target} exists already; its secrets are still needed, so it stays as it is")

local = "--local" in sys.argv[1:]
text = f"""\
# Made by scripts/setup.py. Keep a copy in a safe place, away from the database's backups: without
# MASTER_KEYS nobody can read the stored API keys any more, and with both, anybody can.
MASTER_KEYS=1:{base64.b64encode(secrets.token_bytes(32)).decode()}
MYSQL_PASSWORD={secrets.token_hex(24)}
KEEPER_TOKEN={secrets.token_hex(24)}

# false only on your own machine: then the login cookie also travels over plain http
COOKIE_SECURE={"false" if local else "true"}
# the pages about the API at /docs
DOCS={"true" if local else "false"}

# PORT=8000
# MAX_OPEN_ROOMS=5
# IDLE_MINUTES=15
# ROOM_CPUS=1
# ROOM_MEMORY_MB=1024
# On a Linux server prepared for them (see Seawall's docs/container.md):
# ROOM_RUNTIME=runsc
# ROOM_FILES_SIZE=5g
# ROOM_STATE_SIZE=1g
"""
with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
    file.write(text)
print(f"wrote {target}")
