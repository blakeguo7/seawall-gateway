#!/usr/bin/env python3
"""Writes .env with fresh random secrets. Leaves an existing one alone.

    python3 scripts/setup.py --site chat.example.com    # for a server, by its domain or its IP address
    python3 scripts/setup.py --local                    # to try it on your own machine, over plain http
"""

import argparse
import base64
import ipaddress
import os
import re
import secrets
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
where = parser.add_mutually_exclusive_group(required=True)
where.add_argument("--site", metavar="NAME")
where.add_argument("--local", action="store_true")
chosen = parser.parse_args()
if chosen.site and not re.fullmatch(r"[a-z0-9.-]+", chosen.site):
    sys.exit("give the name alone, such as chat.example.com, without https:// and without a port")

target = Path(__file__).resolve().parents[1] / ".env"
if target.exists():
    sys.exit(f"{target} exists already; its secrets are still needed, so it stays as it is")

local = chosen.local
https = ""
if chosen.site:
    try:
        ipaddress.ip_address(chosen.site)
        profile = "shortlived    # the only kind for an IP address: good for 6 days, renewed in time"
    except ValueError:
        profile = "classic"
    https = f"""
# HTTPS (compose.server.yaml). The certificate comes from Let's Encrypt. Read its terms at
# https://letsencrypt.org/repository/ and, if you agree, write "agreed" here.
LETS_ENCRYPT_TERMS=
SITE={chosen.site}
CERTIFICATE_PROFILE={profile}
COMPOSE_FILE=compose.yaml:compose.server.yaml

# Backups (ops/backup.py), such as gs:my-bucket:/ or a folder. Without BACKUP_PASSWORD nobody can read them,
# you included: keep a copy of it together with the copy of MASTER_KEYS.
BACKUP_REPOSITORY=
BACKUP_PASSWORD={secrets.token_hex(24)}
"""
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
{https}
# PORT=8000
# MAX_OPEN_ROOMS=5
# IDLE_MINUTES=15
# ROOM_CPUS=1
# ROOM_MEMORY_MB=1024
# On a Linux server prepared for them (README.md): a kernel of its own for each user, and disk limits
# ROOM_RUNTIME=runsc
# ROOM_FILES_SIZE=5g
# ROOM_STATE_SIZE=1g
"""
with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
    file.write(text)
print(f"wrote {target}")
