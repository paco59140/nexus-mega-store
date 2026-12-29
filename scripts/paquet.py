"""Lit le programme livré. Lancé par update.sh avec « python3 -I », bibliothèque standard seulement.

paquet.py version programme.zip          affiche la version
paquet.py installer programme.zip DOSSIER   copie les fichiers, sans jamais toucher à .env, data ni apps
"""
import os
import re
import sys
import zipfile

GARDE = {"data", "apps", ".env", "sauvegardes-nexus"}


def fichiers(z):
    """(chemin relatif, contenu), après contrôle de chaque nom."""
    for i in z.infolist():
        if i.is_dir():
            continue
        parts = i.filename.split("/")[1:]
        if not parts or "\\" in i.filename or i.filename.startswith("/") or any(p in ("", ".", "..") for p in parts) or parts[0] in GARDE or (i.external_attr >> 16) & 0o170000 == 0o120000:
            raise SystemExit("chemin refusé dans le paquet : " + ascii(i.filename))
        yield "/".join(parts), z.read(i)


def installer(z, racine):
    racine = os.path.realpath(racine)
    tout = list(fichiers(z))  # lecture complète (et contrôle CRC) avant la première écriture
    own = os.stat(racine)
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    for rel, data in tout:
        p = os.path.join(racine, *rel.split("/"))
        d = os.path.dirname(p)
        if os.path.commonpath([os.path.realpath(d), racine]) != racine:
            raise SystemExit("dossier refusé (lien symbolique) : " + ascii(rel))
        neufs = []
        while not os.path.isdir(d):
            neufs.append(d)
            d = os.path.dirname(d)
        for n in reversed(neufs):
            os.mkdir(n)
            root and os.chown(n, own.st_uid, own.st_gid)
        with open(p + ".nouveau", "wb") as f:
            f.write(data)
        os.chmod(p + ".nouveau", 0o755 if rel.endswith(".sh") else 0o644)
        root and os.chown(p + ".nouveau", own.st_uid, own.st_gid)
        os.replace(p + ".nouveau", p)


if __name__ == "__main__":
    try:
        with zipfile.ZipFile(sys.argv[2]) as z:
            if sys.argv[1] == "version":
                noms = {r: d for r, d in fichiers(z)}
                v = re.search(rb"""__version__ = ["']([0-9]+\.[0-9]+\.[0-9]+)["']""", noms["backend/nexus/__init__.py"])
                if not v or "docker-compose.yml" not in noms or "scripts/verify.sh" not in noms:
                    raise SystemExit("paquet incomplet")
                print(v[1].decode())
            else:
                installer(z, sys.argv[3])
    except (zipfile.BadZipFile, KeyError, OSError, IndexError) as e:
        raise SystemExit(f"paquet illisible : {type(e).__name__}") from e
