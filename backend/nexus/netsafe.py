"""Accès sortants sûrs : pas d'adresse interne, redirections revérifiées, taille bornée."""
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

UA = {"User-Agent": "nexus-mega-store/1.0"}


class UnsafeURL(ValueError):
    pass


class FetchError(RuntimeError):
    pass


def public_ips(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise FetchError(f"nom introuvable : {host}") from e
    ips = list(dict.fromkeys(i[4][0].split("%")[0] for i in infos))
    for ip in ips:
        a = ipaddress.ip_address(ip)
        a = getattr(a, "ipv4_mapped", None) or a
        if not a.is_global or a.is_multicast:
            raise UnsafeURL(f"adresse interne refusée : {host}")
    return ips


def check_url(url: str) -> tuple[str, str, int, list[str]]:
    u = urlsplit(url)
    if u.scheme != "https":
        raise UnsafeURL("seules les adresses https:// sont acceptées")
    if not u.hostname or u.username or u.password:
        raise UnsafeURL("adresse invalide ou contenant des identifiants")
    port = u.port or 443
    return u.scheme, u.hostname, port, public_ips(u.hostname, port)


def fetch(url: str, *, limit: int = 20_000_000, timeout: float = 30, headers: dict | None = None, method: str = "GET", redirects: int = 5) -> httpx.Response:
    """La connexion vise l'adresse IP déjà vérifiée (pas de seconde résolution DNS)."""
    for _ in range(redirects + 1):
        _, host, port, ips = check_url(url)
        u = urlsplit(url)
        ip = f"[{ips[0]}]" if ":" in ips[0] else ips[0]
        target, ext = u._replace(netloc=f"{ip}:{port}").geturl(), {"sni_hostname": host}
        hdr = {**UA, **(headers or {}), "Host": host if port == 443 else f"{host}:{port}"}
        try:
            with httpx.Client(timeout=timeout, trust_env=False) as c, c.stream(method, target, headers=hdr, extensions=ext) as r:
                if r.is_redirect:
                    nxt = urljoin(url, r.headers.get("location", ""))
                    if urlsplit(nxt).hostname != host and headers:
                        headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
                    url = nxt
                    continue
                body = bytearray()
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise FetchError("réponse trop volumineuse")
                hs = [(k, v) for k, v in r.headers.items() if k not in ("content-encoding", "content-length", "transfer-encoding")]
                return httpx.Response(r.status_code, headers=hs, content=bytes(body), request=httpx.Request(method, url))
        except httpx.HTTPError as e:
            raise FetchError(f"{host} : {type(e).__name__} {e}") from e
    raise FetchError("trop de redirections")
