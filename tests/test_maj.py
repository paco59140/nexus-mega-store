"""Mise à jour et retour arrière de NEXUS : vrais scripts, dans un vrai Linux, avec une commande docker factice."""
import json
import os
import shutil
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LINUX = sys.platform != "win32"
WSL = ["wsl", "-d", "nexus-docker", "-u", "root", "-e"]
pytestmark = pytest.mark.skipif(not LINUX and (not shutil.which("wsl") or subprocess.run([*WSL, "true"], capture_output=True).returncode != 0), reason="ni Linux ni distribution WSL d'essai")


def linux(script, data=None):
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    r = subprocess.run([*([] if LINUX else WSL), "sh", "-c", script], input=data, capture_output=True, env=env, timeout=90)
    r.out = (r.stdout + r.stderr).decode("utf-8", "replace")
    return r


class Boite:
    def __init__(self, tmp):
        self.d = f"/tmp/essai-maj-{uuid.uuid4().hex[:10]}"
        src = tmp / "colis"
        (src / "nexus/scripts").mkdir(parents=True)
        (src / "stub").mkdir()
        (src / "paquet").mkdir()
        for f in [*(ROOT / "scripts").glob("*.sh"), ROOT / "scripts/paquet.py"]:
            shutil.copy(f, src / "nexus/scripts")
        shutil.copy(ROOT / "tests/docker_factice.py", src / "stub/docker")
        compose = "services:\n" + "".join(f"  {s}:\n    image: nexus-mega-store/{s}:@V@\n" for s in ("frontend", "backend", "docker-agent"))
        (src / "nexus/docker-compose.yml").write_text(compose.replace("@V@", "1.2.2"), newline="\n")
        (src / "nexus/.env").write_text("NEXUS_UID=0\nNEXUS_GID=0\nNEXUS_BIND_IP=127.0.0.1\nNEXUS_PORT=1\n", newline="\n")
        (src / "stub/curl").write_text("#!/bin/sh\nexit 0\n", newline="\n")
        (src / "stub/df").write_text('#!/bin/sh\necho h\nif [ -f "$STUB/panne-disque" ]; then echo "x 1 1 1000 99% /"; else echo "x 1 1 99999999 1% /"; fi\n', newline="\n")
        ids = {s: f"sha256:{s}-111" for s in ("frontend", "backend", "docker-agent")}
        (src / "stub/docker.json").write_text(json.dumps({"marche": True, "conteneurs": ids, "tags": {f"nexus-mega-store/{s}:1.2.2": i for s, i in ids.items()}, "versions": {i: "1.2.2" for i in ids.values()}}))
        with zipfile.ZipFile(src / "paquet/programme.zip", "w") as z:
            z.writestr("nexus-mega-store/docker-compose.yml", compose.replace("@V@", "1.2.3"))
            z.writestr("nexus-mega-store/backend/nexus/__init__.py", '__version__ = "1.2.3"\n')
            z.writestr("nexus-mega-store/nouveau/dossier/f.txt", "neuf")
            for f in src.glob("nexus/scripts/*"):
                z.writestr(f"nexus-mega-store/scripts/{f.name}", f.read_bytes())
        tar = shutil.make_archive(str(tmp / "colis"), "tar", src)
        r = linux(f"mkdir {self.d} && cd {self.d} && tar -xf - && chmod 755 stub/* && printf x | gzip > paquet/images.tar.gz && cd paquet && sha256sum programme.zip images.tar.gz > SHA256SUMS && cd ../nexus && mkdir -p data/nexus data/agent "
                  "&& python3 -c \"import sqlite3; c=sqlite3.connect('data/nexus/nexus.db'); c.execute('create table temoin(x)'); c.execute('insert into temoin values(42)'); c.execute('pragma user_version=6'); c.commit()\"", Path(tar).read_bytes())
        assert r.returncode == 0, r.out

    def sh(self, script):
        return linux(f"cd {self.d}/nexus && export STUB={self.d}/stub PATH={self.d}/stub:$PATH && {script}")

    def maj(self, *pannes, args="--paquet=../paquet --oui"):
        self.sh("rm -f ../stub/panne-*; " + "; ".join(f"touch ../stub/panne-{p}" for p in pannes) or "true")
        return self.sh(f"sh scripts/update.sh {args}")

    @property
    def etat(self):
        return dict(x.split("=", 1) for x in self.sh("cat data/maj/etat").out.splitlines())["ETAT"]

    @property
    def etats(self):
        return [x.split()[1] for x in self.sh("cat data/maj/journal").out.splitlines()]

    def service(self):
        """(version qui répond, schéma, donnée témoin, version du programme)"""
        r = self.sh("docker exec nexus-frontend; python3 -c \"import sqlite3; c=sqlite3.connect('data/nexus/nexus.db'); print(c.execute('pragma user_version').fetchone()[0], c.execute('select x from temoin').fetchone()[0])\"; grep -o 'backend:[0-9].*' docker-compose.yml").out.splitlines()
        return json.loads(r[0])["version"], *map(int, r[1].split()), r[2].split(":")[1]


AVANT, APRES = ("1.2.2", 6, 42, "1.2.2"), ("1.2.3", 7, 42, "1.2.3")


@pytest.fixture
def b(tmp_path):
    x = Boite(tmp_path)
    yield x
    linux(f"rm -rf {x.d}")


def test_mise_a_jour_reussie_et_etats_dans_l_ordre(b):
    r = b.maj()
    assert r.returncode == 0 and "MISE À JOUR RÉUSSIE" in r.out, r.out
    assert b.etats == ["PRECHECK", "BACKUP_STARTED", "BACKUP_VERIFIED", "UPDATE_STARTED", "MIGRATION_STARTED", "HEALTHCHECK", "UPDATE_SUCCESS"]
    assert b.service() == APRES and b.sh("cat nouveau/dossier/f.txt").out == "neuf"
    again = b.maj()
    assert again.returncode != 0 and "déjà installée" in again.out and b.service() == APRES


@pytest.mark.parametrize("casse", ["echo x >> ../paquet/images.tar.gz", "echo x >> ../paquet/programme.zip", "printf pas-une-archive > ../paquet/images.tar.gz; cd ../paquet; sha256sum programme.zip images.tar.gz > SHA256SUMS",
                                   "sed -i /images/d ../paquet/SHA256SUMS"])
def test_1_paquet_abime_refuse_avant_toute_modification(b, casse):
    b.sh(casse)
    r = b.maj()
    assert r.returncode != 0 and "Rien n'a été modifié" in r.out and b.etat == "CANCELLED" and b.service() == AVANT
    # b.service() lit aussi la version : « compose version » et la lecture de la version en service ne changent rien ; tout le reste modifierait Docker.
    assert set(b.sh("cat ../stub/calls").out.split("\n")) <= {"info", "compose version", ""} | {x for x in b.sh("cat ../stub/calls").out.split("\n") if x.startswith("exec nexus-frontend")}


@pytest.mark.parametrize("panne", ["images", "image-absente", "migration", "sante"])
def test_2_3_4_9_echec_de_la_nouvelle_version_et_retour_verifie(b, panne):
    """Image Docker absente ou illisible, conversion de la base interrompue, version incompatible, test de santé raté."""
    r = b.maj(panne)
    assert r.returncode == 1 and "retour à la version 1.2.2 vérifié" in r.out and "RÉUSSIE" not in r.out, r.out
    assert b.etats[-2:] == ["ROLLBACK_STARTED", "ROLLBACK_VERIFIED"] and b.service() == AVANT


def test_5_disque_plein(b):
    r = b.maj("disque")
    assert r.returncode != 0 and "3 Go" in r.out and b.etat == "CANCELLED" and b.service() == AVANT


def test_6_processus_tue_puis_reprise(b):
    b.sh("sed -i 's/^exec 9>/echo $$ > \"$W\\/pid\"; exec 9>/' scripts/update.sh")
    b.maj("tue")
    assert b.etat == "MIGRATION_STARTED", "l'arrêt brutal laisse un état inachevé, pas une réussite"
    r = b.maj()
    assert r.returncode != 0 and "--reprendre" in r.out, "une nouvelle mise à jour est refusée tant que l'ancienne est inachevée"
    r = b.maj(args="--reprendre")
    assert r.returncode == 1 and "vérifié" in r.out and b.etat == "ROLLBACK_VERIFIED" and b.service() == AVANT, r.out
    assert "Rien à reprendre" in b.maj(args="--reprendre").out


@pytest.mark.parametrize("pannes", [("sante", "ancienne-image"), ("sante-apres",)])
def test_7_retour_impossible_annonce_comme_un_echec(b, pannes):
    r = b.maj(*pannes)
    assert r.returncode == 2 and "RETOUR ARRIÈRE ÉCHOUÉ" in r.out and "vérifié." not in r.out.split("ROLLBACK_STARTED")[1] and "RÉUSSIE" not in r.out, r.out
    assert b.etats[-2:] == ["ROLLBACK_FAILED", "RECOVERY_REQUIRED"]
    r = b.maj(args="--reprendre")  # la panne est réparée
    assert b.etat == "ROLLBACK_VERIFIED" and b.service() == AVANT, r.out


def test_8_sauvegarde_endommagee(b):
    b.maj("sante", "ancienne-image")
    b.sh("echo x >> $(sed -n s/^SAUVEGARDE=//p data/maj/etat)/nexus.db")
    r = b.maj(args="--reprendre")
    assert r.returncode == 2 and "altérée" in r.out and b.etat == "RECOVERY_REQUIRED"


def test_sauvegarde_impossible_arrete_tout(b):
    r = b.maj("sauvegarde")
    assert r.returncode != 0 and "La sauvegarde a échoué" in r.out and b.etat == "CANCELLED" and b.service() == AVANT
    assert all(x.endswith(".incomplete") for x in b.sh("ls sauvegardes-nexus").out.split())


def test_10_double_lancement(b):
    r = b.sh("mkdir -p data/maj; (flock 9; sleep 5) 9>data/maj/verrou & sleep 0.5; sh scripts/update.sh --paquet=../paquet --oui")
    assert r.returncode != 0 and "déjà en cours" in r.out and b.service() == AVANT


@pytest.mark.parametrize("nom", ["nexus-mega-store/../../etc/x", "nexus-mega-store/.env", "nexus-mega-store/data/nexus/nexus.db", "nexus-mega-store/apps/x", "/etc/x"])
def test_paquet_piege(b, nom):
    b.sh(f"python3 -c \"import zipfile; z=zipfile.ZipFile('../paquet/programme.zip','a'); z.writestr('{nom}','x'); z.close()\"; cd ../paquet; sha256sum programme.zip images.tar.gz > SHA256SUMS")
    r = b.maj()
    assert r.returncode != 0 and "chemin refusé" in r.out and b.service() == AVANT


def test_restauration_ratee_remet_la_base_d_avant(b):
    d = b.sh("sh scripts/backup.sh").out.strip().splitlines()[-1]
    b.sh("python3 -c \"import sqlite3; c=sqlite3.connect('data/nexus/nexus.db'); c.execute('update temoin set x=43'); c.commit()\"; touch ../stub/panne-sante-partout")
    r = b.sh(f"sh scripts/restore.sh {d} --oui")
    b.sh("rm ../stub/panne-*")
    assert r.returncode != 0 and "RESTAURATION ÉCHOUÉE" in r.out and b.service() == ("1.2.2", 6, 43, "1.2.2")
    assert b.sh(f"sh scripts/restore.sh {d} --oui").returncode == 0 and b.service() == AVANT
