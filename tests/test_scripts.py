"""Scripts d'exploitation exécutés pour de vrai par sh, avec des commandes docker et ip factices."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SH = shutil.which("sh", path=os.environ["PATH"] + os.pathsep + r"C:\Program Files\Git\bin")
pytestmark = pytest.mark.skipif(not SH, reason="sh absent")

DOCKER = r'''#!/bin/sh
echo "$*" >> "$STUB/calls"
case "$*" in
  "network ls -q") echo net1 ;;
  "version --format"*) cat "$STUB/docker-version" 2>/dev/null || echo 29.6.2 ;;
  "compose version --short") echo v2.40.1 ;;
  "network inspect"*) cat "$STUB/subnets" ;;
  "ps -a --format"*) cat "$STUB/ports" ;;
  "ps -aq --filter name="*) cat "$STUB/names" ;;
  "compose build") [ ! -f "$STUB/fail-build" ] ;;
  "inspect -f {{.State.Health.Status}}"*) echo healthy ;;
  "inspect -f {{range .Mounts}}"*) echo /data ;;
  "inspect -f {{.Config.User}}"*) echo 1000:1000 ;;
  "inspect -f {{.Image}}"*) echo sha256:ancienne ;;
  "exec nexus-backend python -c import urllib"*) echo 401 ;;
  "exec nexus-backend python -c"*) cp data/nexus/nexus.db "data/nexus/$(echo "$*" | grep -o "export-nexus[^']*db" | head -1)" ;;
  "compose config --images"*) printf 'nexus-mega-store/frontend:1.0.0\nnexus-mega-store/backend:1.0.0\nnexus-mega-store/docker-agent:1.0.0\n' ;;
esac
'''


@pytest.fixture
def box(tmp_path):
    root, stub = tmp_path / "nexus", tmp_path / "stub"
    (root / "scripts").mkdir(parents=True)
    stub.mkdir()
    for f in (ROOT / "scripts").glob("*.sh"):
        shutil.copy(f, root / "scripts")
    shutil.copy(ROOT / ".env.example", root)
    for name, body in {"docker": DOCKER, "curl": "#!/bin/sh\nexit 0\n", "uname": "#!/bin/sh\necho x86_64\n", "sudo": "#!/bin/sh\nexit 9\n",
                       "ip": '#!/bin/sh\ncase "$*" in *get*) echo "192.0.2.1 via 192.168.1.1 dev eth0 src 192.168.1.50 uid 0" ;; *) echo "192.168.1.0/24 dev eth0" ;; esac\n',
                       "df": "#!/bin/sh\necho h\necho 'x 1 1 99999999 1% /'\n", "id": "#!/bin/sh\necho 1000\n"}.items():
        (stub / name).write_text(body, newline="\n")
        (stub / name).chmod(0o755)
    for name in ("subnets", "ports", "names", "calls"):
        (stub / name).write_text("172.17.0.0/16 \n" if name == "subnets" else "")

    def run(script, *args, stdin=""):
        env = {**os.environ, "STUB": stub.as_posix(), "PATH": str(stub) + os.pathsep + str(Path(SH).parent) + os.pathsep + str(Path(SH).parent.parent / "usr/bin") + os.pathsep + os.environ["PATH"]}
        r = subprocess.run([SH, "-c", f'export PATH="$(cd "$STUB" && pwd):$PATH"; sh scripts/{script} "$@"', "x", *args], cwd=root, env=env, input=stdin.encode(), capture_output=True, timeout=60)
        r.stdout, r.stderr = r.stdout.decode(), r.stderr.decode()
        r.calls = (stub / "calls").read_text()
        return r
    run.root, run.stub = root, stub
    return run


def test_installation_cree_les_reglages_sans_afficher_le_jeton(box):
    r = box("install.sh", "--oui")
    assert r.returncode == 0, r.stdout + r.stderr
    env = dict(x.split("=", 1) for x in (box.root / ".env").read_text(encoding="utf-8").splitlines() if x and x[0] != "#")
    assert re.fullmatch("[0-9a-f]{64}", env["NEXUS_AGENT_TOKEN"]) and env["NEXUS_BIND_IP"] == "192.168.1.50" and env["NEXUS_UID"] == "1000"
    assert env["NEXUS_AGENT_TOKEN"] not in r.stdout + r.stderr
    assert "compose up -d" in r.calls
    # relancer ne change pas le jeton
    box("install.sh", "--oui")
    assert env["NEXUS_AGENT_TOKEN"] in (box.root / ".env").read_text(encoding="utf-8")


def test_installation_avec_images_fournies(box):
    assert "introuvable" in box("install.sh", "--oui", "--images=absent.tar.gz").stderr and not (box.root / ".env").exists()
    (box.root / "images.tar.gz").write_bytes(b"x")
    r = box("install.sh", "--oui", "--images=images.tar.gz")
    assert r.returncode == 0 and "load -i images.tar.gz" in r.calls and "up -d --no-build" in r.calls and "compose build" not in r.calls


def test_verification_seule_et_refus_ne_modifient_rien(box):
    for args, stdin in ((["--verifier"], ""), ([], "non\n"), ([], "")):
        r = box("install.sh", *args, stdin=stdin)
        assert r.returncode == 0 and not (box.root / ".env").exists() and "compose build" not in r.calls


@pytest.mark.parametrize("subnet,bad", [("10.213.44.0/24", True), ("10.0.0.0/8", True), ("10.212.250.8/29", True), ("10.212.0.0/17", False), ("10.214.0.0/16", False)])
def test_chevauchement_de_reseau(box, subnet, bad):
    (box.stub / "subnets").write_text(f"172.17.0.0/16 \n{subnet} \n")
    r = box("install.sh", "--verifier")
    assert (r.returncode != 0) == bad, r.stdout + r.stderr
    assert not bad or "sous-réseaux en conflit" in r.stderr


def test_port_et_nom_deja_pris(box):
    (box.stub / "ports").write_text("autre 0.0.0.0:13400->80/tcp\n")
    assert "13400" in box("install.sh", "--verifier").stderr
    (box.stub / "ports").write_text("")
    (box.stub / "names").write_text("abc\n")
    assert "n'appartient pas" in box("install.sh", "--verifier").stderr


def installed(box):
    assert box("install.sh", "--oui").returncode == 0
    (box.root / "data/nexus/nexus.db").write_bytes(b"base-1")


def test_sauvegarde_restauration_et_alteration(box):
    installed(box)
    r = box("backup.sh")
    assert r.returncode == 0, r.stderr
    d = next((box.root / "sauvegardes-nexus").iterdir())
    assert {f.name for f in d.iterdir()} == {"nexus.db", "env", "SHA256SUMS", "programme.tar.gz", "images"}
    (box.root / "data/nexus/nexus.db").write_bytes(b"base-2")
    rel = d.relative_to(box.root).as_posix()
    assert box("restore.sh", rel, "--oui").returncode == 0
    assert (box.root / "data/nexus/nexus.db").read_bytes() == b"base-1"
    assert [f.read_bytes() for f in (box.root / "data/nexus").glob("nexus-avant-restauration-*")] == [b"base-2"]
    (d / "nexus.db").write_bytes(b"piratee")
    r = box("restore.sh", rel, "--oui")
    assert r.returncode != 0 and "altérée" in r.stderr
    assert (box.root / "data/nexus/nexus.db").read_bytes() == b"base-1"


def test_desinstallation_ne_supprime_aucune_donnee(box):
    installed(box)
    assert "compose down" not in box("uninstall.sh", stdin="non\n").calls
    r = box("uninstall.sh", stdin="oui\n")
    assert r.returncode == 0 and "compose down\n" in r.calls
    assert not re.search(r"down .*(-v|--volumes)|volume rm|volume prune", r.calls)
    assert (box.root / "data/nexus/nexus.db").exists()


def test_diagnostic_masque_le_jeton(box):
    installed(box)
    tok = re.search("NEXUS_AGENT_TOKEN=(.+)", (box.root / ".env").read_text(encoding="utf-8"))[1]
    r = box("diagnostic.sh")
    assert r.returncode == 0 and tok not in r.stdout


def test_rapport_ugreen_accepte_par_nexus(box, env):
    (box.stub / "id").write_text("#!/bin/sh\necho 0\n", newline="\n")
    (box.stub / "iptables").write_text('#!/bin/sh\necho "$*" >> "$STUB/iptables-calls"\ncase "$*" in *UG_FORWARD*) printf -- "-N UG_FORWARD\\n-A UG_FORWARD -s 172.17.0.0/16 -m comment --comment \\"a b\\" -j ACCEPT\\n" ;; *) printf -- "-P FORWARD DROP\\n-A FORWARD -j UG_FORWARD\\n" ;; esac\n', newline="\n")
    (box.stub / "iptables").chmod(0o755)
    r = box("ugreen-diagnostic.sh")
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["forward_policy"] == "DROP" and d["ug_forward"] == ['-A UG_FORWARD -s 172.17.0.0/16 -m comment --comment "a b" -j ACCEPT']
    assert env.c.post("/api/docker/networks/firewall", json={"report": r.stdout}).status_code == 200
    assert not re.search(r"-[AIDFPX] ", (box.stub / "iptables-calls").read_text())


def test_compose_de_deploiement_durci():
    d = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    s = d["services"]
    for n, x in s.items():
        assert x["read_only"] and x["cap_drop"] == ["ALL"] and "no-new-privileges:true" in x["security_opt"] and x["mem_limit"], n
        assert not x.get("privileged") and x.get("network_mode") is None
        assert ("docker.sock" in str(x.get("volumes"))) == (n == "docker-agent")
        assert bool(x.get("ports")) == (n == "frontend")
    assert d["networks"]["agent"]["internal"] and s["docker-agent"]["networks"] == ["agent"] and "agent" not in s["frontend"]["networks"]
    for f in ROOT.glob("*/Dockerfile"):
        for line in f.read_text(encoding="utf-8").splitlines():
            assert not line.startswith("FROM") or "@sha256:" in line, f"{f}: image non figée"


def test_docker_trop_ancien_refuse(box):
    (box.stub / "docker-version").write_text("20.10.5\n")
    r = box("install.sh", "--verifier")
    assert r.returncode == 1 and "Docker 24" in r.stderr


def test_installation_guidee(box):
    r = box("install.sh", "--guide", "--oui", stdin="14500\n/srv/apps\n/srv/copies\n")
    env = dict(x.split("=", 1) for x in (box.root / ".env").read_text(encoding="utf-8").splitlines() if x and x[0] != "#")
    assert (env["NEXUS_PORT"], env["NEXUS_APPS_ROOT"], env["NEXUS_COPIES_DIR"]) == ("14500", "/srv/apps", "/srv/copies"), r.stdout + r.stderr
    r = box("install.sh", "--guide", "--oui")
    assert r.returncode == 1 and "déjà réglé" in r.stdout + r.stderr


@pytest.mark.parametrize("reponses", ["abc\n\n\n", "\nrelatif\n\n"])
def test_installation_guidee_refuse(box, reponses):
    r = box("install.sh", "--guide", "--oui", stdin=reponses)
    assert r.returncode == 1 and not (box.root / ".env").exists() and "compose build" not in r.calls and "compose up" not in r.calls


def test_installation_guidee_en_root(box):
    (box.stub / "id").write_text("#!/bin/sh\necho 0\n", newline="\n")
    (box.stub / "chown").write_text("#!/bin/sh\nexit 0\n", newline="\n")
    (box.stub / "chown").chmod(0o755)
    r = box("install.sh", "--guide", "--oui", stdin="\n\n\n")
    env = (box.root / ".env").read_text(encoding="utf-8")
    assert r.returncode == 0 and "NEXUS_UID=1000\n" in env and "NEXUS_GID=1000\n" in env, r.stdout + r.stderr
