"""Réponses calculées, explication des erreurs, inventaire et laboratoire. Moteur Docker simulé."""
import json
import re
import xml.dom.minidom

import pytest
from conftest import SIMPLE, STACK, V
from nexus import explain, inventory, lab
from nexus.ai import Assistant, Links
from nexus.updates import changes
from test_security import ask, ollama


@pytest.mark.parametrize("error,logs,code", [
    ("manifest for demo/x:9 not found: manifest unknown", "", "image"), ("image introuvable dans le registre : demo/x:9. Rien n'a été créé.", "", "image"),
    ("Bind for 0.0.0.0:8080 failed: port is already allocated", "", "port"), ("Pool overlaps with other one on this address space", "", "subnet"),
    ("dial tcp: lookup registry-1.docker.io: no such host", "", "dns"), ("x s'est arrêté avec le code 1", "connect ETIMEDOUT 10.213.0.11:5432", "firewall"),
    ("x redémarre en boucle (4 redémarrages, dernier code 1)", "mkdir: cannot create directory '/data': Permission denied", "permission"), ("write /var/lib: no space left on device", "", "disk"),
    ("x s'est arrêté avec le code 137 (mémoire insuffisante)", "", "memory"), ("x s'est arrêté avec le code 1", "Error: connect ECONNREFUSED 10.213.0.11:5432", "dependency"),
    ("x redémarre en boucle (3 redémarrages, dernier code 0)", "bonjour", "restart-loop"), ("x n'est pas prêt après 90 s", "", "dependency"), ("unhealthy", "", "health"),
    ("opération interrompue par l'arrêt de NEXUS", "", "interrupted"), ("autorisation sensible non accordée", "", "policy"), ("toomanyrequests: You have reached your pull rate limit", "", "rate-limit"),
    ("x s'est arrêté avec le code 1", "FATAL: password authentication failed for user", "credentials"), ("zzz", "", "unknown")])
def test_chaque_erreur_a_une_explication(error, logs, code):
    x = explain.explain(error, logs)
    assert x["code"] == code and x["title"] and x["why"] and x["fixes"]


def test_echec_d_installation_explique(env):
    tid = env.load("Web Demo", SIMPLE)

    def gone(image):
        from nexus.registry import NotFound
        raise NotFound(f"image introuvable dans le registre : {image}")
    env.s.installer.lookup = gone
    t = env.install(tid, "web")
    assert t["status"] == "failed" and env.c.get(f"/api/tasks/{t['id']}").json()["diagnosis"]["code"] == "image"
    assert not [c for c in env.docker.calls if c[0] == "POST" and "create" in c[1]]  # rien n'a été créé


def local(env):
    """Aucun test ne contacte un vrai Ollama du réseau local."""
    env.s.ai = Assistant(env.cfg, env.s.db, env.s.catalog, env.s.agent, ollama(models=())[0])


def facts(env, q, **k):
    return next((e for e in ask(env, q, **k) if e["type"] == "facts"), None)


def test_reponses_sans_modele(env):
    local(env)
    env.load("Flowise", SIMPLE)
    env.load("Nextcloud", STACK)
    env.load("Seafile", SIMPLE.replace("demo/web", "demo/sea"))
    env.s.db.run("UPDATE apps SET category='cloud',min_memory=536870912 WHERE id='nextcloud'")
    env.s.db.run("UPDATE apps SET category='cloud',min_memory=134217728,license='AGPL-3.0' WHERE id='seafile'")
    env.s.db.run("UPDATE apps_fts SET tags='files storage' WHERE id IN('nextcloud','seafile')")
    r = facts(env, "Propose une alternative plus légère à Nextcloud")
    assert "[seafile]" in r["answer"] and "128 Mio demandés" in r["answer"]
    r = facts(env, "compare Nextcloud et Seafile")
    assert "La plus légère d'après ces chiffres : [seafile]" in r["answer"]
    env.c.patch("/api/settings", json={"ollama_url": "http://192.168.1.50:11434"})
    r = facts(env, "Prépare Flowise avec mon Ollama existant")
    a = r["actions"][0]
    assert a["preset"]["internet_ports"] == [11434] and a["to"].startswith("/store/flowise/install/") and "http://192.168.1.50:11434" in r["answer"]
    assert "[nextcloud]" in facts(env, "Quelles applications fonctionnent avec 1 Go de RAM ?")["answer"]
    assert "[nextcloud]" not in facts(env, "Quelles applications fonctionnent avec 200 Mo de RAM ?")["answer"]
    assert facts(env, "documentation de Flowise")["intent"] == "documentation"
    assert facts(env, "quelles applications sont abandonnées ?")["intent"] == "abandon"
    assert facts(env, "bonjour") is None
    assert not [c for c in env.docker.calls if c[0] in ("POST", "DELETE")]  # aucune réponse n'agit


def test_diagnostic_et_entretien(env):
    env.install(env.load("Web Demo", SIMPLE), "web")
    assert "aucune sauvegarde" in facts(env, "que dois-je faire pour l'entretien ?")["answer"]
    assert "Web Demo" in facts(env, "explique le réseau de mes applications")["answer"]
    r = facts(env, "pourquoi Web Demo ne démarre pas ?")
    assert "fonctionne" in r["answer"]
    v = env.as_role("viewer")
    ev = [json.loads(x[6:]) for x in v.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "pourquoi Web Demo ne démarre pas ?"}]}).text.splitlines() if x.startswith("data: ")]
    assert "Indice relevé" not in json.dumps(ev, ensure_ascii=False)


def test_inventaire(env):
    env.install(env.load("Pile", STACK), "pile")
    env.docker.add_external("=cmd()")
    j = env.c.get("/api/inventory").json()
    assert {"nexus-pile-app", "nexus-pile-db"} <= {c["name"] for c in j["containers"]} and j["flows"][0]["port"] == 5432
    assert any("ugreen-diagnostic" in m for m in j["missing"])
    c = env.c.get("/api/inventory?format=csv")
    assert c.text.startswith("\ufefftype;nom") and "\n=cmd" not in c.text and ";=cmd" not in c.text
    s = env.c.get("/api/inventory?format=svg")
    xml.dom.minidom.parseString(s.content)
    assert "nexus-pile-db" in s.text and ">5432<" in s.text and "sandbox" in s.headers["content-security-policy"]
    assert env.c.get("/api/inventory?format=exe").status_code == 422
    assert env.as_role("viewer").get("/api/inventory").status_code == 403


def test_integrations_sans_secret(env):
    env.install(env.load("Web Demo", SIMPLE), "web")
    before = len([c for c in env.docker.calls if c[0] in ("POST", "DELETE")])
    kinds = [k["id"] for k in env.c.get("/api/integrations").json()]
    assert len(kinds) == 8
    for k in kinds:
        r = env.c.get(f"/api/integrations/{k}").json()
        assert r["file"] and r["content"] and r["note"] and V["APP_PASSWORD"] not in r["content"], k
    n = json.loads(env.c.get("/api/integrations/n8n").json()["content"])
    assert n["active"] is False and len(n["nodes"]) == 2
    assert "funnel »" in env.c.get("/api/integrations/tailscale").json()["content"] and not re.search(r"^tailscale funnel", env.c.get("/api/integrations/tailscale").json()["content"], re.M)
    assert len([c for c in env.docker.calls if c[0] in ("POST", "DELETE")]) == before
    assert env.c.get("/api/integrations/zzz").status_code == 404


def test_laboratoire(env, tmp_path):
    env.load("Web Demo", SIMPLE)
    a = env.c.get("/api/catalog/apps/web-demo").json()
    run = {"date": "2026-12-29T15:00:00+01:00", "nom": "Web Demo", "app": "web-demo", "categorie": "ai", "source": "x", "hash": a["templates"][0]["hash"], "hote": "Debian", "niveaux": {f"L{i}": "ok" for i in range(1, 7)}, "etat": "réussi", "erreur": "", "niveau": 6, "memoire": 50 << 20}
    f = tmp_path / "lab.jsonl"
    f.write_text(json.dumps(run) + "\n" + json.dumps({**run, "nom": "Autre", "app": None, "hash": "", "niveaux": {}, "niveau": 0, "etat": "écarté"}) + "\n", encoding="utf-8")
    assert lab.load(env.s.db, env.s.catalog, f) == 2 and lab.load(env.s.db, env.s.catalog, f) == 0
    d = env.c.get("/api/lab").json()
    assert d["reached"][6] == 1 and d["reached"][8] == 0 and d["runs"] == 2
    a = env.c.get("/api/catalog/apps/web-demo").json()
    assert a["state"] == "verified" and "ugreen-verified" not in [b["id"] for b in a["badges"]] and a["lab"][0]["level"] == 6


def test_differences_entre_versions(env):
    env.load("Web Demo", SIMPLE)
    a = env.s.catalog.template(env.s.db.val("SELECT id FROM templates"))[0]
    b = a.model_copy(deep=True)
    b.services[0].environment["NOUVEAU"] = "1"
    b.version, a.version = "2.0", "1.0"
    assert changes(a, b) == ["Version 1.0 → 2.0", "web : variables ajoutés : NOUVEAU"]


def test_mise_a_jour_simulee_critique_et_retour(env):
    i = env.install(env.load("Web Demo", SIMPLE), "web")["result"]["install"]
    env.load("Web Demo", SIMPLE.replace("demo/web:1.0", "demo/web:2.0"))
    p = env.c.get(f"/api/installs/{i}/update-plan").json()
    assert p["available"] and p["ok"] and p["limits"] and p["vulnerabilities"][0]["before"] is None
    env.c.patch(f"/api/installs/{i}", json={"critical": True})
    assert env.c.post(f"/api/installs/{i}/update").status_code == 422
    r = env.c.post(f"/api/installs/{i}/update", json={"confirm": i})
    assert env.wait(r.json()["task"])["status"] == "done"
    assert env.c.post(f"/api/installs/{i}/rollback", json={"confirm": "x"}).status_code == 422
    t = env.wait(env.c.post(f"/api/installs/{i}/rollback", json={"confirm": i}).json()["task"])
    assert t["status"] == "done", t["error"]
    d = env.c.get(f"/api/installs/{i}").json()
    assert "demo/web:1.0" in json.dumps(d["containers"]) and d["history"][0]["result"] == "retour arrière"


def test_inventaire_svg_echappe():
    inv = {"at": 0, "containers": [{"name": "<script>", "networks": {}, "ports": [], "state": "running"}], "flows": [], "networks": [{"name": "a&b", "containers": ["<script>"], "managed": True, "subnets": [], "driver": "bridge"}]}
    s = inventory.svg(inv)
    xml.dom.minidom.parseString(s)
    assert "<script" not in s


def test_rayons_de_l_accueil(env):
    env.load("Web Demo", SIMPLE)
    env.c.put("/api/catalog/apps/web-demo/favorite")
    r = {x["id"]: x for x in env.c.get("/api/catalog/shelves").json()}
    assert len(r) == 23 and [i["id"] for i in r["favorites"]["items"]] == ["web-demo"]
    assert r["popular"]["items"] == [] and r["certified"]["total"] == 0  # aucune étoile publiée, aucun essai : rien n'est inventé


@pytest.mark.parametrize("q", ["Quelles applications d'IA locale sont gratuites ?", "Quelles applications d'IA locale sont libres ?", "Je veux générer des images sans carte NVIDIA.", "Quelles applications fonctionnent avec 4 Go de RAM ?", "Pourquoi mon application ne démarre-t-elle pas ?"])
def test_questions_de_la_mission_toujours_calculees(env, q):
    """Chaque question type reçoit une réponse calculée, même sans IA et même si rien ne correspond."""
    a = env.s.ai.brain.answer(q)
    assert a and a["text"] and a["intent"]


def test_adresse_inventee_par_le_modele_retiree():
    f = Links("site https://memos.dev/docs vu dans le catalogue")
    out = "".join(f.feed(x) for x in ["Voir [Memos](https://mem", "os.dev/docs) et [x](https://github.com/inven", "te/x) ou http://localhost:3000. "]) + f.feed("fin https://faux.example", True)
    assert "https://memos.dev/docs" in out and "localhost:3000" in out and "invente" not in out and "faux.example" not in out and out.count("adresse retirée") == 2
