"""V1.2.1, installation en un clic depuis un magasin. Docker est simulé ici : ces tests ne prouvent pas le fonctionnement réel."""
import json
import os
import re

import pytest
import yaml
from conftest import ROOT
from nexus.app import host_allowed, learn_host
from nexus.config import Config, read_token
from nexus_agent import config as ac
from nexus_agent import host

M = ROOT / "deployment/magasins"


def sans_droits(monkeypatch):
    for f in ("fchown", "fchmod"):  # le vrai changement de propriétaire est essayé dans un conteneur
        monkeypatch.setattr(os, f, lambda *a: None, raising=False)


def test_cle_creee_une_seule_fois_et_relue(tmp_path, monkeypatch):
    f = tmp_path / "agent"
    sans_droits(monkeypatch)
    t = ac.shared_token(str(f), 1000, 1000)
    assert re.fullmatch("[0-9a-f]{64}", t) and ac.shared_token(str(f), 1000, 1000) == t == read_token(str(f), 0)
    assert read_token(str(tmp_path / "absent"), 0) == ""


def test_la_cle_de_env_passe_avant_le_fichier(tmp_path, monkeypatch):
    f = tmp_path / "agent"
    f.write_text("f" * 64)
    monkeypatch.setenv("NEXUS_TOKEN_FILE", str(f))
    monkeypatch.setenv("NEXUS_AGENT_TOKEN", "e" * 40)
    assert Config.from_env().agent_token == "e" * 40 == ac.AgentConfig.from_env().token
    monkeypatch.delenv("NEXUS_AGENT_TOKEN")
    assert Config.from_env().agent_token == "f" * 64
    f.unlink()
    f.write_text("court")
    with pytest.raises(SystemExit):
        sans_droits(monkeypatch)
        ac.AgentConfig.from_env()


def test_adresse_du_serveur(tmp_path):
    (tmp_path / "route").write_text("h\neth0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\neth0\t0001A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\ndocker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n")
    (tmp_path / "fib_trie").write_text("Local:\n     |-- 127.0.0.1\n        /32 host LOCAL\n     |-- 172.17.0.1\n        /32 host LOCAL\n     |-- 192.168.1.0\n        /24 link UNICAST\n     |-- 192.168.1.50\n        /32 host LOCAL\n     |-- 192.168.1.255\n        /32 link BROADCAST\n")
    assert host.local_ip(str(tmp_path)) == "192.168.1.50"
    (tmp_path / "fib_trie").unlink()
    assert host.local_ip(str(tmp_path)) == ""


def test_adresse_apprise_seulement_si_elle_manque():
    for bad in ("", "127.0.0.1", "0.0.0.0", "169.254.1.1", "224.0.0.1", "nas.local", "1.2.3.4; rm", None):
        c = Config()
        learn_host(c, {"host_ip": bad})
        assert c.host_ip == ""
    learn_host(c, {"host_ip": "192.168.1.50"})
    learn_host(c, {"host_ip": "192.168.1.60"})
    assert c.host_ip == "192.168.1.50"


def test_noms_locaux():
    c = Config(allowed_hosts=["*.local"])
    assert host_allowed(c, "casaos.local:13400")
    for bad in ("evil.example", "a.b.local", "local", ".local", "casaos.local.evil.example", "*.local"):
        assert not host_allowed(c, bad)
    assert not host_allowed(Config(), "casaos.local")


def test_code_dans_le_journal_seulement_si_demande(tmp_path, capsys):
    from nexus.agent import Agent
    from nexus.app import make_services
    for i, oui in enumerate((False, True)):
        c = Config(data_dir=tmp_path / str(i), agent_url="http://127.0.0.1:9", agent_token="t" * 40, host_ip="192.168.1.50", inline_catalog=True, setup_log=oui)
        make_services(c, Agent(c.agent_url, c.agent_token))
        assert ((c.data_dir / "setup-code").read_text() in capsys.readouterr().out) is oui


def test_magasins_sans_valeur_a_remplir_ni_droit_en_plus():
    ref = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    casa = yaml.safe_load((M / "casaos/docker-compose.yml").read_text(encoding="utf-8"))["services"]
    cosmos = json.loads((M / "cosmos/cosmos-compose.json").read_text(encoding="utf-8"))["services"]
    for f in ("casaos/docker-compose.yml", "cosmos/cosmos-compose.json", "runtipi/docker-compose.yml"):
        t = (M / f).read_text(encoding="utf-8")
        assert "NEXUS_AGENT_TOKEN" not in t and "REMPLACER" not in t and "ADRESSE" not in t and "${NEXUS" not in t and "privileged" not in t
    for n, s in ref.items():
        for x in (casa[n], cosmos[s["container_name"]]):
            assert x["cap_drop"] == ["ALL"] and x.get("cap_add", []) == s.get("cap_add", []) and x["security_opt"] == ["no-new-privileges:true"]
            assert ("/var/run/docker.sock" in json.dumps(x)) is (n == "docker-agent")
        assert casa[n]["read_only"] is True
    assert "ports" not in cosmos["nexus-frontend"] and casa["backend"]["user"] == cosmos["nexus-backend"]["user"] == "1000:1000"
