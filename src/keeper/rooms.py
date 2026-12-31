"""Makes and removes the containers of a room.

A room is two containers, a network and two volumes, all named after the user's number:

    doors ── gate ── (network of its own, leading nowhere) ── seawall ── volumes: files, state

``gate`` and ``seawall`` are the images from Seawall's ``deploy/`` directory, started with the limits
its ``compose.yaml`` has. Closing removes the containers and the network; the volumes stay until the
room is deleted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import defaultdict
from dataclasses import asdict, dataclass
from ipaddress import IPv4Address, IPv4Network
from typing import Any

import docker
from docker.errors import ImageNotFound, NotFound
from docker.models.containers import Container
from docker.types import IPAMConfig, IPAMPool, Ulimit
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

OPEN_TIMEOUT = 60.0
MEGABYTE = 1024 * 1024


class RoomLimits(BaseModel):
    """What the operator decides for all rooms (environment variables, prefix ``KEEPER_``)."""

    # Two services on one machine need different names and different networks.
    prefix: str = Field("seawall", pattern=r"^[a-z][a-z0-9-]{0,30}$")
    networks: IPv4Network = IPv4Network("10.224.0.0/12")  # split into one of 16 addresses for every user
    seawall_image: str = "seawall:local"
    gate_image: str = "seawall-gate:local"
    doors_network: str = "seawall-doors"
    cpus: float = 1.0
    memory_mb: int = 1024
    # Only on a server that is ready for them (Seawall's docs/container.md, "On a Linux server").
    runtime: str = ""  # "runsc" for gVisor
    files_size: str = ""  # such as "5g"; needs XFS with pquota
    state_size: str = ""


@dataclass(frozen=True)
class RoomSpec:
    """What the gateway says about one room."""

    server_token: str
    model_api: str  # the name of Seawall's profile for the interface that the provider speaks
    model_base_url: str
    model_name: str
    model_api_key: str  # goes to the gate, never into the container where the agent works
    network: str  # "open" or "list"
    sites: list[str]  # allowed besides the usual ones when the network is a list


class RoomKeeper:
    def __init__(self, limits: RoomLimits, client: docker.DockerClient | None = None) -> None:
        self.limits = limits
        self.docker = client or docker.from_env(timeout=90)
        self._locks: defaultdict[int, threading.Lock] = defaultdict(threading.Lock)
        self.last_user = 2 ** (28 - limits.networks.prefixlen) - 1
        self._label, self._spec_label = f"{limits.prefix}.room", f"{limits.prefix}.spec"

    # --- names ----------------------------------------------------------------------------------

    def _names(self, user_id: int) -> dict[str, str]:
        return {part: f"{self.limits.prefix}-{user_id}-{part}" for part in ("seawall", "gate", "network", "files", "state")}

    def _addresses(self, user_id: int) -> tuple[str, str, str]:
        """The user's network, and in it the addresses of the gate and of Seawall."""
        if not 1 <= user_id <= self.last_user:
            raise ValueError(f"there is no network for user {user_id}")
        start = self.limits.networks.network_address + user_id * 16
        return f"{start}/28", str(start + 2), str(start + 3)

    def _address(self, user_id: int) -> str:
        return f"http://{self._names(user_id)['gate']}:8765"

    # --- what the gateway can ask for -----------------------------------------------------------

    def list(self) -> dict[int, str]:
        """The rooms whose two containers run."""
        running: defaultdict[int, int] = defaultdict(int)
        for container in self.docker.containers.list(filters={"label": self._label}):
            running[int(container.labels[self._label])] += 1
        return {user_id: self._address(user_id) for user_id, count in running.items() if count == 2}

    def open(self, user_id: int, spec: RoomSpec) -> str:
        """Start the room, or leave it as it is if it already runs with this very specification."""
        with self._locks[user_id]:
            wanted = self._digest(spec)
            if not self._runs(user_id, wanted):
                self._remove_containers(user_id)
                try:
                    self._start(user_id, spec, wanted)
                except BaseException:
                    self._remove_containers(user_id)
                    raise
            return self._address(user_id)

    def close(self, user_id: int) -> None:
        with self._locks[user_id]:
            self._remove_containers(user_id)

    def delete(self, user_id: int) -> None:
        """Close the room and delete the user's files and conversations."""
        with self._locks[user_id]:
            self._remove_containers(user_id)
            names = self._names(user_id)
            for part in ("files", "state"):
                try:
                    self.docker.volumes.get(names[part]).remove()
                except NotFound:
                    pass

    # --- how it is done -------------------------------------------------------------------------

    def _digest(self, spec: RoomSpec) -> str:
        """Changes with everything a room is made from, the images included."""
        images = [self.docker.images.get(name).id for name in (self.limits.seawall_image, self.limits.gate_image)]
        made_from = json.dumps([asdict(spec), self.limits.model_dump(mode="json", include=set(RoomLimits.model_fields)), images])
        return hashlib.sha256(made_from.encode()).hexdigest()

    def _containers(self, user_id: int) -> list[Container]:
        return self.docker.containers.list(all=True, filters={"label": f"{self._label}={user_id}"})

    def _runs(self, user_id: int, wanted: str) -> bool:
        found = self._containers(user_id)
        return len(found) == 2 and all(
            c.status == "running" and c.labels.get(self._spec_label) == wanted and c.health == "healthy" for c in found
        )

    def _remove_containers(self, user_id: int) -> None:
        # Seawall first and gently: it saves an interrupted task. The gate has nothing to save.
        for container in sorted(self._containers(user_id), key=lambda c: c.name.endswith("gate")):
            try:
                container.stop(timeout=1 if container.name.endswith("gate") else 40)
                container.remove(force=True)
            except NotFound:
                pass
        try:
            self.docker.networks.get(self._names(user_id)["network"]).remove()
        except NotFound:
            pass

    def _start(self, user_id: int, spec: RoomSpec, digest: str) -> None:
        names, limits = self._names(user_id), self.limits
        subnet, gate_ip, seawall_ip = self._addresses(user_id)
        labels = {self._label: str(user_id), self._spec_label: digest}

        network = self.docker.networks.create(
            names["network"], internal=True, labels={self._label: str(user_id)},
            options={"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
            ipam=IPAMConfig(pool_configs=[IPAMPool(subnet=subnet)]),
        )
        for part, size in (("files", limits.files_size), ("state", limits.state_size)):
            try:
                self.docker.volumes.get(names[part])
            except NotFound:
                self.docker.volumes.create(names[part], driver_opts={"size": size} if size else {}, labels={self._label: str(user_id)})

        gate = self.docker.containers.create(
            limits.gate_image, name=names["gate"], labels=labels, **self._closed_in(cpus=0.5, memory_mb=128, processes=64, tmp_mb=16),
            network=limits.doors_network,
            environment={
                "GATE_SEAWALL": f"{seawall_ip}:8765",
                "GATE_MODEL_API": spec.model_api,
                "GATE_MODEL_URL": spec.model_base_url,
                "GATE_MODEL_KEY": spec.model_api_key,
                "GATE_NETWORK": spec.network,
                "GATE_EXTRA_HOSTS": ",".join(spec.sites),
            },
        )
        # With an address of the network card too: gVisor remembers it, and would look for a gate that was
        # started again at the old one for most of a minute.
        network.connect(gate, ipv4_address=gate_ip, mac_address="02:42:" + IPv4Address(gate_ip).packed.hex(":"))
        gate.start()

        proxy = f"http://{gate_ip}:3128"
        seawall = self.docker.containers.create(
            limits.seawall_image, name=names["seawall"], labels=labels,
            # gVisor keeps about two processes of its own for each one inside, and ends altogether when it cannot
            # have another. So its limit is higher; the memory limit stops a fork bomb as well.
            **self._closed_in(
                cpus=limits.cpus, memory_mb=limits.memory_mb, processes=2048 if limits.runtime == "runsc" else 256, tmp_mb=256),
            network=names["network"],
            networking_config={names["network"]: self.docker.api.create_endpoint_config(ipv4_address=seawall_ip)},
            volumes={names["files"]: {"bind": "/home/agent"}, names["state"]: {"bind": "/state"}},
            ulimits=[Ulimit(name="core", soft=0, hard=0), Ulimit(name="nofile", soft=4096, hard=4096)],
            environment={
                "SEAWALL_SERVER_TOKEN": spec.server_token,
                "SEAWALL_PROFILE": spec.model_api,
                "SEAWALL_BASE_URL": f"http://{gate_ip}:8766/v1",  # the gate adds the key
                "SEAWALL_MODEL": spec.model_name,
                "SEAWALL_OPENAI_API_KEY": "kept-by-the-gate",
                "SEAWALL_ANTHROPIC_API_KEY": "kept-by-the-gate",
                # Claude and OpenAI count their thinking towards the length of an answer, and take this much.
                **({"SEAWALL_MAX_TOKENS": "32000"} if spec.model_api != "openai-compatible" else {}),
                "SEAWALL_WEB_PROXY": proxy,
                **{name: proxy for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")},
                **{name: f"localhost,127.0.0.1,{gate_ip}" for name in ("NO_PROXY", "no_proxy")},
            },
            **({"runtime": limits.runtime} if limits.runtime else {}),
        )
        seawall.start()
        self._wait_until_healthy([gate, seawall])
        log.info("opened room %d", user_id)

    @staticmethod
    def _closed_in(*, cpus: float, memory_mb: int, processes: int, tmp_mb: int) -> dict[str, Any]:
        """No privileges, a read-only file system, and limits on everything that can be used up."""
        return {
            "init": True,
            "read_only": True,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "nano_cpus": int(cpus * 1_000_000_000),
            "mem_limit": memory_mb * MEGABYTE,
            "memswap_limit": memory_mb * MEGABYTE,  # the same: no swap
            "pids_limit": processes,
            "tmpfs": {"/tmp": f"size={tmp_mb}m,mode=1777,nosuid,nodev"},
            "restart_policy": {"Name": "on-failure", "MaximumRetryCount": 5},
            "log_config": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}},
        }

    @staticmethod
    def _wait_until_healthy(containers: list[Container]) -> None:
        deadline = time.monotonic() + OPEN_TIMEOUT
        for container in containers:
            while True:
                container.reload()
                if container.health == "healthy":
                    break
                if container.status in ("exited", "dead") or time.monotonic() > deadline:
                    log.error("%s did not start; its last words:\n%s", container.name, container.logs(tail=20).decode(errors="replace"))
                    raise RuntimeError(f"{container.name} did not start ({container.status}, {container.health})")
                time.sleep(0.1)


def check_images(keeper: RoomKeeper) -> None:
    """Fail at the start, not at the first user, when an image is missing."""
    for name in (keeper.limits.seawall_image, keeper.limits.gate_image):
        try:
            keeper.docker.images.get(name)
        except ImageNotFound as exc:
            raise SystemExit(f"the image {name} is missing; build it first (see README.md)") from exc
