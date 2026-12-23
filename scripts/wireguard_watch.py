"""Runs wireproxy, and ends it when only a new start can bring the tunnel back. launchd then starts the job again.

    wireguard_watch.py <configuration>    from scripts/wireguard.sh, with the private key in the environment

wireproxy tries again by itself for as long as it runs, so a lost network or a peer that was away needs nothing. What
it does not do is look up the host name of an `Endpoint` a second time: a peer that moved to another address stays
lost. A start is also the cure for whatever else may stop it. But it takes the tunnels of all peers down for a moment,
and with them the calls that are under way, so one silent peer alone is no reason.
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import NamedTuple

EVERY = 60  # seconds between two looks
# With PersistentKeepalive the two ends agree on new keys about every 2 minutes, and keys older than 3 are refused:
# after 5 minutes without a handshake nothing gets through.
SILENT = 300

Address = tuple[str, int]


class Peer(NamedTuple):
    address: Address | None  # the one in use, which follows the peer when that sends from another
    handshake: int  # seconds since 1970; 0 before the first one


def address(host: str, port: str | int) -> Address:
    """One spelling for each address, so that two can be compared."""
    ip = ipaddress.ip_address(host.strip("[]").partition("%")[0])
    return str(getattr(ip, "ipv4_mapped", None) or ip), int(port)


def read(metrics: str) -> list[Peer]:
    """The peers in the answer of wireproxy, which is that of WireGuard's own configuration protocol."""
    peers: list[Peer] = []
    for line in metrics.splitlines():
        name, _, value = line.partition("=")
        if name == "public_key":
            peers.append(Peer(None, 0))
        elif name == "endpoint":
            host, _, port = value.rpartition(":")
            peers[-1] = peers[-1]._replace(address=address(host, port))
        elif name == "last_handshake_time_sec":
            peers[-1] = peers[-1]._replace(handshake=int(value))
    return peers


def ask(port: int) -> list[Peer] | None:
    """None: no answer."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", "/metrics")
        return read(connection.getresponse().read().decode())
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def addresses(configuration: str) -> set[Address] | None:
    """Where the peers are now, by the names in the configuration. None: not every name could be looked up."""
    found: set[Address] = set()
    try:
        with open(configuration, encoding="utf-8", errors="replace") as file:
            text = file.read()
        for host, port in re.findall(r"^\s*Endpoint\s*=\s*([^\s#;]+):(\d+)", text, re.IGNORECASE | re.MULTILINE):
            answers = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_DGRAM)
            found.update(address(str(answer[4][0]), port) for answer in answers)
    except OSError:
        return None
    return found


def why_restart(peers: list[Peer], since: float, now: float, configuration: str) -> str | None:
    """`since` is when wireproxy started. None: leave it running."""
    if now - since <= SILENT:
        return None
    silent = [peer for peer in peers if now - peer.handshake > SILENT]
    if len(silent) == len(peers):
        return f"no peer has answered for {SILENT} seconds"
    if silent and (now_at := addresses(configuration)) is not None:
        if any(peer.address and peer.address not in now_at for peer in silent):
            return "a peer that no longer answers has moved to another address"
    return None


def can_start(configuration: str) -> bool:
    """wireproxy does not start with a name it cannot look up, or with a mistake in the file. The tunnels that work, or
    that come back by themselves when the network does, would then be lost too."""
    return subprocess.run(["wireproxy", "-n", "-c", configuration], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def run(configuration: str) -> int:
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    child = subprocess.Popen(["wireproxy", "-i", f"127.0.0.1:{port}", "-c", configuration])
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: child.terminate())
    since = time.time()
    ended = threading.Thread(target=child.wait, daemon=True)
    ended.start()
    peers: list[Peer] = []
    while True:
        ended.join(EVERY)
        if not ended.is_alive():
            return child.returncode if child.returncode >= 0 else 128 - child.returncode
        peers = ask(port) or peers  # without an answer the last one counts, and gets older
        reason = why_restart(peers, since, time.time(), configuration)
        if reason and can_start(configuration):
            print(f"{time.strftime('%Y/%m/%d %H:%M:%S')} {reason}; starting again", file=sys.stderr, flush=True)
            child.terminate()
            ended.join(10)
            child.kill()
            return 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
