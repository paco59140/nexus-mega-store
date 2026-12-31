"""Lecture seule de l'état du serveur : ports, interfaces, routes, ressources."""
import ipaddress
import os
import re
import shutil
import time
from pathlib import Path


def _addr(hexaddr: str) -> str:
    raw = bytes.fromhex(hexaddr)
    if len(raw) == 4:
        return str(ipaddress.IPv4Address(raw[::-1]))
    return str(ipaddress.IPv6Address(b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4))))


def parse_sockets(text: str, protocol: str) -> list[dict]:
    out = []
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 4 or (protocol == "tcp" and f[3] != "0A") or (protocol == "udp" and f[3] != "07"):
            continue
        ip, port = f[1].split(":")
        out.append({"protocol": protocol, "ip": _addr(ip), "port": int(port, 16)})
    return out


def listening(net_dir: str) -> dict:
    ports, available = [], False
    for name in ("tcp", "tcp6", "udp", "udp6"):
        p = Path(net_dir) / name
        try:
            text = p.read_text()
        except OSError:
            continue
        available = True
        ports += parse_sockets(text, name[:3])
    uniq = {(x["protocol"], x["ip"], x["port"]): x for x in ports}
    return {"available": available, "ports": sorted(uniq.values(), key=lambda x: (x["port"], x["protocol"], x["ip"]))}


def interfaces(net_dir: str) -> list[dict]:
    try:
        lines = (Path(net_dir) / "dev").read_text().splitlines()[2:]
    except OSError:
        return []
    out = []
    for line in lines:
        name, _, rest = line.partition(":")
        f = rest.split()
        name = name.strip()
        if len(f) < 16:
            continue
        kind = ("loopback" if name == "lo" else "bridge Docker" if name.startswith(("docker", "br-")) else
                "interface de conteneur" if name.startswith("veth") else "VPN" if name.startswith(("tailscale", "tun", "wg")) else "physique ou virtuelle")
        out.append({"name": name, "kind": kind, "rx_bytes": int(f[0]), "tx_bytes": int(f[8])})
    return out


def addresses(net_dir: str) -> list[str]:
    """Adresses IPv4 du serveur lui-même : une application ne peut écouter que sur l'une d'elles."""
    try:
        lines = (Path(net_dir) / "fib_trie").read_text().splitlines()
    except OSError:
        return []
    return sorted({a.split()[-1] for a, b in zip(lines, lines[1:], strict=False) if "/32 host LOCAL" in b and "|--" in a})


def routes(net_dir: str) -> list[dict]:
    try:
        lines = (Path(net_dir) / "route").read_text().splitlines()[1:]
    except OSError:
        return []
    out = []
    for line in lines:
        f = line.split()
        if len(f) < 8:
            continue
        dest, mask = _addr(f[1]), _addr(f[7])
        out.append({"interface": f[0], "network": str(ipaddress.ip_network(f"{dest}/{mask}", strict=False)), "gateway": _addr(f[2])})
    return out


def local_ip(net_dir: str) -> str:
    """Adresse IPv4 du serveur sur l'interface de sa route par défaut. Vide si le noyau ne la donne pas."""
    rs = routes(net_dir)
    main = next((r["interface"] for r in rs if r["network"] == "0.0.0.0/0"), "")
    nets = [ipaddress.ip_network(r["network"]) for r in rs if r["interface"] == main and r["gateway"] == "0.0.0.0" and r["network"] != "0.0.0.0/0"]
    try:
        text = (Path(net_dir) / "fib_trie").read_text()
    except OSError:
        return ""
    ips = re.findall(r"\|-- (\d+\.\d+\.\d+\.\d+)\n\s+/32 host LOCAL", text)
    return next((ip for ip in ips if any(ipaddress.ip_address(ip) in n for n in nets)), "")


def _cpu_times() -> tuple[int, int] | None:
    try:
        f = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
    except (OSError, ValueError):
        return None
    return sum(f[:8]), f[3] + f[4]


def resources(apps_root: str) -> dict:
    res: dict = {"cpu_count": os.cpu_count(), "cpu_percent": None, "memory_total": None, "memory_used": None, "disk_total": None, "disk_free": None}
    a = _cpu_times()
    if a:
        time.sleep(0.2)
        b = _cpu_times()
        if b and b[0] > a[0]:
            res["cpu_percent"] = round(100 * (1 - (b[1] - a[1]) / (b[0] - a[0])), 1)
    try:
        mem = {m[1]: int(m[2]) * 1024 for m in re.finditer(r"^(\w+):\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M)}
        res["memory_total"], res["memory_used"] = mem["MemTotal"], mem["MemTotal"] - mem["MemAvailable"]
    except (OSError, KeyError):
        pass
    try:
        d = shutil.disk_usage(apps_root)
        res["disk_total"], res["disk_free"] = d.total, d.free
    except OSError:
        pass
    return res


def temperatures(root: str = "/sys/class") -> list[dict]:
    """Sondes que le noyau publie sans privilège. Liste vide si le serveur n'en montre aucune."""
    out = []
    for f in sorted(Path(root).glob("hwmon/hwmon*/temp*_input")):
        try:
            v = int(f.read_text()) / 1000
            name = (f.parent / "name").read_text().strip()
        except (OSError, ValueError):
            continue
        try:
            label = f.with_name(f.name.replace("_input", "_label")).read_text().strip()
        except OSError:
            label = ""
        if 0 < v < 130:
            out.append({"sensor": name[:40], "label": label[:40], "celsius": round(v, 1)})
    return out[:24]


def vitals(net_dir: str) -> dict:
    """Durée de fonctionnement, températures et octets échangés par les cartes réseau du serveur."""
    try:
        up = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        up = None
    ifs = [i for i in interfaces(net_dir) if i["kind"] == "physique ou virtuelle"]
    # Une seule carte est comptée quand elles sont agrégées : la route par défaut dit laquelle porte le trafic.
    main = next((r["interface"] for r in routes(net_dir) if r["network"] == "0.0.0.0/0"), "")
    one = next((i for i in ifs if i["name"] == main), None)
    return {"uptime": up, "temperatures": temperatures(), "net_interface": main if one else "", "net_rx": one["rx_bytes"] if one else None, "net_tx": one["tx_bytes"] if one else None}
