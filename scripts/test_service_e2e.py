#!/usr/bin/env python3
"""The whole service on real containers: two users, and everything one might try against the other.

Starts compose.yaml under names and networks of its own (a running service is not touched), plays the
model provider, and removes everything afterwards. Needs Docker and the images ``seawall:local`` and
``seawall-gate:local`` (README.md says how to build them); no API key.

    python3 scripts/test_service_e2e.py            # or: pytest scripts/test_service_e2e.py -v

On a server with gVisor and with Docker's data on XFS with pquota, set SEAWALL_E2E_SERVER=1 to give the rooms
a kernel of their own and disk limits, and to check those too. SEAWALL_E2E_SERVER=gvisor leaves the disk out.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
PASSWORD, KEY = "correct horse battery", "sk-e2e-0123456789-SECRET"
IDLE_SECONDS = 20
ON_SERVER = os.environ.get("SEAWALL_E2E_SERVER", "")
# On a server another name each time: Docker does not limit a volume whose name it has had before.
PROJECT = PREFIX = "seawall-e2e" + (f"-{secrets.token_hex(2)}" if ON_SERVER else "")
PROTECTIONS = {
    **({"ROOM_RUNTIME": "runsc"} if ON_SERVER else {}),
    **({"ROOM_FILES_SIZE": "300m", "ROOM_STATE_SIZE": "100m"} if ON_SERVER == "1" else {}),
}

# The provider: says which keys are good, and plays the model. "RUN <command>" makes it call the bash tool.
PROVIDER = r'''
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def allowed(self):
        ok = self.headers.get("authorization") == "Bearer KEY"
        self.send_response(200 if ok else 401); self.send_header("content-type", "text/event-stream"); self.end_headers()
        return ok
    def do_GET(self):
        self.allowed() and self.wfile.write(b'{"data": []}')
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if not self.allowed(): return
        if self.path == "/v1/messages":  # Claude's interface
            for event in (
                {"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "m", "content": [],
                    "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 9, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": f"up to {body['max_tokens']} tokens"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}},
                {"type": "message_stop"},
            ): self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
            return
        last = body["messages"][-1]
        text = last["content"] if isinstance(last["content"], str) else "".join(p.get("text", "") for p in last["content"])
        if last["role"] == "user" and "RUN " in text:
            call = {"index": 0, "id": "c1", "type": "function",
                    "function": {"name": "bash", "arguments": json.dumps({"command": text.split("RUN ", 1)[1]})}}
            deltas = [({"role": "assistant", "tool_calls": [call]}, None), ({}, "tool_calls")]
        else:
            deltas = [({"role": "assistant", "content": "done"}, None), ({}, "stop")]
        base = {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "m"}
        chunks = [{**base, "choices": [{"index": 0, "delta": d, "finish_reason": f}]} for d, f in deltas]
        chunks.append({**base, "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}})
        for chunk in chunks: self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
ThreadingHTTPServer(("0.0.0.0", 9000), Provider).serve_forever()
'''.replace("KEY", KEY)


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, errors="replace", timeout=300)
    assert not check or done.returncode == 0, done.stdout + done.stderr
    return (done.stdout + done.stderr).strip()


def docker_works() -> bool:
    try:
        return subprocess.run(["docker", "image", "inspect", "seawall:local", "seawall-gate:local"], capture_output=True).returncode == 0
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not docker_works(), reason="needs Docker and the two Seawall images")


class User:
    """Someone at the other end of the gateway."""

    def __init__(self, service: Service, name: str, invite: str) -> None:
        self.service, self.name = service, name
        self.http = httpx.Client(base_url=service.url, trust_env=False, timeout=60)
        self.http.post("/api/register", json={"invite": invite, "username": name, "password": PASSWORD}).raise_for_status()
        answer = self.http.post("/api/login", json={"username": name, "password": PASSWORD, "token": True})
        self.http.headers["Authorization"] = f"Bearer {answer.raise_for_status().json()['token']}"
        self.http.put("/api/key", json={"provider": "e2e", "model": "m", "key": KEY}).raise_for_status()
        self.id = int(service.sql(f"SELECT id FROM users WHERE username = '{name}'"))

    @property
    def container(self) -> str:
        return f"{PREFIX}-{self.id}-seawall"

    def enter(self) -> None:
        """Open the room if it is closed."""
        self.http.get("/v1/sessions").raise_for_status()

    def sh(self, command: str) -> str:
        """Run a command where the user's agent runs its commands."""
        return docker("exec", self.container, "bash", "-c", command, check=False)

    def ask(self, session: str, text: str) -> str:
        """Send a message, approve what it asks for, and return what the tools printed."""
        self.http.post(f"/v1/sessions/{session}/messages", json={"text": text}).raise_for_status()
        output, deadline = "", time.monotonic() + 60
        while time.monotonic() < deadline:
            for waiting in self.http.get(f"/v1/sessions/{session}/approvals", params={"status": "pending"}).json()["approvals"]:
                self.http.post(f"/v1/sessions/{session}/approvals/{waiting['id']}", json={"approved": True})
            run = self.http.get(f"/v1/sessions/{session}/runs", params={"limit": 1}).json()["runs"][0]
            if run["finished_at"]:
                assert run["stop_reason"] == "completed", run
                events = self.http.get(f"/v1/sessions/{session}/events", params={"until_run": run["id"]}).text
                for line in re.findall(r"^data: (.*)$", events.replace("\r", ""), re.M):
                    event = json.loads(line)
                    if event["type"] == "tool.completed" and event["data"]["run_id"] == run["id"]:
                        output += event["data"]["output"]
                return output
            time.sleep(0.1)
        raise AssertionError("the run did not end")


class Service:
    def __init__(self, folder: Path) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.secrets = {
            "MASTER_KEYS": f"1:{base64.b64encode(secrets.token_bytes(32)).decode()}",
            "MYSQL_PASSWORD": secrets.token_hex(16), "KEEPER_TOKEN": secrets.token_hex(16),
        }
        self.env_file = folder / "env"
        self.env_file.write_text("".join(f"{k}={v}\n" for k, v in {
            **self.secrets, "PORT": self.port, "COOKIE_SECURE": "false", "ROOM_PREFIX": PREFIX, "ROOM_NETWORKS": "10.208.0.0/12",
            "IDLE_MINUTES": IDLE_SECONDS / 60, "MAX_OPEN_ROOMS": 2, **PROTECTIONS,
        }.items()))
        (folder / "provider.py").write_text(PROVIDER)
        (folder / "providers.json").write_text(json.dumps({"e2e": {
            "name": "E2E", "example_model": "m", "base_url": "http://provider:9000/v1",
        }, "like-claude": {
            "name": "Like Claude", "example_model": "m", "base_url": "http://provider:9000/v1", "api": "claude-api",
        }}))
        (folder / "extra.yaml").write_text(json.dumps({"services": {
            "gateway": {"environment": {"GATEWAY_PROVIDERS_FILE": "/providers.json"},
                        "volumes": [f"{folder / 'providers.json'}:/providers.json:ro"]},
            "provider": {"image": "seawall-gate:local", "entrypoint": ["python3", "/provider.py"], "networks": ["doors"],
                         "volumes": [f"{folder / 'provider.py'}:/provider.py:ro"], "healthcheck": {"disable": True}, "init": True},
        }}))
        self._compose = ["compose", "-p", PROJECT, "--env-file", str(folder / "env"),
                         "-f", str(ROOT / "compose.yaml"), "-f", str(folder / "extra.yaml")]

    def compose(self, *args: str, check: bool = True) -> str:
        return docker(*self._compose, *args, check=check)

    def sql(self, query: str) -> str:
        out = self.compose("exec", "-T", "mysql", "sh", "-c", f'mysql -N -ugateway -p"$MYSQL_PASSWORD" gateway -e "{query}" 2>/dev/null')
        return out.strip()

    def rooms(self) -> set[str]:
        return set(docker("ps", "--filter", f"label={PREFIX}.room", "--format", "{{.Names}}").split())

    def clean_up(self) -> None:
        docker("volume", "rm", "-f", f"{PREFIX}-backup-cache", f"{PREFIX}-backup-service", check=False)
        self._remove(["rm", "-f"], ("ps", "-aq"))
        self.compose("down", "-v", "--remove-orphans", check=False)
        self._remove(["network", "rm"], ("network", "ls", "-q"))
        self._remove(["volume", "rm"], ("volume", "ls", "-q"))

    @staticmethod
    def _remove(command: list[str], listing: tuple[str, ...]) -> None:
        found = docker(*listing, "--filter", f"label={PREFIX}.room", check=False).split()
        if found:
            docker(*command, *found, check=False)


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    service = Service(tmp_path_factory.mktemp("service"))
    service.clean_up()
    try:
        service.compose("up", "-d", "--build", "--wait")
        yield service
    except AssertionError:
        print(service.compose("logs", "--tail", "40", check=False))
        raise
    finally:
        service.clean_up()


@pytest.fixture(scope="module")
def people(service) -> tuple[User, User]:
    codes = service.compose("exec", "-T", "gateway", "python", "-m", "gateway", "invite", "--count", "2").split()
    return User(service, "alice", codes[0]), User(service, "bob", codes[1])


@pytest.fixture
def alice(people) -> User:
    people[0].enter()
    return people[0]


@pytest.fixture
def bob(people) -> User:
    people[1].enter()
    return people[1]


# --- one user -----------------------------------------------------------------------------------


def test_a_new_users_first_request_opens_their_room_and_the_agent_works(service, people):
    alice, bob = people
    assert service.rooms() == set()
    with ThreadPoolExecutor() as pool:
        list(pool.map(User.enter, people))
    assert service.rooms() == {f"{PREFIX}-{user.id}-{part}" for user in people for part in ("seawall", "gate")}

    alice.http.put("/v1/files/content", params={"path": "diary/secret.txt"}, content=b"alice's secret\n").raise_for_status()
    session = alice.http.post("/v1/sessions", json={"cwd": "diary", "title": "alice's work"}).raise_for_status().json()
    assert "cron_create" in session["spec"]["disallowed_tools"] and "web_search" not in session["spec"]["disallowed_tools"]
    assert alice.ask(session["id"], "RUN tr a-z A-Z < secret.txt | tee loud.txt") == "ALICE'S SECRET"
    assert alice.http.get("/v1/files/content", params={"path": "diary/loud.txt"}).content == b"ALICE'S SECRET\n"


def test_a_provider_with_another_interface_can_be_chosen(alice):
    use = lambda provider: alice.http.put("/api/key", json={"provider": provider, "model": "m", "key": KEY}).raise_for_status()  # noqa: E731
    use("like-claude")
    try:
        session = alice.http.post("/v1/sessions", json={}).json()["id"]
        alice.ask(session, "hello")
        assert "up to 32000 tokens" in alice.http.get(f"/v1/sessions/{session}/messages").text
        alice.http.delete(f"/v1/sessions/{session}").raise_for_status()
    finally:
        use("e2e")


def test_the_web_page_is_there(service):
    page = httpx.get(service.url, trust_env=False)
    script = re.search(r'src="(/assets/[^"]+\.js)"', page.text)
    assert page.status_code == 200 and script and "default-src 'self'" in page.headers["content-security-policy"]
    assert httpx.get(service.url + script[1], trust_env=False).status_code == 200


def test_events_come_through_as_they_happen(alice):
    session = alice.http.post("/v1/sessions", json={}).json()["id"]
    run = alice.http.post(f"/v1/sessions/{session}/messages", json={"text": "RUN echo hi"}).json()
    with alice.http.stream("GET", run["events_url"], timeout=15) as stream:
        for line in stream.iter_lines():  # the run waits for an answer, so nothing may be held back
            if line.startswith("event: approval.requested"):
                break
        else:
            raise AssertionError("the stream ended without the request")
    assert alice.http.post(f"/v1/sessions/{session}/interrupt").json() == {"interrupted": True}


# --- one user against another -------------------------------------------------------------------


def test_bob_cannot_see_or_touch_anything_of_alices_through_the_gateway(alice, bob):
    sessions = alice.http.get("/v1/sessions").json()["sessions"]
    assert sessions and bob.http.get("/v1/sessions").json()["sessions"] == []
    for session in sessions:
        path = f"/v1/sessions/{session['id']}"
        attempts = [("GET", path), ("DELETE", path), ("GET", f"{path}/messages"), ("GET", f"{path}/events"), ("GET", f"{path}/audit"),
                    ("GET", f"{path}/approvals"), ("GET", f"{path}/runs"), ("POST", f"{path}/interrupt")]
        assert {bob.http.request(method, url).status_code for method, url in attempts} == {404}
        assert bob.http.post(f"{path}/messages", json={"text": "RUN cat secret.txt"}).status_code == 404
    assert "diary" not in bob.http.get("/v1/files").text
    assert bob.http.get("/v1/files/content", params={"path": "diary/secret.txt"}).status_code == 404
    for outside in ("../../../state/.seawall/data/server/sessions.db", "/etc/passwd", "/state/.seawall/settings.json"):
        assert bob.http.get("/v1/files/content", params={"path": outside}).status_code == 403
    assert len(alice.http.get("/v1/sessions").json()["sessions"]) == len(sessions)


def test_bobs_agent_cannot_reach_anything_but_its_own_room(service, alice, bob):
    """Every container of the service and of Alice's room, by every address it has, from inside Bob's room."""
    targets = []
    for name in [f"{PREFIX}-{alice.id}-seawall", f"{PREFIX}-{alice.id}-gate", f"{PREFIX}-{bob.id}-gate",
                 *service.compose("ps", "--format", "{{.Name}}").split()]:
        networks = json.loads(docker("inspect", name, "--format", "{{json .NetworkSettings.Networks}}"))
        for network, details in networks.items():
            if network != f"{PREFIX}-{bob.id}-network":
                targets.append((name, details["IPAddress"]))
    assert len(targets) >= 9  # Alice's three, Bob's gate, the gateway's three, keeper, mysql, provider

    def open_ports(addresses: list[str]) -> str:
        checks = " ".join(f"{ip}:{port}" for ip in addresses for port in (8765, 8766, 3128, 8000, 9000, 3306))
        return bob.sh("for t in " + checks + "; do (timeout 2 bash -c \"</dev/tcp/${t%:*}/${t#*:}\" 2>/dev/null && echo $t) & done; wait")

    own_gate = json.loads(docker("inspect", f"{PREFIX}-{bob.id}-gate", "--format", "{{json .NetworkSettings.Networks}}"))
    own_gate = own_gate[f"{PREFIX}-{bob.id}-network"]["IPAddress"]
    assert sorted(open_ports([own_gate]).split()) == [f"{own_gate}:{port}" for port in (3128, 8765, 8766)]  # the probe does find open ports
    assert open_ports([ip for _, ip in targets]) == ""
    # nor through the gate, which is the one thing it can talk to
    for _, ip in targets:
        assert "403" in bob.sh(f"curl -sS -m 5 https://{ip}/ 2>&1") and "403" in bob.sh(f"curl -sS -m 5 -o /dev/null -w '%{{http_code}}' http://{ip}:8765/")
    for name in ("mysql", "keeper", "gateway", f"{PREFIX}-{alice.id}-gate"):
        assert "Could not resolve" in bob.sh(f"curl -sS -m 5 --noproxy '*' http://{name}/ 2>&1")
    assert "No such file" in bob.sh("ls /var/run/docker.sock")


def test_the_rooms_share_no_secret(service, alice, bob):
    env = {user.name: dict(line.split("=", 1) for line in user.sh("env").splitlines() if "=" in line) for user in (alice, bob)}
    assert env["alice"]["SEAWALL_SERVER_TOKEN"] != env["bob"]["SEAWALL_SERVER_TOKEN"]
    assert not any(KEY in value for user in env.values() for value in user.values())  # the gate has it
    for name, value in service.secrets.items():
        assert not any(value.split(":")[-1] in v for user in env.values() for v in user.values()), name


def test_the_database_does_not_give_away_a_key(service, alice):
    dump = service.compose("exec", "-T", "mysql", "sh", "-c", 'mysqldump --hex-blob --no-tablespaces -ugateway -p"$MYSQL_PASSWORD" gateway 2>/dev/null')
    assert "alice" in dump and KEY not in dump and KEY.encode().hex().upper() not in dump.upper() and PASSWORD not in dump
    logs = service.compose("logs")
    assert KEY not in logs and PASSWORD not in logs


@pytest.mark.skipif(not ON_SERVER, reason="needs a Linux server with gVisor")
def test_on_a_server_every_user_has_a_kernel_of_their_own(alice):
    assert "gvisor" in alice.sh("uname -r")
    many = alice.sh("for i in $(seq 400); do sleep 60 & done; ls /proc | grep -c '^[0-9]'; pkill sleep")
    assert int(many.split()[-1]) > 300 and alice.http.get("/v1/sessions").status_code == 200


@pytest.mark.skipif(ON_SERVER != "1", reason="needs a Linux server whose Docker data is on XFS with pquota")
def test_a_user_who_fills_their_disk_stops_only_themselves(alice, bob):
    for place in ("/home/agent", "/state"):
        assert "No space left" in alice.sh(f"head -c 400M /dev/zero 2>&1 > {place}/big")
        assert int(alice.sh(f"stat -c %s {place}/big")) <= 300 * 1024 ** 2
        assert alice.http.get("/v1/sessions").status_code == 200  # Seawall itself goes on
        assert bob.sh(f"head -c 50M /dev/zero > {place}/some && stat -c %s {place}/some && rm {place}/some") == str(50 * 1024 ** 2)
        alice.sh(f"rm {place}/big")


# --- opening and closing ------------------------------------------------------------------------


def test_a_third_user_waits_until_there_is_a_place(service, alice, bob):
    code = service.compose("exec", "-T", "gateway", "python", "-m", "gateway", "invite")
    carol = User(service, "carol", code)
    answer = carol.http.get("/v1/sessions")
    assert answer.status_code == 503 and answer.json()["error"]["code"] == "all_rooms_taken"


def test_a_restart_of_the_gateway_interrupts_nobody(service, alice):
    session = alice.http.post("/v1/sessions", json={}).json()["id"]
    before = docker("inspect", alice.container, "--format", "{{.Id}}")
    service.compose("restart", "gateway")
    service.compose("up", "-d", "--wait")
    assert alice.http.get(f"/v1/sessions/{session}").status_code == 200  # still logged in, too
    assert docker("inspect", alice.container, "--format", "{{.Id}}") == before


def test_an_unused_room_closes_and_comes_back_with_everything_in_it(service, alice, bob):
    sessions = alice.http.get("/v1/sessions").json()["sessions"]
    deadline = time.monotonic() + IDLE_SECONDS * 2.5
    while service.rooms():
        assert time.monotonic() < deadline, "the rooms stayed open"
        time.sleep(0.5)
    started = time.monotonic()
    assert alice.http.get("/v1/files/content", params={"path": "diary/secret.txt"}).content == b"alice's secret\n"
    print(f"\nopening a room again took {time.monotonic() - started:.1f} s")
    assert alice.http.get("/v1/sessions").json()["sessions"] == sessions
    session = next(s["id"] for s in sessions if s["title"] == "alice's work")
    alice.enter()
    assert alice.ask(session, "RUN cat loud.txt") == "ALICE'S SECRET"


def test_everyone_chooses_for_themselves_how_far_their_agent_gets(alice, bob):
    def look(user: User, url: str) -> str:
        return user.sh(f"curl -sS -m 15 -o /dev/null -w '%{{http_code}}' {url} 2>&1")

    python, github = "https://docs.python.org/3/", "https://github.com/"
    assert (look(alice, python), look(alice, github)) == ("200", "200")  # open, unless they say otherwise
    alice.http.put("/api/network", json={"mode": "list", "hosts": ["docs.python.org"]}).raise_for_status()
    alice.enter()
    assert look(alice, python) == "200" and "403" in look(alice, github) and look(bob, github) == "200"


def test_a_user_can_let_the_agent_work_without_questions(alice):
    session = alice.http.post("/v1/sessions", json={}).json()["id"]
    alice.http.post(f"/v1/sessions/{session}/messages", json={"text": "RUN echo done > auto.txt"}).raise_for_status()
    waiting = {"status": "pending"}
    deadline = time.monotonic() + 20
    while not alice.http.get(f"/v1/sessions/{session}/approvals", params=waiting).json()["approvals"]:
        assert time.monotonic() < deadline, "no question came"
        time.sleep(0.1)
    alice.http.patch(f"/v1/sessions/{session}", json={"permission_mode": "full_auto"}).raise_for_status()  # in the middle of it
    while alice.http.get(f"/v1/sessions/{session}").json()["state"] != "idle":
        assert time.monotonic() < deadline, "the run did not go on"
        time.sleep(0.1)
    assert alice.http.get("/v1/files/content", params={"path": "auto.txt"}).content == b"done\n"


def test_a_backup_brings_everything_back_even_to_an_empty_server(service, alice, bob, tmp_path):
    with service.env_file.open("a") as env:
        env.write(f"BACKUP_REPOSITORY={tmp_path / 'repository'}\nBACKUP_PASSWORD=e2e-backup\n")

    def backup(*args: str) -> str:
        done = subprocess.run([sys.executable, str(ROOT / "ops" / "backup.py"), *args], capture_output=True, text=True, timeout=300, env={
            **os.environ, "SEAWALL_ENV": str(service.env_file), "SEAWALL_STATE": str(tmp_path / "state"),
            "SEAWALL_COMPOSE": " ".join(service._compose[1:]),
        })
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    bob.http.put("/v1/files/content", params={"path": "kept.txt"}, content=b"bob's file").raise_for_status()
    talk = bob.http.post("/v1/sessions", json={"title": "bob's talk"}).json()["id"]
    bob.ask(talk, "RUN echo spoken")
    talks, said = alice.http.get("/v1/sessions").json()["sessions"], bob.http.get(f"/v1/sessions/{talk}/messages").json()
    docker("rm", "-f", *(f"{PREFIX}-{alice.id}-{part}" for part in ("seawall", "gate")))  # one room is open, the other is not
    first = json.loads(backup("run"))
    assert first["users"] == 2 and first["problems"] == []
    assert KEY not in subprocess.run(["grep", "-r", "bob's file", str(tmp_path / "repository")], capture_output=True, text=True).stdout
    assert json.loads(backup("run"))["added"] < first["added"] / 2  # only what is new
    assert backup("list").count(PREFIX) >= 2

    # everything Bob had is lost, and Alice did something since
    alice.http.get("/v1/sessions")  # finds her room gone; the next request opens it again
    alice.http.put("/v1/files/content", params={"path": "newer.txt"}, content=b"after the backup").raise_for_status()
    docker("rm", "-f", *(f"{PREFIX}-{bob.id}-{part}" for part in ("seawall", "gate")))
    docker("volume", "rm", *(f"{PREFIX}-{bob.id}-{part}" for part in ("files", "state")))
    service.sql("DELETE FROM users WHERE username = 'bob'")
    assert bob.http.get("/api/me").status_code == 401

    backup("restore", "--yes")
    assert bob.http.get("/api/me").json()["username"] == "bob"  # still logged in, and the key can still be opened:
    assert bob.http.get("/v1/files/content", params={"path": "kept.txt"}).content == b"bob's file"
    assert bob.http.get(f"/v1/sessions/{talk}/messages").json() == said
    if ON_SERVER == "1":  # the new volumes have the old names; see Backup.create
        assert "No space left" in bob.sh("head -c 400M /dev/zero 2>&1 > /home/agent/big; rm /home/agent/big")
    assert bob.ask(talk, "RUN cat ../kept.txt kept.txt 2>/dev/null").endswith("bob's file")
    assert alice.http.get("/v1/sessions").json()["sessions"] == talks
    assert alice.http.get("/v1/files/content", params={"path": "newer.txt"}).status_code == 404
    backup("fetch", str(tmp_path / "out"))
    assert (tmp_path / "out" / f"{PREFIX}-{bob.id}-files").is_dir() and (tmp_path / "out" / "service" / "gateway.sql").is_file()


def test_deleting_an_account_leaves_nothing_and_harms_nobody(service, alice, bob):
    bob.http.put("/v1/files/content", params={"path": "bobs.txt", "overwrite": "1"}, content=b"bob").raise_for_status()
    assert alice.http.request("DELETE", "/api/me", json={"password": PASSWORD}).status_code == 204
    left = "\n".join(docker(*listing, "--filter", f"label={PREFIX}.room={alice.id}") for listing in (
        ("ps", "-aq"), ("volume", "ls", "-q"), ("network", "ls", "-q")))
    assert left.strip() == ""
    assert service.sql("SELECT COUNT(*) FROM users WHERE username = 'alice'") == "0"
    assert alice.http.get("/api/me").status_code == 401
    assert bob.http.get("/v1/files/content", params={"path": "bobs.txt"}).content == b"bob"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v", "-s", "-p", "no:cacheprovider", *sys.argv[1:]]))
