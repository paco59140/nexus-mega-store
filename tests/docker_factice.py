#!/usr/bin/python3
"""Commande « docker » factice, avec mémoire : images, conteneurs et conversion de la base. Aucun vrai Docker."""
import json
import os
import pathlib
import re
import shutil
import sqlite3
import sys

S = pathlib.Path(os.environ["STUB"])
F = S / "docker.json"
st = json.loads(F.read_text())
a, cmd = sys.argv[1:], " ".join(sys.argv[1:])
with (S / "calls").open("a") as f:
    f.write(cmd + "\n")
panne = lambda n: (S / f"panne-{n}").exists()  # noqa: E731
DB = pathlib.Path("data/nexus/nexus.db")


def save():
    F.write_text(json.dumps(st))


def schema(set_to=None):
    c = sqlite3.connect(DB)
    if set_to:
        c.execute(f"pragma user_version={set_to}")
    v = c.execute("pragma user_version").fetchone()[0]
    c.close()
    return v


def sain():
    v = st["versions"].get(st["conteneurs"].get("backend", ""), "")
    return DB.exists() and v and not (panne("sante") and v == "1.2.2") and not panne("sante-partout") and not (panne("sante-apres") and "sha256:backend-120" in st["versions"]) and schema() <= {"1.2.1": 5, "1.2.2": 6}[v] and st["marche"]


if cmd.startswith("compose stop"):
    st["marche"] = False
elif cmd.startswith("compose config --images"):
    print(*re.findall(r"image: (\S+)", pathlib.Path("docker-compose.yml").read_text()), sep="\n")
elif cmd.startswith("compose up"):
    noms = re.findall(r"image: (\S+)", pathlib.Path("docker-compose.yml").read_text())
    for n in noms:
        st["conteneurs"][n.split("/")[1].split(":")[0]] = st["tags"].get(n) or sys.exit(1)
    st["marche"] = True
    v = st["versions"][st["conteneurs"]["backend"]]
    save()
    if v == "1.2.2" and panne("migration"):
        c = sqlite3.connect(DB, isolation_level=None)
        c.execute("pragma user_version=6")
        c.execute("drop table temoin")
        sys.exit(1)
    if v == "1.2.2":
        schema(6)
    if v == "1.2.2" and panne("tue"):
        import signal
        pid = int((S.parent / "nexus/data/maj/pid").read_text()) if (S.parent / "nexus/data/maj/pid").exists() else os.getppid()
        os.kill(pid, signal.SIGKILL)
        sys.exit(1)
elif a[0] == "load":
    if panne("images"):
        sys.exit(1)
    for s in ("frontend", "backend", "docker-agent"):
        if not (panne("image-absente") and s == "docker-agent"):
            st["tags"][f"nexus-mega-store/{s}:1.2.2"] = f"sha256:{s}-120"
        st["versions"][f"sha256:{s}-120"] = "1.2.2"
elif a[0] == "tag":
    st["tags"][a[2]] = st["tags"].get(a[1], a[1])
elif cmd.startswith("image inspect"):
    if panne("ancienne-image") and "-111" in a[2]:
        sys.exit(1)
    sys.exit(0 if a[2] in st["tags"] or a[2] in st["versions"] else 1)
elif cmd.startswith("inspect -f {{.State.Health.Status}}"):
    print("healthy" if sain() else "unhealthy")
elif cmd.startswith("inspect -f {{range .Mounts}}"):
    print("/data")
elif cmd.startswith("inspect -f {{.Config.User}}"):
    print("1000:1000")
elif cmd.startswith("inspect -f {{.Image}}"):
    print(st["conteneurs"][a[-1].removeprefix("nexus-")])
elif cmd.startswith("inspect -f {{.Config.Image}}"):
    print(f"nexus-mega-store/{a[-1].removeprefix('nexus-')}:{st['versions'][st['conteneurs'][a[-1].removeprefix('nexus-')]]}")
elif cmd.startswith("exec nexus-frontend"):
    if not sain():
        sys.exit(1)
    print(json.dumps({"status": "ok", "version": st["versions"][st["conteneurs"]["backend"]]}))
elif cmd.startswith("exec nexus-backend python -c import urllib"):
    print(401)
elif cmd.startswith("exec nexus-backend python -c"):
    if panne("sauvegarde"):
        sys.exit(1)
    shutil.copy(DB, DB.parent / re.search(r"/data/(export-\S+?\.db)", cmd)[1])
save()
