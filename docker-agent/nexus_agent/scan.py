"""Ports réellement écoutés dans le réseau d'un conteneur, et réponse HTTP de chacun. Lancé par l'agent dans un outil sans droit, qui partage ce réseau."""
import json
import re
import ssl
import sys
import urllib.error
import urllib.request

LOCAL4, LOCAL6 = "0100007F", "00000000000000000000000001000000"
NOT_WEB = {22, 25, 53, 110, 143, 389, 465, 587, 636, 993, 995, 1433, 1883, 3306, 5432, 5672, 6379, 9092, 11211, 27017}


def sockets(text: str, udp: bool) -> list[tuple[int, bool]]:
    """(port, réservé au conteneur) pour chaque écoute. 127.0.0.11 est le DNS interne de Docker : ignoré."""
    out = []
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 4 or f[3] != ("07" if udp else "0A"):
            continue
        ip, _, port = f[1].partition(":")
        if ip == "0B00007F":
            continue
        out.append((int(port, 16), ip == LOCAL6 or (len(ip) == 8 and ip.endswith("7F")) or (len(ip) == 32 and ip.startswith("0000000000000000FFFF0000") and ip.endswith("7F"))))
    return out


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


def http(port: int) -> dict | None:
    op = urllib.request.build_opener(_Stay, urllib.request.HTTPSHandler(context=ssl._create_unverified_context()), urllib.request.ProxyHandler({}))
    for scheme in ("https", "http") if port in (443, 8443, 9443) else ("http", "https"):
        for host in ("127.0.0.1", "[::1]"):
            try:
                r = op.open(urllib.request.Request(f"{scheme}://{host}:{port}/", headers={"User-Agent": "NEXUS", "Accept": "text/html,*/*"}), timeout=4)
            except urllib.error.HTTPError as e:
                r = e
            except Exception:  # noqa: BLE001 - tout autre échec : ce n'est pas du HTTP à cette adresse
                continue
            try:
                body = r.read(60000).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            if scheme == "http" and r.status == 400 and re.search(r"https", body, re.I):
                continue  # serveur HTTPS interrogé en HTTP
            h = {k.lower(): v for k, v in r.headers.items()}
            t = re.search(r"<title[^>]*>([^<]{1,120})", body, re.I)
            loc = h.get("location", "")
            auth = "required" if r.status == 401 or "www-authenticate" in h else "login" if re.search(r"type=[\"']?password", body, re.I) or re.search(r"log-?in|sign-?in|auth|connexion", loc, re.I) else "unknown"
            return {"scheme": scheme, "status": r.status, "title": (t[1].strip() if t else ""), "type": h.get("content-type", "").split(";")[0][:60], "server": h.get("server", "")[:60], "location": loc[:200], "auth": auth}
    return None


def main() -> dict:
    found: dict[tuple[str, int], bool] = {}
    for name in ("tcp", "tcp6", "udp", "udp6"):
        try:
            with open(f"/proc/net/{name}", encoding="ascii") as f:
                text = f.read()
        except OSError:
            continue
        for port, local in sockets(text, name.startswith("udp")):
            k = (name[:3], port)
            found[k] = found.get(k, True) and local
    out, tests = [], 0
    for (proto, port), local in sorted(found.items()):
        x = {"protocol": proto, "port": port, "local": local, "http": None}
        if proto == "tcp" and port not in NOT_WEB and tests < 12:
            tests += 1
            x["http"] = http(port)
        out.append(x)
    return {"ports": out[:80]}


if __name__ == "__main__":
    sys.stdout.write("NEXUS-SCAN " + json.dumps(main()) + "\n")
