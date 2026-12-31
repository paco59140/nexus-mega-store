"""Outil lancé dans un conteneur jetable, sans réseau : regarde ou remplit le nouveau dossier de données d'une application.

/r est le dossier autorisé, /from les données actuelles en lecture seule. Rien d'autre du serveur n'est visible ici.
Un dossier déjà rempli n'est jamais modifié ni effacé, sauf la copie inachevée que NEXUS a lui-même marquée.
"""
import contextlib
import hashlib
import json
import os
import shutil
import stat
import sys
import time

R, F = os.environ.get("NEXUS_R", "/r"), os.environ.get("NEXUS_F", "/from")
MARK = ".nexus-copie-inachevee"


class Refus(Exception):
    pass


def out(**k):
    print("NEXUS-DOSSIER " + json.dumps(k, ensure_ascii=True), flush=True)


def walk(rel: str, create: bool = False) -> tuple[str, list[str]]:
    """Descend dossier par dossier. Un lien pourrait mener ailleurs : il est refusé."""
    cur, made = R, []
    for part in [x for x in rel.split("/") if x]:
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise Refus(f"lien symbolique refusé : {part}")
        if not os.path.exists(cur):
            if not create:
                return "", []
            os.mkdir(cur, 0o755)
            made.append(cur)
        elif not os.path.isdir(cur):
            raise Refus(f"{part} est un fichier, pas un dossier")
    return cur, made


def marker(d: str) -> dict | None:
    p = os.path.join(d, MARK)
    if os.path.islink(p) or not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except ValueError:
        return {}


def size() -> tuple[int, int]:
    n = b = 0
    for root, _, files in os.walk(F):
        for x in files:
            s = os.lstat(os.path.join(root, x))
            n, b = n + 1, b + (s.st_size if stat.S_ISREG(s.st_mode) else 0)
    return n, b


def look(rel: str) -> None:
    d, _ = walk(rel)
    s = os.stat(F)
    n, b = size()
    names = os.listdir(d) if d else []
    m = bool(d) and marker(d) is not None
    out(exists=bool(d), empty=not names or m, entries=len(names), free=shutil.disk_usage(R).free, files=n, bytes=b, uid=s.st_uid, gid=s.st_gid)


def folders(rel: str) -> None:
    """Noms des sous-dossiers, pour les choisir à l'écran. Aucun nom de fichier ni contenu n'est lu."""
    d, _ = walk(rel)
    if not d:
        raise Refus("ce dossier n'existe pas")
    out(folders=sorted((x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x)) and not os.path.islink(os.path.join(d, x))), key=str.lower)[:1000])


def ensure(rel: str, uid: str, gid: str) -> None:
    """Crée le dossier choisi à l'installation s'il manque. Un dossier existant n'est pas modifié."""
    d, made = walk(rel, True)
    for x in made:
        os.chown(x, int(uid), int(gid))
    out(made=[os.path.relpath(x, R) for x in made], empty=not os.listdir(d))


def undo(rel: str, who: str) -> None:
    """Retire une copie inachevée, reconnue à sa marque, et remet le dossier mis de côté."""
    d, _ = walk(rel)
    m = marker(d) if d else None
    if m is None or m.get("who") != who:
        return
    for x in os.listdir(d):
        if x != MARK:
            p = os.path.join(d, x)
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
    os.unlink(os.path.join(d, MARK))
    for x in reversed(m.get("made") or []):
        with contextlib.suppress(OSError):  # rmdir ne retire qu'un dossier vide
            os.rmdir(os.path.join(R, x))
    if m.get("aside") and not os.path.exists(d):
        os.rename(os.path.join(R, m["aside"]), d)


def prepare(rel: str, who: str, replace: bool) -> None:
    undo(rel, who)
    d, _ = walk(rel)
    n, b = size()
    kept = ""
    if d and os.listdir(d):
        if not replace:
            raise Refus("ce dossier n'est pas vide : choisissez un dossier vide ou nouveau, ou utilisez son contenu")
        kept = f"{rel.rstrip('/')}.ancien-{time.strftime('%Y%m%d-%H%M%S')}"
    free = shutil.disk_usage(R).free
    if free < b + (1 << 30):
        raise Refus(f"place insuffisante : {b >> 20} Mio à copier, {free >> 20} Mio libres, 1 Gio de marge exigé")
    if kept:
        os.rename(d, os.path.join(R, kept))
    d, made = walk(rel, True)
    with open(os.path.join(d, MARK), "x", encoding="utf-8") as f:
        json.dump({"who": who, "made": [os.path.relpath(x, R) for x in made], "aside": kept}, f)
    s = os.stat(F)
    if made:
        os.chown(d, s.st_uid, s.st_gid)
        os.chmod(d, stat.S_IMODE(s.st_mode))
    out(files=n, bytes=b, uid=s.st_uid, gid=s.st_gid, made=[os.path.relpath(x, R) for x in made])


def aside(rel: str) -> None:
    """Met le contenu de côté et remet à sa place un dossier vide, avec le même propriétaire et les mêmes droits."""
    d, _ = walk(rel)
    if not d or not rel:
        raise Refus("dossier introuvable")
    if not os.listdir(d):
        return out(aside="")
    kept = f"{rel.rstrip('/')}.ancien-{time.strftime('%Y%m%d-%H%M%S')}"
    q, s = os.path.join(R, kept), os.stat(d)
    os.rename(d, q)
    os.mkdir(d, 0o700)
    os.chown(d, s.st_uid, s.st_gid)
    shutil.copystat(q, d)
    out(aside=kept)


def strip(rel: str, made: str) -> None:
    """Certains NAS font hériter des droits qui ferment les sous-dossiers à leur propre créateur. Seuls les dossiers créés ici les perdent."""
    d, _ = walk(rel)
    for x in json.loads(made):
        if x != rel and not rel.startswith(x + "/"):
            raise Refus("dossier inconnu")
        p = os.path.join(R, x)
        for a in ("system.posix_acl_default", "system.posix_acl_access"):
            with contextlib.suppress(OSError):
                os.removexattr(p, a)
        os.chmod(p, stat.S_IMODE(os.stat(F).st_mode) if p == d and os.path.isdir(F) else 0o755)
    out(ok=True)


def attempt(rel: str) -> None:
    """Lancé avec le compte de l'application : elle doit pouvoir créer un dossier, puis écrire dedans."""
    d = os.path.join(R, rel, f".nexus-essai-{os.getpid()}")
    try:
        os.mkdir(d)
        with open(os.path.join(d, "x"), "w") as f:
            f.write("x")
        os.unlink(os.path.join(d, "x"))
        ok = True
    except OSError:
        ok = False
    with contextlib.suppress(OSError):
        os.rmdir(d)
    out(writable=ok, open=bool(os.stat(os.path.join(R, rel)).st_mode & 0o005 == 0o005))


def digest(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def same(src: str, dst: str, s) -> None:
    os.lchown(dst, s.st_uid, s.st_gid)
    if not stat.S_ISLNK(s.st_mode):
        os.chmod(dst, stat.S_IMODE(s.st_mode))
        for a in os.listxattr(src):
            if a.startswith("user."):
                with contextlib.suppress(OSError):
                    os.setxattr(dst, a, os.getxattr(src, a))
    os.utime(dst, ns=(s.st_atime_ns, s.st_mtime_ns), follow_symlinks=False)


def copy(rel: str, who: str) -> None:
    d, _ = walk(rel)
    if (marker(d) or {}).get("who") != who:
        raise Refus("copie inconnue")
    total, done, last, links, skipped, n = size()[1], 0, 0.0, {}, 0, 0

    def level(a: str, b: str) -> None:
        nonlocal done, last, skipped, n
        for x in sorted(os.listdir(a)):
            p, q = os.path.join(a, x), os.path.join(b, x)
            s = os.lstat(p)
            if stat.S_ISDIR(s.st_mode):
                os.mkdir(q)
                level(p, q)
            elif stat.S_ISLNK(s.st_mode):
                os.symlink(os.readlink(p), q)
            elif stat.S_ISREG(s.st_mode):
                n += 1
                if s.st_nlink > 1 and (s.st_dev, s.st_ino) in links:
                    os.link(links[s.st_dev, s.st_ino], q)
                    continue
                h = hashlib.sha256()
                with open(p, "rb") as i, open(q, "xb") as o:
                    while c := i.read(1 << 20):
                        h.update(c)
                        o.write(c)
                        done += len(c)
                        if time.monotonic() - last > 1:
                            last = time.monotonic()
                            print(f"NEXUS-PROGRES {done} {total}", flush=True)
                    o.flush()
                    os.fsync(o.fileno())
                if digest(q) != h.hexdigest():
                    raise Refus(f"copie différente de l'original : {x}")
                links[s.st_dev, s.st_ino] = q
            else:
                skipped += 1  # prise ou tube : recréé par l'application à son démarrage
                continue
            same(p, q, s)
    level(F, d)
    out(files=n, bytes=done, skipped=skipped)


def finish(rel: str, who: str) -> None:
    d, _ = walk(rel)
    m = marker(d) if d else None
    if m is not None and m.get("who") == who:
        os.unlink(os.path.join(d, MARK))
    out(aside=(m or {}).get("aside", ""))


def main(mode: str, rel: str, who: str = "", replace: str = "") -> int:
    try:
        if mode == "undo":
            undo(rel, who)
            out(ok=True)
        else:
            {"look": lambda: look(rel), "prepare": lambda: prepare(rel, who, replace == "1"), "strip": lambda: strip(rel, who), "attempt": lambda: attempt(rel), "copy": lambda: copy(rel, who), "finish": lambda: finish(rel, who), "aside": lambda: aside(rel), "link": lambda: walk(rel), "folders": lambda: folders(rel), "ensure": lambda: ensure(rel, who, replace)}[mode]()
        return 0
    except Refus as e:
        out(error=str(e))
    except OSError as e:
        out(error="plus de place sur le disque" if e.errno == 28 else f"{e.strerror} ({os.path.basename(str(e.filename or ''))})")
    return 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
