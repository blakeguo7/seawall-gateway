#!/usr/bin/env python3
"""Looks whether the service is well, every five minutes (seawall-watch.timer), and writes down what is not.

The gateway shows the result at /api/status, and answers 503 when something is wrong or when this program
has stopped writing. Something outside asks there and sends the mail: on Google Cloud an uptime check, set
up by ops/google-cloud.sh. So the alarm also works when the whole server is gone.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import ssl
import time
from pathlib import Path

from backup import COMPOSE, HERE, STATE, Failed, call, settings

FULL = 0.85  # of a disk
SHORT = 300 * 1024 * 1024  # bytes of memory left
OLD_BACKUP = 26 * 3600


def disks() -> str | None:
    for path in ("/", "/var/lib/docker"):
        disk, stat = shutil.disk_usage(path), os.statvfs(path)
        files = 1 - stat.f_favail / stat.f_files if stat.f_files else 0
        if max(disk.used / disk.total, files) > FULL:
            return f"{path} is {disk.used / disk.total:.0%} full ({files:.0%} of its files)"
    return None


def memory() -> str | None:
    fields = dict(line.split(":") for line in Path("/proc/meminfo").read_text().splitlines())
    left = int(fields["MemAvailable"].split()[0]) * 1024
    return f"{left // 1024 ** 2} MB of memory left" if left < SHORT else None


def containers() -> str | None:
    shown = call([*COMPOSE, "ps", "--all", "--format", "json"]).stdout.decode().splitlines()
    found = {c["Service"]: c for c in map(json.loads, shown)}
    wanted = set(call([*COMPOSE, "config", "--services"]).stdout.decode().split())
    bad = sorted(name for name in wanted if found.get(name, {}).get("State") != "running" or found[name].get("Health") not in ("healthy", "starting"))
    return f"not running well: {', '.join(bad)}" if bad else None


def backups() -> str | None:
    if not settings().get("BACKUP_REPOSITORY"):
        return "there are no backups: BACKUP_REPOSITORY is not set"
    try:
        last = json.loads((STATE / "status" / "backup.json").read_text())
    except FileNotFoundError:
        return "there has been no backup yet"
    if not last["ok"]:
        return f"the last backup failed: {'; '.join(last['problems'])}"
    hours = (time.time() - last["at"]) / 3600
    return f"the last backup is {hours:.0f} hours old" if hours * 3600 > OLD_BACKUP else None


def certificate() -> str | None:
    """As a browser sees it. nginx renews it when a third of its time is left; at a quarter something is wrong."""
    site = settings().get("SITE")
    if not site:
        return None
    try:
        with socket.create_connection(("127.0.0.1", 443), 10) as plain, ssl.create_default_context().wrap_socket(plain, server_hostname=site) as tls:
            begin, end = (ssl.cert_time_to_seconds(tls.getpeercert()[key]) for key in ("notBefore", "notAfter"))  # type: ignore[index]
    except OSError as exc:
        return f"HTTPS does not work: {exc}"
    left = end - time.time()
    return f"the certificate ends in {left / 3600:.0f} hours and has not been renewed" if left < (end - begin) / 4 else None


CHECKS = {"disk": disks, "memory": memory, "containers": containers, "backup": backups, "certificate": certificate}


def main() -> None:
    problems = {}
    for name, check in CHECKS.items():
        try:
            said = check()
        except (Failed, OSError, ValueError, KeyError) as exc:
            said = f"cannot tell: {type(exc).__name__}: {exc}"
        if said:
            problems[name] = said
            print(f"{name}: {said}")  # to the journal, where the operator finds the details
    folder = STATE / "status"
    folder.mkdir(parents=True, exist_ok=True)
    new = folder / "status.json.new"
    new.write_text(json.dumps({"at": time.time(), "problems": sorted(problems)}))  # only the names: anybody can ask
    new.chmod(0o644)
    new.replace(folder / "status.json")


if __name__ == "__main__":
    os.chdir(HERE)
    main()
