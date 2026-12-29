"""Contrat des adaptateurs de catalogue. Un format = une classe enregistrée avec @adapter."""
import re
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from ...compose import ComposeError
from ...models import Manifest

MAX_FILE = 12_000_000


class SourceTree:
    """Accès en lecture à un modèle de source : dossier local ou dictionnaire (tests, archives)."""

    def __init__(self, root: Path | None = None, files: dict[str, str] | None = None, url: str = ""):
        self.root, self.url = root.resolve() if root else None, url
        self._mem = files or {}
        self._paths: list[str] | None = None

    def paths(self) -> list[str]:
        if self._paths is None:
            if self.root:
                self._paths = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file() and not p.is_symlink() and ".git" not in p.parts)
            else:
                self._paths = sorted(self._mem)
        return self._paths

    def match(self, pattern: str) -> list[str]:
        rx = re.compile(pattern)
        return [p for p in self.paths() if rx.fullmatch(p)]

    def read(self, path: str) -> str | None:
        path = PurePosixPath(path).as_posix()
        if ".." in path.split("/"):
            return None
        if not self.root:
            return self._mem.get(path)
        f = self.root / path
        try:
            if f.is_symlink() or not f.is_file() or f.stat().st_size > MAX_FILE or not f.resolve().is_relative_to(self.root):
                return None
            return f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def under(self, folder: str) -> list[str]:
        """Fichiers d'un dossier du modèle, chemins relatifs à celui-ci."""
        pre = folder.strip("/") + "/"
        return [p[len(pre):] for p in self.paths() if p.startswith(pre)]

    def file_url(self, path: str) -> str:
        return f"{self.url.rstrip('/')}/{path}" if self.url else ""


class Skip(Exception):
    """Entrée sans intérêt (modèle interne, exemple…)."""


class Adapter:
    format = ""
    label = ""
    # Motifs de fichiers à récupérer (syntaxe git sparse-checkout).
    sparse: list[str] = []

    def entries(self, tree: SourceTree) -> Iterator[str]:
        raise NotImplementedError

    def parse(self, tree: SourceTree, entry: str) -> Manifest:
        raise NotImplementedError

    def run(self, tree: SourceTree) -> Iterator[tuple[str, Manifest | None, str]]:
        """Produit (entrée, manifeste ou None, erreur). Une entrée illisible n'arrête pas les autres."""
        for e in self.entries(tree):
            try:
                yield e, self.parse(tree, e), ""
            except Skip:
                continue
            except (ComposeError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
                yield e, None, f"{type(exc).__name__} : {str(exc)[:300]}"


REGISTRY: dict[str, Adapter] = {}


def adapter(cls: type[Adapter]) -> type[Adapter]:
    REGISTRY[cls.format] = cls()
    return cls


def clean(html: str, limit: int = 4000) -> str:
    """Texte brut : les descriptions importées ne sont jamais rendues comme du HTML."""
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", str(html or ""), flags=re.S | re.I)
    s = re.sub(r"</?(p|br|li|ul|div|h\d)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]{1,500}>", "", s)
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()[:limit]


def reader(tree: SourceTree, base: str) -> dict:
    """Accès aux fichiers livrés avec un modèle, pour compose.Context."""
    def join(p: str) -> str:
        return f"{base}/{p}".strip("/")
    return {"read_file": lambda p: tree.read(join(p)), "list_files": lambda p: [f"{p}/{x}".strip("/") for x in tree.under(join(p))]}


def as_list(v) -> list:
    return v if isinstance(v, list) else [] if v in (None, "") else [v]


def https(u) -> str:
    u = str(u or "").strip()
    return u if re.match(r"https?://[^\s\"'<>]+$", u) else ""
