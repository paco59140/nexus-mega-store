"""Téléchargement des sources : git partiel (fichiers utiles seulement) ou API JSON."""
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..netsafe import FetchError, UnsafeURL, check_url, fetch
from .adapters import REGISTRY, SourceTree
from .adapters.base import MAX_FILE

GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_LFS_SKIP_SMUDGE": "1", "GIT_ASKPASS": "", "LC_ALL": "C"}
GIT_OPTS = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-c", f"core.hooksPath={os.devnull}", "-c", "core.symlinks=false", "-c", "submodule.recurse=false",
            "-c", "http.followRedirects=false", "-c", "core.autocrlf=false", "-c", "core.longpaths=true", "-c", "credential.helper=", "-c", "advice.detachedHead=false",
            # Pas d'entretien en arrière-plan : le dépôt est jeté aussitôt, et chaque processus détaché resterait mort dans le conteneur.
            "-c", "gc.auto=0", "-c", "maintenance.auto=false"]
REF = re.compile(r"[A-Za-z0-9][\w./-]{0,120}")
MAX_CHECKOUT = 300_000_000


def pin(url: str) -> list[str]:
    """Adresses vérifiées, imposées à git : il ne refait pas la résolution du nom, qui pourrait mener ailleurs."""
    _, host, port, ips = check_url(url)
    return ["-c", f"http.curloptResolve={host}:{port}:{','.join(ips)}"]


def git(args: list[str], cwd: Path | None = None, timeout: int = 600, to: list[str] = ()) -> str:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "HOME", "SSL_CERT_FILE")} | GIT_ENV
    try:
        r = subprocess.run(["git", *GIT_OPTS, *to, *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise FetchError("délai dépassé pendant le téléchargement Git") from e
    except OSError as e:
        raise FetchError(f"git indisponible : {e}") from e
    if r.returncode:
        raise FetchError("git : " + (r.stderr.strip().splitlines() or ["échec"])[-1][:300])
    return r.stdout.strip()


def clone(url: str, ref: str, dest: Path, sparse: list[str]) -> str:
    """Clone superficiel et partiel. Le dossier final n'est remplacé qu'en cas de succès."""
    to = pin(url)
    if ref and (not REF.fullmatch(ref) or ".." in ref):
        raise UnsafeURL("branche ou étiquette invalide")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".sync-", dir=dest.parent))
    try:
        repo = tmp / "r"
        git(["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--no-checkout", "--no-tags", *(["--branch", ref] if ref else []), "--", url, str(repo)], to=to)
        if sparse:
            git(["sparse-checkout", "set", "--no-cone", *sparse], repo, to=to)
        git(["checkout", "--quiet"], repo, to=to)
        rev = git(["rev-parse", "HEAD"], repo)
        if sum(f.stat().st_size for f in repo.rglob("*") if f.is_file() and ".git" not in f.parts) > MAX_CHECKOUT:
            raise FetchError("dépôt trop volumineux")
        rmtree(repo / ".git")
        old = tmp / "old"
        if dest.exists():
            dest.rename(old)
        repo.rename(dest)
        return rev
    finally:
        rmtree(tmp)


def rmtree(p: Path) -> None:
    def fix(fn, path, _):
        try:
            os.chmod(path, 0o700)
            fn(path)
        except OSError:
            pass
    shutil.rmtree(p, onexc=fix)


def download(src: dict, cache: Path) -> tuple[SourceTree, str]:
    ad = REGISTRY[src["format"]]
    dest = cache / re.sub(r"[^a-z0-9-]", "_", src["id"])
    if src["format"] == "linuxserver" or src["url"].split("?")[0].endswith(".json"):
        r = fetch(src["url"], limit=60_000_000 if src["format"] == "unraid" else MAX_FILE, timeout=60)
        if r.status_code != 200:
            raise FetchError(f"réponse HTTP {r.status_code}")
        tree = SourceTree(files={"images.json" if src["format"] == "linuxserver" else "templates.json": r.text}, url="")
        rev = r.headers.get("last-modified", "")
    else:
        rev = clone(src["url"], src.get("ref", ""), dest, ad.sparse)
        tree = SourceTree(dest, url=src["url"].removesuffix(".git") + "/tree/HEAD")
    if src["format"] == "portainer":
        tree = _with_stacks(tree, ad)
    return tree, rev


def probe(src: dict) -> str:
    """Vérifie que la source répond et rend sa révision actuelle, sans télécharger son contenu."""
    to = pin(src["url"])
    if src["format"] == "linuxserver" or src["url"].split("?")[0].endswith(".json"):
        r = fetch(src["url"], limit=60_000_000, timeout=30)
        if r.status_code != 200:
            raise FetchError(f"réponse HTTP {r.status_code}")
        return r.headers.get("last-modified", "") or r.headers.get("etag", "")
    ref = src.get("ref") or "HEAD"
    if not REF.fullmatch(ref) or ".." in ref:
        raise UnsafeURL("branche ou étiquette invalide")
    out = git(["ls-remote", "--", src["url"], ref], timeout=40, to=to)
    if not out:
        raise FetchError("branche introuvable dans ce dépôt")
    return out.split()[0]


def _with_stacks(tree: SourceTree, ad) -> SourceTree:
    """Les templates Portainer renvoient à des stacks d'autres dépôts : on lit ces fichiers-là."""
    files = {p: tree.read(p) for p in tree.paths()}

    def get(item):
        repo, path = item
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"[\w./ -]+", path) or ".." in path:
            return None
        try:
            r = fetch(f"https://raw.githubusercontent.com/{repo}/HEAD/{path.replace(' ', '%20')}", limit=1_000_000)
        except (FetchError, UnsafeURL):
            return None
        return (f"_stacks/{repo}/{path}".lower(), r.text) if r.status_code == 200 else None
    with ThreadPoolExecutor(8) as ex:
        for x in ex.map(get, sorted(ad.stacks(tree))):
            if x:
                files[x[0]] = x[1]
    return SourceTree(files={k: v for k, v in files.items() if v is not None}, url=tree.url)
