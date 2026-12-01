"""LAN device discovery: who is on the network (IP, MAC, hostname, vendor).

No root needed: a UDP "ping" to every address on the local subnets makes the kernel resolve MAC
addresses via ARP, then the neighbour table (``ip -j neigh``) is read and names are looked up via
reverse DNS (most home routers register DHCP client names).
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

MAX_HOSTS_PER_NET = 1024
SKIP_IFACES = re.compile(r"^(lo|docker\d*|br-|veth|virbr|vmnet|tun|tap|wg|zt|tailscale|cni|flannel|kube)")

OUI_SOURCES = [
    Path("/usr/share/ieee-data/oui.csv"),  # Debian / Raspberry Pi OS: package ieee-data
    Path("/usr/share/hwdata/oui.txt"),  # Arch / Fedora: package hwdata
    Path("/usr/share/nmap/nmap-mac-prefixes"),  # nmap
]


@dataclass
class Device:
    ip: str
    mac: str
    hostname: str = ""
    vendor: str = ""
    iface: str = ""
    self: bool = False  # this machine
    random_mac: bool = False  # locally administered (randomised / private Wi-Fi address)

    def to_dict(self) -> dict:
        return asdict(self)


def _ip_json(*args: str) -> list[dict]:
    out = subprocess.run(["ip", "-j", *args], capture_output=True, text=True, timeout=5, check=True).stdout
    return json.loads(out or "[]")


def local_interfaces() -> list[dict]:
    """[{iface, ip, prefix, mac}] for up, non-virtual IPv4 interfaces."""
    result = []
    for link in _ip_json("addr", "show", "up"):
        name = link.get("ifname", "")
        if SKIP_IFACES.match(name) or link.get("link_type") != "ether":
            continue
        for a in link.get("addr_info", []):
            if a.get("family") == "inet" and a.get("scope") == "global":
                result.append({"iface": name, "ip": a["local"], "prefix": a["prefixlen"], "mac": link.get("address", "")})
    return result


def _hosts(ip: str, prefix: int) -> list[str]:
    net = ipaddress.ip_network(f"{ip}/{max(prefix, 32 - 10)}", strict=False)  # cap at /22 (1022 hosts)
    return [str(h) for h in list(net.hosts())[:MAX_HOSTS_PER_NET]]


def sweep(interfaces: list[dict], rounds: int = 2, interval: float = 1.0, wait_s: float = 1.5) -> None:
    """Trigger ARP resolution for every address on the local subnets.

    Two rounds: Wi-Fi devices in power-save mode often miss the first ARP request.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        for r in range(rounds):
            if r:
                time.sleep(interval)
            for itf in interfaces:
                for host in _hosts(itf["ip"], itf["prefix"]):
                    if host == itf["ip"]:
                        continue
                    try:
                        sock.sendto(b"", (host, 9))  # discard port; we only want the ARP lookup
                    except OSError:
                        pass
    finally:
        sock.close()
    time.sleep(wait_s)


def neighbours(ifaces: set[str]) -> list[tuple[str, str, str]]:
    """[(ip, mac, iface)] from the kernel neighbour table, valid entries only."""
    out = []
    for n in _ip_json("-4", "neigh", "show"):
        mac = n.get("lladdr")
        state = set(n.get("state", []))
        if not mac or state & {"FAILED", "INCOMPLETE"} or n.get("dev") not in ifaces:
            continue
        out.append((n["dst"], mac, n["dev"]))
    return out


def reverse_dns(ips: list[str], timeout: float = 3.0) -> dict[str, str]:
    names: dict[str, str] = {}

    def lookup(ip: str) -> None:
        try:
            name = socket.gethostbyaddr(ip)[0]
        except (OSError, UnicodeError):
            return
        names[ip] = name

    pool = ThreadPoolExecutor(max_workers=32)
    futures = [pool.submit(lookup, ip) for ip in ips]
    wait(futures, timeout=timeout)
    pool.shutdown(wait=False, cancel_futures=True)
    return names


# -- minimal DNS PTR client (router DNS + multicast DNS) --------------------------------
def _ptr_name(ip: str) -> str:
    return ".".join(reversed(ip.split("."))) + ".in-addr.arpa"


def _dns_query(qid: int, name: str, unicast_response: bool = False) -> bytes:
    header = qid.to_bytes(2, "big") + (b"\x00\x00" if unicast_response else b"\x01\x00") + b"\x00\x01\x00\x00\x00\x00\x00\x00"
    qname = b"".join(len(p).to_bytes(1, "big") + p.encode() for p in name.split(".")) + b"\x00"
    qclass = 0x8001 if unicast_response else 0x0001  # mDNS "QU" bit asks for a unicast reply
    return header + qname + (12).to_bytes(2, "big") + qclass.to_bytes(2, "big")


def _read_name(msg: bytes, pos: int, depth: int = 0) -> tuple[str, int]:
    labels = []
    while True:
        if pos >= len(msg) or depth > 10:
            raise ValueError("bad name")
        length = msg[pos]
        if length == 0:
            return ".".join(labels), pos + 1
        if length & 0xC0 == 0xC0:  # compression pointer
            ptr = ((length & 0x3F) << 8) | msg[pos + 1]
            name, _ = _read_name(msg, ptr, depth + 1)
            labels.append(name)
            return ".".join(x for x in labels if x), pos + 2
        labels.append(msg[pos + 1 : pos + 1 + length].decode("utf-8", "replace"))
        pos += 1 + length


def _parse_ptr_answers(msg: bytes) -> dict[str, str]:
    """{'13.1.168.192.in-addr.arpa': 'esp-kitchen.local'} from a DNS/mDNS response."""
    out: dict[str, str] = {}
    try:
        qd, an = int.from_bytes(msg[4:6], "big"), int.from_bytes(msg[6:8], "big")
        pos = 12
        for _ in range(qd):
            _, pos = _read_name(msg, pos)
            pos += 4
        for _ in range(an):
            owner, pos = _read_name(msg, pos)
            rtype = int.from_bytes(msg[pos : pos + 2], "big")
            rdlen = int.from_bytes(msg[pos + 8 : pos + 10], "big")
            pos += 10
            if rtype == 12:
                out[owner.lower()], _ = _read_name(msg, pos)
            pos += rdlen
    except (ValueError, IndexError):
        pass
    return out


def ptr_lookup(ips: list[str], servers: list[str], mdns: bool = True, timeout: float = 1.5) -> dict[str, str]:
    """Reverse names for ``ips`` from unicast DNS ``servers`` (e.g. the router) and mDNS."""
    wanted = {_ptr_name(ip): ip for ip in ips}
    names: dict[str, str] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        for i, (qname, ip) in enumerate(wanted.items()):
            for server in servers:
                try:
                    sock.sendto(_dns_query(i, qname), (server, 53))
                except OSError:
                    pass
            if mdns:
                try:
                    sock.sendto(_dns_query(0, qname, unicast_response=True), ("224.0.0.251", 5353))
                except OSError:
                    pass
        end = time.time() + timeout
        import select

        while time.time() < end and len(names) < len(wanted):
            ready, _, _ = select.select([sock], [], [], max(0.0, end - time.time()))
            if not ready:
                break
            try:
                msg, _ = sock.recvfrom(4096)
            except OSError:
                continue
            for owner, target in _parse_ptr_answers(msg).items():
                ip = wanted.get(owner)
                if ip and target and not target.startswith("_"):
                    # prefer names from the router (DHCP) over mDNS ones; keep the first seen
                    names.setdefault(ip, target)
    finally:
        sock.close()
    return names


def dns_servers() -> list[str]:
    """Default gateway(s) plus non-loopback resolvers from /etc/resolv.conf."""
    servers: list[str] = []
    try:
        for r in _ip_json("-4", "route", "show", "default"):
            if r.get("gateway"):
                servers.append(r["gateway"])
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    try:
        for line in Path("/etc/resolv.conf").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "nameserver" and not parts[1].startswith("127.") and ":" not in parts[1]:
                servers.append(parts[1])
    except OSError:
        pass
    return list(dict.fromkeys(servers))


def short_hostname(name: str) -> str:
    """'nas-01.fritz.box' -> 'nas-01'; leaves IP-like or empty values alone."""
    if not name or re.fullmatch(r"[\d.]+", name):
        return name
    return name.split(".")[0]


# -- MAC vendors ------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _oui_table() -> dict[str, str]:
    for path in OUI_SOURCES:
        if path.is_file():
            try:
                return _parse_oui(path)
            except OSError:
                continue
    return {}


def _parse_oui(path: Path) -> dict[str, str]:
    table: dict[str, str] = {}
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".csv":  # Registry,Assignment,Organization Name,Organization Address
        import csv

        for row in csv.reader(text.splitlines()[1:]):
            if len(row) >= 3 and len(row[1]) == 6:
                table[row[1].upper()] = row[2].strip()
    elif path.name == "oui.txt":  # "AC-1F-6B   (hex)\t\tSuper Micro Computer, Inc."
        for m in re.finditer(r"^([0-9A-F]{2})-([0-9A-F]{2})-([0-9A-F]{2})\s+\(hex\)\s+(.+)$", text, re.M):
            table[m[1] + m[2] + m[3]] = m[4].strip()
    else:  # nmap: "ACF16B Vendor"
        for line in text.splitlines():
            if len(line) > 7 and not line.startswith("#") and line[6] == " ":
                table[line[:6].upper()] = line[7:].strip()
    return table


def mac_vendor(mac: str) -> str:
    digits = re.sub(r"[^0-9A-Fa-f]", "", mac).upper()
    if len(digits) < 6:
        return ""
    return _oui_table().get(digits[:6], "")


def is_random_mac(mac: str) -> bool:
    digits = re.sub(r"[^0-9A-Fa-f]", "", mac)
    return len(digits) >= 2 and bool(int(digits[:2], 16) & 0x02)


# -- scanning ---------------------------------------------------------------------------
class NetworkScanner:
    """Caches the last scan; one scan at a time."""

    def __init__(self, max_age: float = 60.0):
        self.max_age = max_age
        self._lock = threading.Lock()
        self._result: list[Device] = []
        self._scanned_at = 0.0

    @property
    def scanned_at(self) -> float:
        return self._scanned_at

    def devices(self, refresh: bool = False) -> list[Device]:
        with self._lock:
            if refresh or not self._scanned_at or time.time() - self._scanned_at > self.max_age:
                self._result = self._scan()
                self._scanned_at = time.time()
            return list(self._result)

    def _scan(self) -> list[Device]:
        interfaces = local_interfaces()
        sweep(interfaces)
        found: dict[str, Device] = {}
        for itf in interfaces:
            found[itf["ip"]] = Device(itf["ip"], itf["mac"].upper(), iface=itf["iface"], self=True)
        for ip, mac, dev in neighbours({i["iface"] for i in interfaces}):
            found.setdefault(ip, Device(ip, mac.upper(), iface=dev))
        ips = list(found)
        names = ptr_lookup(ips, dns_servers())
        missing = [ip for ip in ips if ip not in names]
        if missing:  # fall back to the system resolver (/etc/hosts, local DNS)
            names.update({ip: n for ip, n in reverse_dns(missing).items() if not n.startswith("_")})
        own_name = socket.gethostname()
        for d in found.values():
            d.hostname = short_hostname(names.get(d.ip, "")) or (own_name if d.self else "")
            d.vendor = mac_vendor(d.mac)
            d.random_mac = is_random_mac(d.mac)
        return sorted(found.values(), key=lambda d: ipaddress.ip_address(d.ip))
