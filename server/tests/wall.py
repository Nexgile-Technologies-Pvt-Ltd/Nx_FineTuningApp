"""Stands at the end of the only way out of a closed network, and writes down who knocks. Nothing gets an answer.

One line of JSON for each packet: when, to which address, and the name when somebody asked for one. It runs in a
container, see `closed_network.py`.
"""

from __future__ import annotations

import datetime
import json
import socket
import struct
import sys

ALL = 0x0003
IPV4, IPV6, ARP = 0x0800, 0x86DD, 0x0806
NS, HINFO = 2, 13
COREDNS = "CoreDNS"
"""The name server of Kubernetes tries out the name server of the company. These two questions name nothing:

- https://coredns.io/plugins/forward/ asks for the name servers of "." to see whether anybody answers.
- https://coredns.io/plugins/loop/ asks for HINFO of a random number, to see whether its question comes back.
"""
OPTIONS, ICMPV6, SAME_NETWORK = 0, 58, bytes.fromhex("ff02")
"""With ICMPv6 the system itself looks for neighbours and routers as soon as a network card has IPv6, sometimes with
options in front (https://www.rfc-editor.org/rfc/rfc3810#section-5). No router passes on what goes to ff02::/16
(https://www.rfc-editor.org/rfc/rfc4291#section-2.7)."""
PROTOCOLS = {1: "ICMP", 2: "IGMP", 6: "TCP", 17: "UDP"}


def read(frame: bytes) -> dict[str, object] | None:
    """What one packet wanted. None: it only looked for a neighbour in the same network."""
    kind = struct.unpack_from("!H", frame, 12)[0]
    if kind == ARP:
        return None
    if kind == IPV6:
        after = frame[54] if frame[20] == OPTIONS else frame[20]
        if after == ICMPV6 and frame[38:40] == SAME_NETWORK:
            return None
        return {"to": socket.inet_ntop(socket.AF_INET6, frame[38:54]), "protocol": "IPv6"}
    if kind != IPV4:
        return {"to": frame[:6].hex(":"), "protocol": hex(kind)}
    packet = frame[14:]
    protocol = PROTOCOLS.get(packet[9], str(packet[9]))
    said: dict[str, object] = {"to": socket.inet_ntoa(packet[16:20]), "protocol": protocol}
    inner = packet[(packet[0] & 15) * 4 :]
    if protocol in ("TCP", "UDP"):
        said["port"] = struct.unpack_from("!H", inner, 2)[0]
        if said["port"] == 53 and protocol == "UDP":
            name, kind_of_answer = asked(inner[8:])
            said["asked_for"] = name
            if (name, kind_of_answer) == ("", NS) or kind_of_answer == HINFO:
                said["by"] = COREDNS
    return said


def asked(question: bytes) -> tuple[str, int]:
    """The name that somebody wanted to look up, and what they wanted to know about it."""
    parts, at = [], 12
    while at < len(question) and question[at]:
        parts.append(question[at + 1 : at + 1 + question[at]].decode("latin-1"))
        at += question[at] + 1
    return ".".join(parts), int.from_bytes(question[at + 1 : at + 3], "big")


def main() -> None:
    """Listen until the container ends."""
    if sys.platform != "linux":
        raise SystemExit("This reads the network of a Linux container.")
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ALL)) as wire:
        wire.bind(("wall", 0))
        while True:
            frame, about = wire.recvfrom(65535)
            if about[2] == socket.PACKET_OUTGOING:
                continue
            if said := read(frame):
                now = datetime.datetime.now(datetime.UTC).isoformat(timespec="milliseconds")
                print(json.dumps({"at": now, **said}), flush=True)


if __name__ == "__main__":
    main()
