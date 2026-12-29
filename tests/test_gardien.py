"""Gardien du pare-feu : calcul des règles."""
import importlib.util
from pathlib import Path

import pytest

F = Path(__file__).parent.parent / "deployment/gardien/nexus_gardien.py"
sp = importlib.util.spec_from_file_location("gardien", F)
g = importlib.util.module_from_spec(sp)
sp.loader.exec_module(g)
CONF = {"pool": "10.213.0.0/16", "edge": "10.212.250.0/28", "agent": "10.212.250.16/28"}
A, B, X = "a" * 64, "b" * 64, "c" * 64


def cont(cid, name, ip, inst="app", net="nexus-app", **lb):
    return {"Id": cid, "Name": "/" + name, "Config": {"Labels": {"com.nexus.managed": "true", "com.nexus.instance": inst, **lb}}, "NetworkSettings": {"Networks": {net: {"IPAddress": ip}}}}


BASE = {A: cont(A, "web", "10.213.0.10"), B: cont(B, "db", "10.213.0.11")}


def plan(flows=(), egress=(), inst="app"):
    return {"format": "nexus-firewall-plan-1", "seq": 1, "apps": [{"instance": inst, "flows": list(flows), "egress": list(egress)}]}


FLOW = {"from": A, "to": B, "from_service": "web", "to_service": "db", "protocol": "tcp", "port": 5432}


def rules(p, c=BASE):
    return g.app_rules(p, c, CONF, "eth0", "192.168.1.0/24")


def test_regle_ciblee():
    r, refused = rules(plan([FLOW, FLOW], [{"from": A, "service": "web", "protocol": "tcp", "port": 443}]))
    assert not refused and [" ".join(x) for x in r] == [
        "-s 10.213.0.10/32 -d 10.213.0.11/32 -p tcp -m tcp --dport 5432 -m conntrack --ctstate NEW,ESTABLISHED -m comment --comment NEXUS-MEGA-STORE:app:app:web-db -j ACCEPT",
        "-s 10.213.0.10/32 ! -d 192.168.1.0/24 -o eth0 -p tcp -m tcp --dport 443 -m conntrack --ctstate NEW,ESTABLISHED -m comment --comment NEXUS-MEGA-STORE:internet:app:web -j RETURN"]


@pytest.mark.parametrize("flow,conts", [
    ({**FLOW, "to": X}, BASE), ({**FLOW, "to": "nextcloud"}, BASE), ({**FLOW, "port": 0}, BASE), ({**FLOW, "port": "22 -j ACCEPT"}, BASE), ({**FLOW, "port": True}, BASE), ({**FLOW, "protocol": "all"}, BASE),
    (FLOW, {**BASE, B: cont(B, "autre", "10.213.0.11", inst="autre")}), (FLOW, {**BASE, B: cont(B, "nextcloud", "172.20.0.4")}), (FLOW, {**BASE, B: cont(B, "db", "10.213.9.9", net="nexus-autre")}),
    (FLOW, {**BASE, B: cont(B, "agent", "10.213.0.11", **{"com.nexus.core": "true"})}), (FLOW, {**BASE, B: {**BASE[B], "Config": {"Labels": {}}}})])
def test_demande_suspecte_refusee(flow, conts):
    """Le gardien ne fait pas confiance à NEXUS : même une demande falsifiée n'ouvre rien d'autre."""
    r, refused = rules(plan([flow]), conts)
    assert r == [] and len(refused) == 1


def test_noms_neutralises():
    r, _ = rules(plan([{**FLOW, "from_service": 'x" -j ACCEPT; id'}]))
    assert r[0][r[0].index("--comment") + 1] == "NEXUS-MEGA-STORE:app:app:x__-j_ACCEPT__id-db"


EXT = ("-s", "172.20.0.8/32", "-p", "tcp", "-m", "tcp", "--dport", "9444", "-m", "comment", "--comment", "NEXUS-COSMOS-HTTPS", "-j", "RETURN")
DROP = ("-j", "DROP")


def test_seules_les_regles_de_nexus_sont_touchees():
    want, _ = rules(plan([FLOW]))
    old = g.rule("10.213.7.2/32", "10.213.7.3/32", "", "tcp", 1, "app:x:a-b", "ACCEPT")
    assert g.diff([EXT, DROP], want) == ([], want)
    assert g.diff([want[0], EXT, DROP], want) == ([], [])
    assert g.diff([want[0], want[0], EXT, DROP], want) == ([want[0]], [])   # doublon
    assert g.diff([want[0], old, EXT, DROP], want) == ([old], [])           # obsolète
    assert g.diff([EXT, DROP, want[0]], want) == ([want[0]], want)          # après le refus général : sans effet
    assert g.diff([want[0], EXT, DROP], [], lambda r: True) == ([], [])     # demande illisible : rien n'est retiré


def test_serveur_des_copies():
    r = g.core_rules({**CONF, "copies": "192.168.1.20:22"}, "eth0")
    assert len(r) == 4 and r[3][:8] == ("-s", CONF["edge"], "-d", "192.168.1.20/32", "-o", "eth0", "-p", "tcp") and "22" in r[3] and r[3][-1] == "RETURN"
    assert len(g.core_rules({**CONF, "copies": ""}, "eth0")) == 3
    for bad in ("192.168.1.0/24:22", "192.168.1.20", "192.168.1.20:0", "192.168.1.20:99999", "127.0.0.1:22", "0.0.0.0:22", "nas.local:22", "192.168.1.20:22 -j ACCEPT"):
        with pytest.raises(ValueError):
            g.target({"copies": bad})


def test_lecture_de_iptables():
    text = '-N UG_FORWARD\n-A UG_FORWARD -s 10.212.250.0/28 -d 10.212.250.0/28 -p tcp -m tcp --dport 8000 -m conntrack --ctstate NEW,ESTABLISHED -m comment --comment "NEXUS-MEGA-STORE:interface-backend" -j ACCEPT\n-A UG_FORWARD -s 1.2.3.4/32 -m comment --comment "NEXUS WATCHDOG" -j RETURN\n-A UG_FORWARD -j DROP\n'
    p = g.parse(text)
    assert p[0] == g.core_rules(CONF, "eth0")[0] and [g.ours(r) for r in p] == [True, False, False]


def test_adresse_fixe_avant_le_demarrage():
    import ipaddress
    c = {"NetworkSettings": {"Networks": {"n": {"IPAddress": "", "IPAMConfig": {"IPv4Address": "10.213.0.10"}}, "bridge": {"IPAddress": "172.17.0.2"}}}}
    assert g.address(c, ipaddress.ip_network(CONF["pool"])) == {"n": "10.213.0.10"}


def test_conflits_et_reinitialisation():
    want, _ = rules(plan([FLOW]))
    nets = list(CONF.values())
    cut = ("-s", "10.213.0.0/16", "-j", "DROP")
    assert g.conflicts([cut, want[0], EXT, DROP], nets) == ["-s 10.213.0.0/16 -j DROP"]
    assert g.conflicts([want[0], cut, EXT, DROP], nets) == []  # placée après : sans effet sur NEXUS
    assert g.conflicts([("-s", "172.20.0.0/16", "-j", "DROP"), ("!", "-s", "10.213.0.0/16", "-j", "DROP"), want[0], DROP], nets) == []
    assert g.was_reset({"rules": ["x"]}, [EXT, DROP]) and g.was_reset({"had": 3, "rules": []}, [DROP])
    assert not g.was_reset({"rules": ["x"]}, [want[0], DROP]) and not g.was_reset({}, [DROP]) and not g.was_reset({"had": 0, "rules": []}, [])
    b = [{"name": "autre", "subnets": ["10.213.4.0/24", "fd00::/64"]}, {"name": "nexus-app", "subnets": ["10.213.0.0/28"]}, {"name": "bridge", "subnets": ["172.17.0.0/16"]}]
    assert g.overlaps(b, CONF) == ["autre (10.213.4.0/24)"]


def test_diagnostic_en_clair():
    base = {"version": "x", "chain": True, "rules": ["r"], "foreign": 4, "forward_policy": "DROP", "interface": "eth0", "missing": 1, "obsolete": 0, "reset": True, "resets": 1, "ipv6": {"chain": True, "networks": []}, "conflicts": [], "overlaps": [], "refused": [], "message": ""}
    t = "\n".join(g.explain(base))
    assert "4 règle(s) d'autres services" in t and "ont disparu" in t and "Aucun conflit" in t
    assert "Conflit" in "\n".join(g.explain({**base, "conflicts": ["-j DROP"]})) and len(g.explain({"version": "x", "chain": False, "message": "m"})) == 3
