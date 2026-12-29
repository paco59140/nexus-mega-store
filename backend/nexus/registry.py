"""Lecture anonyme des registres d'images : existence, empreinte, taille. Rien n'est téléchargé."""
import re
from urllib.parse import urlencode

from .netsafe import FetchError, fetch

ACCEPT = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"


class NotFound(FetchError):
    pass


def split(image: str) -> tuple[str, str, str]:
    """-> (registre, dépôt, étiquette)"""
    name, _, digest = image.partition("@")
    head, sep, last = name.rpartition("/")
    last, _, tag = last.partition(":")
    name = head + sep + last
    first, _, rest = name.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        reg, repo = first, rest
    else:
        reg, repo = "registry-1.docker.io", name if "/" in name else f"library/{name}"
    return ("registry-1.docker.io" if reg in ("docker.io", "index.docker.io") else reg), repo, digest or tag or "latest"


def remote_digest(image: str) -> str:
    """Empreinte publiée par le registre (requête HEAD anonyme, sans téléchargement)."""
    reg, repo, tag = split(image)
    url, h = f"https://{reg}/v2/{repo}/manifests/{tag}", {"Accept": ACCEPT}
    r = fetch(url, method="HEAD", headers=h, timeout=15)
    if r.status_code == 401:
        ch = dict(re.findall(r'(\w+)="([^"]*)"', r.headers.get("www-authenticate", "")))
        if "realm" not in ch:
            raise FetchError("registre privé")
        tok = fetch(f"{ch['realm']}?{urlencode({k: v for k, v in {'service': ch.get('service'), 'scope': f'repository:{repo}:pull'}.items() if v})}", timeout=15)
        if tok.status_code != 200:
            raise FetchError("accès refusé par le registre")
        d = tok.json()
        r = fetch(url, method="HEAD", headers={**h, "Authorization": f"Bearer {d.get('token') or d.get('access_token')}"}, timeout=15)
    if r.status_code == 404:
        raise NotFound(f"image introuvable dans le registre : {image}")
    if r.status_code != 200:
        raise FetchError(f"réponse {r.status_code} du registre")
    return r.headers.get("docker-content-digest", "")
