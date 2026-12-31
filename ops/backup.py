#!/usr/bin/env python3
"""Backs up what cannot be made again: the database, and every user's files and conversations.

    sudo python3 ops/backup.py run             # every night, by seawall-backup.timer
    sudo python3 ops/backup.py list
    sudo python3 ops/backup.py fetch DIR       # copy a backup into a folder, to look for something in it
    sudo python3 ops/backup.py restore         # put everything back, on this server or on a new one

restic does the storing: encrypted, and only what has changed since the last time. Where to is
BACKUP_REPOSITORY in .env, "gs:<bucket>:/" for Google Cloud Storage or the path of a folder; on a machine
of Google's, the machine itself has the right to the bucket and there is no key to keep.

Without BACKUP_PASSWORD nobody can read the backups, and without MASTER_KEYS nobody can read the API keys
in them. Both are in .env and not in the backup: keep a copy of them somewhere else.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
# The three can be set for tests, to work on another service than the one of this folder.
ENV_FILE = Path(os.environ.get("SEAWALL_ENV", HERE / ".env"))
STATE = Path(os.environ.get("SEAWALL_STATE", "/var/lib/seawall"))
COMPOSE = ["docker", "compose", *shlex.split(os.environ.get("SEAWALL_COMPOSE", ""))]

RESTIC = "restic/restic:0.20.0"
KEEP = "30d"
DATABASE = ".seawall/data/server/sessions.db"  # in a user's state volume
COPY = ".backup.db"  # what is backed up in its place


class Failed(Exception):
    pass


def settings() -> dict[str, str]:
    lines = (line.partition("#")[0].strip() for line in ENV_FILE.read_text().splitlines())
    return dict(line.split("=", 1) for line in lines if "=" in line)


def call(command: list[str], *, ok: tuple[int, ...] = (0,), **options) -> subprocess.CompletedProcess[bytes]:
    if "input" not in options:
        options["stdin"] = subprocess.DEVNULL
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=HERE, **options)
    if done.returncode not in ok:
        said = done.stderr.decode(errors="replace").strip()[-600:]
        raise Failed(f"{' '.join(command[:2])} ... {command[-1][:60]!r} ended with {done.returncode}: {said}")
    return done


def lines(command: list[str]) -> list[str]:
    return call(command).stdout.decode().split()


class Backup:
    def __init__(self) -> None:
        env = settings()
        self.repository, self.password = env.get("BACKUP_REPOSITORY", ""), env.get("BACKUP_PASSWORD", "")
        if not self.repository or not self.password:
            raise Failed(f"BACKUP_REPOSITORY and BACKUP_PASSWORD are not both set in {ENV_FILE}")
        self.prefix = env.get("ROOM_PREFIX", "seawall")
        self.sizes = {"files": env.get("ROOM_FILES_SIZE", ""), "state": env.get("ROOM_STATE_SIZE", "")}
        self.label = f"{self.prefix}.room"

    # --- pieces ---------------------------------------------------------------------------------

    def restic(self, *args: str, volumes: list[str] = (), writable: bool = False, **options):  # type: ignore[no-untyped-def]
        mode = "rw" if writable else "ro"
        mounts = [f"{self.prefix}-backup-service:/data/service:{mode}", f"{self.prefix}-backup-cache:/root/.cache",
                  *(f"{name}:/data/{name}:{mode}" for name in volumes)]
        if self.repository.startswith("/"):
            Path(self.repository).mkdir(parents=True, exist_ok=True)
            mounts.append(f"{self.repository}:{self.repository}")
        command = ["docker", "run", "--rm", "--name", f"{self.prefix}-backup", "--memory", "1g", "--cpus", "1", "--log-driver", "none",
                   "-e", "RESTIC_REPOSITORY", "-e", "RESTIC_PASSWORD", "-e", "GOMEMLIMIT=800MiB"]
        for mount in [*mounts, *options.pop("mounts", [])]:
            command += ["-v", mount]
        secret = {**os.environ, "RESTIC_REPOSITORY": self.repository, "RESTIC_PASSWORD": self.password}
        return call([*command, RESTIC, *args], env=secret, **options)

    def service(self, command: str, **options) -> bytes:  # type: ignore[no-untyped-def]
        """Run a command in the volume for the part of the backup that is not a user's: the export of the database."""
        return call(["docker", "run", "--rm", "-i", "--network", "none", "-v", f"{self.prefix}-backup-service:/service", "-w", "/service",
                     "--entrypoint", "sh", RESTIC, "-c", command], **options).stdout

    def volumes(self) -> list[str]:
        return sorted(lines(["docker", "volume", "ls", "--filter", f"label={self.label}", "--format", "{{.Name}}"]))

    def in_state(self, volume: str, code: str) -> None:
        """Run Python where the user's Seawall keeps its state: inside it if it runs, so that SQLite's locks hold."""
        room = volume.removesuffix("-state") + "-seawall"
        python = "/opt/seawall/bin/python"
        if room in lines(["docker", "ps", "--filter", f"label={self.label}", "--format", "{{.Names}}"]):
            call(["docker", "exec", room, python, "-c", code])
        else:
            call(["docker", "run", "--rm", "--network", "none", "-v", f"{volume}:/state", "--entrypoint", python, "seawall:local", "-c", code])

    # --- backing up -----------------------------------------------------------------------------

    def run(self) -> dict[str, object]:
        problems = []
        dump = call([*COMPOSE, "exec", "-T", "mysql", "sh", "-c", "MYSQL_PWD=\"$MYSQL_PASSWORD\" exec mysqldump "
                     "-ugateway --single-transaction --no-tablespaces --hex-blob gateway"]).stdout
        if b"-- Dump completed" not in dump[-200:]:
            raise Failed("the export of the database is not complete")
        self.service("umask 077; cat > gateway.sql", input=dump)

        volumes = self.volumes()
        states = [name for name in volumes if name.endswith("-state")]
        for name in states:
            try:
                self.in_state(name, f"""
import os, sqlite3
os.chdir("/state")
if os.path.lexists("{COPY}"): os.remove("{COPY}")
if os.path.exists("{DATABASE}"):
    copy = sqlite3.connect("{COPY}")
    sqlite3.connect("{DATABASE}", timeout=30).backup(copy)
    assert copy.execute("PRAGMA quick_check").fetchone() == ("ok",)
""")
            except Failed as exc:  # the others are still worth saving
                problems.append(f"the conversations in {name} could not be copied: {exc}")

        if self.restic("cat", "config", ok=(0, 10)).returncode == 10:
            self.restic("init")
        left_out = [f"/data/*-state/{DATABASE}*", "/data/*-files/.cache", "/data/*-files/.npm/_cacache"]
        done = self.restic("backup", "--json", "--quiet", "--host", self.prefix, *(f"--exclude={path}" for path in left_out), "/data",
                           volumes=volumes, ok=(0, 3))
        said = [json.loads(line) for line in done.stdout.decode().splitlines()]
        summary = next(message for message in said if message["message_type"] == "summary")
        if done.returncode == 3:
            problems.append(f"some files could not be read: {done.stderr.decode(errors='replace')[:500]}")
        for name in states:
            self.in_state(name, f"import os; os.path.lexists('/state/{COPY}') and os.remove('/state/{COPY}')")

        # Is it really there, and can it be read back?
        back = self.restic("dump", summary["snapshot_id"], "/data/service/gateway.sql").stdout
        if back != dump:
            raise Failed("what came back from the backup is not what went in")
        self.service("rm gateway.sql")
        self.restic("forget", "--host", self.prefix, "--keep-within", KEEP, "--prune")
        self.restic("check", "--read-data-subset=5%")
        return {"problems": problems, "snapshot": summary["snapshot_id"][:8], "users": len(states),
                "files": summary["total_files_processed"], "bytes": summary["total_bytes_processed"], "added": summary["data_added_packed"]}

    # --- getting it back ------------------------------------------------------------------------

    def fetch(self, snapshot: str, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.restic("restore", f"{snapshot}:/data", "--target", "/out", mounts=[f"{folder.resolve()}:/out"])

    def restore(self, snapshot: str) -> None:
        """Everything as it was. What is newer than the backup is lost."""
        found = self.restic("ls", "--json", snapshot, "/data").stdout.decode().splitlines()
        names = sorted({entry["name"] for entry in map(json.loads, found) if entry.get("type") == "dir" and entry["path"].count("/") == 2})
        volumes = [name for name in names if name != "service"]

        call([*COMPOSE, "stop", "gateway", "keeper"])
        if rooms := lines(["docker", "ps", "-aq", "--filter", f"label={self.label}"]):
            call(["docker", "rm", "-f", *rooms])
        if networks := lines(["docker", "network", "ls", "-q", "--filter", f"label={self.label}"]):
            call(["docker", "network", "rm", *networks])
        self.create(sorted(set(volumes) - set(self.volumes())))
        self.restic("restore", f"{snapshot}:/data", "--target", "/data", "--delete", volumes=volumes, writable=True)
        for name in volumes:
            if name.endswith("-state"):
                self.in_state(name, f"""
import os
os.chdir("/state")
for end in ("", "-wal", "-shm"):
    if os.path.lexists("{DATABASE}" + end): os.remove("{DATABASE}" + end)
if os.path.exists("{COPY}"): os.replace("{COPY}", "{DATABASE}")
""")
        call([*COMPOSE, "up", "-d", "--wait", "mysql"])
        call([*COMPOSE, "exec", "-T", "mysql", "sh", "-c", 'MYSQL_PWD="$MYSQL_PASSWORD" exec mysql -ugateway gateway'],
             input=self.service("cat gateway.sql && rm gateway.sql"))
        call([*COMPOSE, "up", "-d", "--wait"])


    def create(self, volumes: list[str]) -> None:
        """Make users' volumes with their limits, and make sure that the limits hold.

        Docker forgets to limit a volume that has the name of one it deleted since it was started.
        """
        for attempt in range(2):
            for name in volumes:
                user, part = name.removeprefix(f"{self.prefix}-").split("-")
                size = ["--opt", f"size={self.sizes[part]}"] if self.sizes[part] else []
                call(["docker", "volume", "create", "--label", f"{self.label}={user}", *size, name])
            if all(self.is_limited(name) for name in volumes):
                return
            if attempt == 0:
                call(["docker", "volume", "rm", *volumes])
                call(["systemctl", "restart", "docker"])
        raise Failed("Docker does not limit the size of the volumes, although .env says so")

    def is_limited(self, volume: str) -> bool:
        size = self.sizes[volume.rsplit("-", 1)[1]].lower().removesuffix("b")
        if not size:
            return True
        wanted = float(size.rstrip("kmgt")) * 1024 ** " kmgt".index(size[-1] if size[-1] in "kmgt" else " ")
        shown = call(["docker", "run", "--rm", "--network", "none", "-v", f"{volume}:/x", "--entrypoint", "df", RESTIC, "-P", "-k", "/x"])
        return int(shown.stdout.split()[-5]) * 1024 <= wanted * 1.01


def report(result: dict[str, object]) -> None:
    """For ops/watch.py, which raises the alarm when this says something is wrong, or gets too old."""
    folder = STATE / "status"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "backup.json").write_text(json.dumps({"at": time.time(), **result}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="make a backup now")
    commands.add_parser("list", help="show the backups there are")
    fetch = commands.add_parser("fetch", help="copy a backup into a folder")
    fetch.add_argument("folder", type=Path)
    restore = commands.add_parser("restore", help="put everything back; what is newer than the backup is lost")
    restore.add_argument("--yes", action="store_true", help="do not ask")
    for command in (fetch, restore):
        command.add_argument("--snapshot", default="latest", help="which one, from the list")
    args = parser.parse_args()

    STATE.mkdir(parents=True, exist_ok=True)
    lock = (STATE / "backup.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another backup is running")
    try:
        backup = Backup()
        if args.command == "run":
            result = backup.run()
            report({"ok": not result["problems"], **result})
            print(json.dumps(result))
            sys.exit(1 if result["problems"] else 0)
        if args.command == "list":
            print(backup.restic("snapshots", "--compact").stdout.decode())
        elif args.command == "fetch":
            backup.fetch(args.snapshot, args.folder)
        elif args.yes or input("This replaces the database and all users' files with the backup. Type yes: ") == "yes":
            backup.restore(args.snapshot)
    except Failed as exc:
        if args.command == "run":
            report({"ok": False, "problems": [str(exc)]})
        sys.exit(f"failed: {exc}")


if __name__ == "__main__":
    main()
