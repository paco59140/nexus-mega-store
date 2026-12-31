"""Client du docker-agent. Le backend n'a aucun autre accès à Docker."""
import json
from collections.abc import Iterator
from urllib.parse import quote

import httpx


class AgentError(Exception):
    def __init__(self, status: int, message: str, code: str = "", grant: str | None = None):
        super().__init__(message)
        self.status, self.code, self.grant = status, code, grant


class Agent:
    def __init__(self, url: str, token: str, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, transport=transport, trust_env=False, timeout=httpx.Timeout(10, read=330, write=330))

    def _check(self, r: httpx.Response) -> None:
        if r.status_code >= 400:
            r.read()
            try:
                d = r.json()
            except ValueError:
                d = {}
            msg = d.get("detail") or f"erreur de l'agent ({r.status_code})"
            raise AgentError(r.status_code, msg if isinstance(msg, str) else json.dumps(msg, ensure_ascii=False)[:600], d.get("code", ""), d.get("grant"))

    def call(self, method: str, path: str, body=None, /, *, timeout=None, **params):
        try:
            r = self.http.request(method, path, json=body, params=params or None, **({"timeout": timeout} if timeout else {}))
        except httpx.HTTPError as e:
            raise AgentError(503, f"docker-agent injoignable ({type(e).__name__})", "unreachable") from e
        self._check(r)
        return r.json()

    def get(self, path: str, /, **params):
        return self.call("GET", path, **params)

    def pull(self, image: str) -> Iterator[dict]:
        try:
            with self.http.stream("POST", "/v1/images/pull", json={"image": image}, timeout=httpx.Timeout(10, read=1800)) as r:
                self._check(r)
                for line in r.iter_lines():
                    ev = json.loads(line)
                    if ev.get("error"):
                        raise AgentError(502, ev["error"], "docker")
                    yield ev
        except httpx.HTTPError as e:
            raise AgentError(503, f"téléchargement interrompu ({type(e).__name__})", "unreachable") from e

    def copy_folder(self, inst: str, body: dict) -> Iterator[dict]:
        try:
            with self.http.stream("POST", f"/v1/apps/{quote(inst)}/folder/copy", json=body, timeout=httpx.Timeout(10, read=1800)) as r:
                self._check(r)
                for line in r.iter_lines():
                    ev = json.loads(line)
                    if ev.get("error"):
                        raise AgentError(502, ev["error"], "folder")
                    yield ev
        except httpx.HTTPError as e:
            raise AgentError(503, f"copie interrompue ({type(e).__name__})", "unreachable") from e

    def export(self, cid: str, path: str) -> Iterator[bytes]:
        try:
            with self.http.stream("GET", f"/v1/containers/{quote(cid)}/data", params={"path": path}, timeout=httpx.Timeout(10, read=1800)) as r:
                self._check(r)
                yield from r.iter_bytes(1 << 18)
        except httpx.HTTPError as e:
            raise AgentError(503, f"sauvegarde interrompue ({type(e).__name__})", "unreachable") from e

    def import_(self, cid: str, path: str, chunks) -> None:
        try:
            self._check(self.http.put(f"/v1/containers/{quote(cid)}/data", params={"path": path}, content=chunks, timeout=httpx.Timeout(10, read=1800, write=1800)))
        except httpx.HTTPError as e:
            raise AgentError(503, f"restauration interrompue ({type(e).__name__})", "unreachable") from e
