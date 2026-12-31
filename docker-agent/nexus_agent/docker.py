"""Client minimal de l'API Docker Engine (socket Unix ou transport injecté pour les tests)."""
import base64
import json
from collections.abc import Iterator
from urllib.parse import quote, unquote

import httpx


class DockerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def split_image(image: str) -> tuple[str, str]:
    """« repo:tag », « repo@sha256:… » -> (repo, tag ou empreinte)."""
    if "@" in image:
        repo, digest = image.split("@", 1)
        head, sep, last = repo.rpartition("/")
        return head + sep + last.split(":")[0], digest
    head, sep, last = image.rpartition("/")
    if ":" in last:
        name, tag = last.split(":", 1)
        return head + sep + name, tag
    return image, "latest"


class Docker:
    def __init__(self, socket: str = "/var/run/docker.sock", transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(
            transport=transport or httpx.HTTPTransport(uds=socket),
            base_url="http://docker", timeout=httpx.Timeout(60, read=300),
        )

    def _raise(self, r: httpx.Response) -> None:
        if r.status_code < 400:
            return
        r.read()
        try:
            msg = r.json().get("message", r.text)
        except ValueError:
            msg = r.text
        raise DockerError(r.status_code, msg.strip() or f"erreur Docker {r.status_code}")

    @staticmethod
    def _safe(path: str) -> str:
        """Dernier rempart : aucun chemin ne peut remonter vers une autre route de l'API Docker."""
        if any(x in ("..", ".") for x in unquote(path).split("/")) or any(x in path for x in "?#\\"):
            raise DockerError(400, "chemin d'API refusé")
        return path

    def call(self, method: str, path: str, /, *, params=None, json_body=None, content=None, headers=None):
        self._safe(path)
        try:
            r = self.http.request(method, path, params=params, json=json_body, content=content, headers=headers)
        except httpx.HTTPError as e:
            raise DockerError(503, f"moteur Docker injoignable : {e}") from e
        self._raise(r)
        if r.headers.get("content-type", "").startswith("application/json") and r.content:
            return r.json()
        return r.content

    def get(self, path, /, **params):
        return self.call("GET", path, params=params)

    def stat(self, cid: str, path: str) -> dict | None:
        """Nature d'un chemin dans un conteneur, sans lire son contenu. None s'il n'existe pas."""
        try:
            r = self.http.request("HEAD", f"/containers/{quote(cid)}/archive", params={"path": path})
        except httpx.HTTPError as e:
            raise DockerError(503, f"moteur Docker injoignable : {e}") from e
        raw = r.headers.get("x-docker-container-path-stat")
        return json.loads(base64.b64decode(raw)) if r.status_code == 200 and raw else None

    def pull(self, image: str) -> Iterator[dict]:
        repo, tag = split_image(image)
        with self.http.stream("POST", "/images/create", params={"fromImage": repo, "tag": tag}, timeout=httpx.Timeout(60, read=1800)) as r:
            self._raise(r)
            for line in r.iter_lines():
                if line.strip():
                    yield json.loads(line)

    def stream_get(self, path: str, /, **params) -> Iterator[bytes]:
        with self.http.stream("GET", self._safe(path), params=params) as r:
            self._raise(r)
            yield from r.iter_bytes(65536)

    def logs(self, cid: str, tail: int = 200, since: int = 0) -> str:
        raw = self.get(f"/containers/{quote(cid)}/logs", stdout=1, stderr=1, tail=tail, timestamps=1, since=since)
        if isinstance(raw, (dict, list)):
            return json.dumps(raw)
        return demux(raw)


def demux(raw: bytes) -> str:
    """Retire les en-têtes de 8 octets du flux multiplexé (absents si TTY)."""
    out, i = [], 0
    while i + 8 <= len(raw):
        if raw[i] > 2 or raw[i + 1:i + 4] != b"\0\0\0":
            return raw.decode("utf-8", "replace") if i == 0 else b"".join(out).decode("utf-8", "replace")
        n = int.from_bytes(raw[i + 4:i + 8], "big")
        out.append(raw[i + 8:i + 8 + n])
        i += 8 + n
    return b"".join(out).decode("utf-8", "replace") if out else raw.decode("utf-8", "replace")
