"""Registre interne de propriété : NEXUS ne modifie que ce qu'il a lui-même créé et noté ici.

Un nom ou une étiquette peuvent être copiés par n'importe quel fichier Compose. L'identifiant attribué par Docker, non."""
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

EMPTY = {"version": 1, "seq": 0, "containers": {}, "networks": {}, "volumes": {}, "images": {}, "adopted": {}, "flows": {}, "external_ops": {}}


class Registry:
    def __init__(self, state_dir: str):
        self.file = Path(state_dir) / "registre.json"
        self.lock = threading.RLock()
        self.new = not self.file.exists()
        self.data = {k: (dict(v) if isinstance(v, dict) else v) for k, v in EMPTY.items()}
        if not self.new:
            # Un registre illisible arrête l'agent : le recréer en silence ferait perdre la preuve de propriété.
            try:
                self.data |= json.loads(self.file.read_text(encoding="utf-8"))
            except ValueError as e:
                raise SystemExit(f"registre de propriété illisible ({self.file}) : {e}. Restaurez data/agent depuis une sauvegarde.") from e

    @contextmanager
    def edit(self):
        with self.lock:
            yield self.data
            write_json(self.file, self.data)

    def owns(self, kind: str, key: str, **match) -> bool:
        r = self.data[kind].get(key)
        return r is not None and all(r.get(k) == v for k, v in match.items())

    def get(self, kind: str, key: str) -> dict:
        return self.data[kind].get(key) or {}

    def add(self, kind: str, key: str, **info) -> None:
        with self.edit() as d:
            d[kind][key] = {**info, "since": time.time()}

    def drop(self, kind: str, key: str) -> None:
        if key in self.data[kind]:
            with self.edit() as d:
                d[kind].pop(key, None)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
