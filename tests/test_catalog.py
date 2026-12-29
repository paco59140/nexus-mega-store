"""Adaptateurs, interpolation, déduplication, recherche."""
import json

import pytest
from nexus import interp
from nexus.catalog import dedupe
from nexus.catalog.adapters import REGISTRY, SourceTree
from nexus.catalog.categories import classify
from nexus.compose import ComposeError, Context, build, load_yaml
from nexus.security import analyse, state

FORMATS = ["runtipi", "casaos", "umbrel", "cosmos", "portainer", "dockstarter", "dokploy", "coolify", "caprover", "onepanel", "compose", "nexus", "linuxserver"]


def parse(tree, fmt):
    return {m.key: m for _, m, _err in REGISTRY[fmt].run(tree(fmt)) if m}


@pytest.mark.parametrize("fmt", FORMATS)
def test_adapter_reads_representative_example(fixture_tree, fmt):
    rows = list(REGISTRY[fmt].run(fixture_tree(fmt)))
    assert rows and not [e for _, _, e in rows if e]
    m = next(m for _, m, _ in rows if m.key.replace("-", "") == "notesdemo")
    assert m.name.replace(" ", "").replace("-", "").lower() == "notesdemo" and not m.missing, m.missing
    main = next(s for s in m.services if s.name == m.web.service)
    assert main.image.startswith(("exemple/notes-demo", "lscr.io/linuxserver/notes-demo")) and m.web.port == 3000
    assert any(p.container == 3000 for p in main.ports)


def test_every_registered_format_is_tested():
    assert {*FORMATS, "unraid", "awesome", "truenas"} == set(REGISTRY)


def test_unraid(fixture_tree):
    rows = {e: m for e, m, err in REGISTRY["unraid"].run(fixture_tree("unraid")) if not err}
    assert len(rows) == 4 and not REGISTRY["unraid"]._cache[1]
    m = rows["exemple/notes-demo.xml"]
    s = m.services[0]
    assert not m.missing and m.web.port == 3000 and m.web.path == "/accueil" and m.pulls == 1200 and m.released == "2025-12-17"
    assert [(x.kind, x.target, x.user_path, x.read_only) for x in s.mounts] == [("app", "/data", "", False), ("app", "/documents", "/mnt/user/documents", True)]
    v = {x.name: x for x in m.variables}
    assert v["ADMIN_PASSWORD"].type == "password" and v["ADMIN_PASSWORD"].required and "FACULTATIF" not in v and s.environment["PUID"] == "${NEXUS_UID}" and s.shm_size == 64 << 20
    assert any("plusieurs modèles" in x for x in rows["pile/redis.xml"].missing) and any("plusieurs modèles" in x for x in rows["pile/web.xml"].missing)
    assert any("prérequis" in x for x in rows["besoin.xml"].missing) and any("--volumes-from" in x for x in rows["besoin.xml"].missing)


@pytest.mark.parametrize("fmt", ["awesome", "truenas"])
def test_decouverte_jamais_installable(fixture_tree, fmt):
    m = parse(fixture_tree, fmt)["notes-demo"]
    assert m.missing and state(m, analyse(m), {"arch": "x86_64"}) == "metadata"


def load_all(env, fixture_tree):
    for i, f in enumerate([*FORMATS, "unraid", "awesome", "truenas"]):
        env.s.db.run("INSERT INTO sources(id,name,format,url,priority) VALUES(?,?,?,?,?)", (f"t-{f}", f, f, "", i))
        env.s.catalog.sync(f"t-{f}", tree=fixture_tree(f), rebuild=False)
    env.s.catalog.rebuild()


def test_fiche_enrichie_badges_et_filtres(env, fixture_tree):
    load_all(env, fixture_tree)
    a = next(x for x in env.c.get("/api/catalog/apps", params={"q": "notes demo"}).json()["items"])
    assert a["license"] == "MIT" and a["stars"] == 321 and {"open-source", "free", "active", "nas"} <= set(a["badges"])
    d = env.c.get(f"/api/catalog/apps/{a['id']}").json()
    assert all(b["why"] for b in d["badges"]) and d["released"] == "2026-11-20" and d["maintenance"] == "active" and "lab" in d and "alternatives" in d

    multi = d["services"] > 1

    def n(**k):
        return env.c.get("/api/catalog/apps", params={"q": "notes demo", **k}).json()["total"]
    assert n(license="open") == 1 and n(license="unknown") == 0 and n(gpu="none") == 1 and n(gpu="required") == 0 and n(maintenance="active") == 1 and n(containers="multi") == multi and n(containers="single") == (not multi)
    assert n(installed="no") == 1 and n(installed="yes") == 0 and n(badge="open-source,nas") == 1 and n(badge="high-risk") == 0 and n(since="2026-01-01") == 1 and n(since="2027-01-01") == 0 and n(min_sources=3) == 1 and n(min_sources=99) == 0
    assert n(favorite=True) == 0
    env.c.put(f"/api/catalog/apps/{a['id']}/favorite")
    assert n(favorite=True, license="open", gpu="none", containers="multi" if multi else "single", maintenance="active") == 1
    env.c.delete(f"/api/catalog/apps/{a['id']}/favorite")
    assert n(favorite=True) == 0


def test_badges_sans_preuve():
    from datetime import date

    from nexus.catalog import badges
    from nexus.models import Manifest, ServiceSpec
    m = Manifest(key="x", name="x", services=[ServiceSpec(name="a", image="x:1")])

    def ids(**k):
        a = {"license": "", "description": "", "state": "valid", "risk": "low", "architectures": [], "best": m, "min_memory": 0, "released": "", "archived": False, **k}
        return {b["id"] for b in badges.compute(a, set(), [m], k.get("tests", []), date(2026, 12, 29))}
    assert ids() == set()
    assert ids(license="SSPL-1.0") == set() == ids(license="Business Source License") and "open-source" in ids(license="AGPL-3.0")
    assert ids(released="2020-01-01") == {"abandoned"} and ids(released="2026-12-01") == {"active"} and ids(archived=True, released="2026-12-01") == {"abandoned"}
    assert "ugreen-verified" not in ids(tests=[{"host": "debian", "level": "verified"}]) and "ugreen-verified" in ids(tests=[{"host": "ugreen", "level": "verified"}])


def test_fusion_et_separation_manuelles(env, fixture_tree):
    load_all(env, fixture_tree)
    apps = env.c.get("/api/catalog/apps", params={"size": 100}).json()["items"]
    a = next(x["id"] for x in apps if x["name"].lower().replace("-", " ") == "notes demo")
    o = next(x["id"] for x in apps if x["id"] != a)
    t = env.c.get(f"/api/catalog/apps/{a}").json()["templates"]
    r = env.c.post("/api/catalog/split", json={"templates": [t[0]["id"]], "name": "Notes à part"})
    assert r.status_code == 201 and r.json()["app"] == "notes-a-part", r.text
    assert len(env.c.get(f"/api/catalog/apps/{a}").json()["templates"]) == len(t) - 1
    env.s.catalog.rebuild()
    assert env.c.get("/api/catalog/apps/notes-a-part").status_code == 200
    r = env.c.post("/api/catalog/merge", json={"app": a, "other": o})
    assert r.status_code == 201 and env.c.get(f"/api/catalog/apps/{o}").status_code == 404
    for d in env.c.get("/api/catalog/decisions").json():
        assert env.c.delete(f"/api/catalog/decisions/{d['id']}").status_code == 200
    assert len(env.c.get(f"/api/catalog/apps/{a}").json()["templates"]) == len(t) and env.c.get("/api/catalog/apps/notes-a-part").status_code == 404
    assert env.c.post("/api/catalog/split", json={"templates": [x["id"] for x in t], "name": "tout"}).status_code == 422 and env.c.post("/api/catalog/merge", json={"app": a, "other": a}).status_code == 422


def test_instantane_de_source(env):
    env.s.db.run("INSERT INTO sources(id,name,format,url) VALUES('s','s','compose','')")

    def tree(*names):
        return SourceTree(files={f"{n}/compose.yml": f"services: {{{n}: {{image: 'demo/{n}:1', ports: ['80']}}}}" for n in names})
    env.s.catalog.sync("s", tree=tree("un", "deux"))
    env.s.catalog.sync("s", tree=tree("un"))
    snaps = env.c.get("/api/sources/s/snapshots").json()
    assert [x["entries"] for x in snaps] == [1, 2]
    env.wait(env.c.post(f"/api/sources/s/snapshots/{snaps[1]['id']}/restore").json()["task"])
    assert env.c.get("/api/catalog/apps", params={"source": "s"}).json()["total"] == 2
    assert env.c.post("/api/sources/s/snapshots/999/restore").status_code == 404
    assert env.c.patch("/api/sources/homedock", json={"enabled": True}).status_code == 409


def test_travail_du_catalogue_dans_un_autre_processus(env, fixture_tree):
    """Même résultat que dans le processus principal, avec journal relayé et erreur transmise."""
    from nexus.app import heavy
    load_all(env, fixture_tree)
    before = env.s.catalog.counts()
    env.cfg.inline_catalog = False
    heavy(env.s, "rebuild")
    assert env.s.catalog.counts() == before
    with pytest.raises(RuntimeError, match="instantané introuvable"):
        heavy(env.s, "restore_snapshot", "rien", 1)


def test_import_regroupe_hors_du_processus_principal(env, monkeypatch):
    """Sinon la mémoire de tout le catalogue reste prise par le serveur après chaque import."""
    env.cfg.inline_catalog = False
    monkeypatch.setattr(type(env.s.catalog), "rebuild", lambda *a, **k: pytest.fail("regroupement dans le processus principal"))
    r = env.c.post("/api/import/compose", json={"name": "Essai", "yaml": "services:\n  web:\n    image: nginx:1.29-alpine\n"})
    assert r.status_code == 201 and r.json()["app_id"], r.text


def test_git_ne_laisse_aucun_entretien_en_arriere_plan():
    from nexus.catalog.fetcher import GIT_OPTS
    assert "gc.auto=0" in GIT_OPTS and "maintenance.auto=false" in GIT_OPTS


def test_runtipi_details(fixture_tree):
    m = parse(fixture_tree, "runtipi")["notes-demo"]
    v = {x.name: x for x in m.variables}
    assert v["DB_PASSWORD"].type == "secret" and v["DB_PASSWORD"].length == 24 and v["NOTES_TITLE"].required
    assert m.services[0].depends_on == {"notes-db": "service_healthy"} and m.services[0].ports[0].host == 8111
    assert m.services[1].healthcheck.interval == 5


def test_casaos_french_and_user_folder(fixture_tree):
    m = parse(fixture_tree, "casaos")["notes-demo"]
    assert m.description_fr == "Prenez des notes."
    assert {x.target: x.user_path for x in m.services[0].mounts} == {"/data": "", "/documents": "/DATA/Documents"}


def test_umbrel_file_is_copied_verbatim(fixture_tree):
    m = parse(fixture_tree, "umbrel")["notes-demo"]
    f = next(f for f in m.files if f.path == "data/conf.ini")
    assert f.content == "couleur=$bleu\n" and not f.interpolate
    assert "notes-demo_web_1" in m.services[0].aliases and len(m.services) == 1


def test_cosmos_conditions(fixture_tree):
    m = parse(fixture_tree, "cosmos")["notesdemo"]
    assert len(m.services) == 2 and "${PASSWORD_0}" in m.services[0].environment["DB"]


def test_portainer_stack_and_swarm(fixture_tree):
    m = parse(fixture_tree, "portainer")
    assert set(m) == {"notes-demo", "pile-demo"} and m["pile-demo"].services[0].image == "exemple/pile:3"
    assert m["notes-demo"].variables[0].options == ["a", "b"]


def test_dokploy_mount_keeps_shell_dollar(fixture_tree):
    m = parse(fixture_tree, "dokploy")["notes-demo"]
    f = next(f for f in m.files if f.path == "conf/app.conf")
    assert f.interpolate and "chemin=$uri" in f.content and "${DB_PASSWORD_1}" in f.content


def test_onepanel_takes_latest_version(fixture_tree):
    assert parse(fixture_tree, "onepanel")["notes-demo"].version == "1.10.0"


def test_broken_entry_does_not_stop_others():
    t = SourceTree(files={"a/compose.yml": "services: [", "b/compose.yml": "services: {x: {image: 'y:1'}}"})
    rows = list(REGISTRY["compose"].run(t))
    assert len(rows) == 2 and rows[0][2] and rows[1][1]


@pytest.mark.parametrize("s,out", [("$A", "1"), ("${A}", "1"), ("${B:-x}", "x"), ("${E:-x}", "x"), ("${E-x}", ""), ("${A:+y}", "y"), ("$$A", "$A"), ("${B:-${A}}", "1"), ("a${B}b", "ab"), ("prix 5$", "prix 5$")])
def test_interpolation(s, out):
    assert interp.substitute(s, {"A": "1", "E": ""}.get) == out


def test_interpolation_required():
    with pytest.raises(interp.InterpError):
        interp.substitute("${X:?manquant}", {}.get)


def test_yaml_ports_are_not_sexagesimal():
    assert load_yaml("p: [22:22, on]") == {"p": ["22:22", "on"]}


def test_yaml_alias_bomb_and_tags():
    bomb = "a: &a [x,x,x,x,x,x,x,x,x,x]\n" + "\n".join(f"{chr(98 + i)}: &{chr(98 + i)} [{','.join(['*' + chr(97 + i)] * 10)}]" for i in range(7))
    with pytest.raises(ComposeError):
        load_yaml(bomb)
    with pytest.raises(ComposeError):
        load_yaml("!!python/object/apply:os.system ['id']")


@pytest.mark.parametrize("ports,expected", [(["80"], (80, None)), (["8080:80"], (80, 8080)), (["127.0.0.1:8080:80/udp"], (80, 8080)), (["[::1]:8080:80"], (80, 8080)), (["127.0.0.1::80"], (80, None))])
def test_port_syntax(ports, expected):
    p = build({"services": {"a": {"image": "x:1", "ports": ports}}}, Context(), key="a", name="a").services[0].ports[0]
    assert (p.container, p.host) == expected


def test_incomplete_models_are_flagged():
    m = build(load_yaml("services: {a: {build: .}, b: {image: 'x:1', env_file: .env, network_mode: 'service:a', volumes: ['./c.conf:/etc/c.conf']}}"), Context(), key="a", name="a")
    assert len(m.missing) == 4 and state(m, analyse(m), None) == "incomplete"


def test_dependency_cycle():
    with pytest.raises(ComposeError, match="circulaires"):
        build(load_yaml("services: {a: {image: x, depends_on: [b]}, b: {image: x, depends_on: [a]}}"), Context(), key="a", name="a")


I = dedupe.Item


@pytest.mark.parametrize("a,b,same", [
    (I(1, "n8n", "n8n", "https://github.com/n8n-io/n8n", "", "n8nio/n8n:1"), I(2, "n8n-with-postgresql", "N8N With Postgresql", "", "", "docker.n8n.io/n8nio/n8n:2"), True),
    (I(1, "sonarr", "Sonarr", "", "", "lscr.io/linuxserver/sonarr:latest"), I(2, "sonarr", "Sonarr", "https://github.com/Sonarr/Sonarr", "", "ghcr.io/hotio/sonarr"), True),
    (I(1, "karakeep", "Karakeep", "https://github.com/karakeep-app/karakeep", "", "ghcr.io/karakeep-app/karakeep:1"), I(2, "hoarder", "Hoarder", "https://github.com/karakeep-app/karakeep", "", "ghcr.io/karakeep-app/karakeep:0"), True),
    (I(1, "beszel", "Beszel", "https://github.com/henrygd/beszel", "", "henrygd/beszel"), I(2, "beszel-agent", "Beszel Agent", "https://github.com/henrygd/beszel", "", "henrygd/beszel-agent"), False),
    (I(1, "calibre", "Calibre", "", "", "linuxserver/calibre"), I(2, "calibre-web", "Calibre-Web", "", "", "linuxserver/calibre-web"), False),
    (I(1, "csgo", "CSGO", "", "", "ich777/steamcmd:csgo"), I(2, "rust", "Rust", "", "", "ich777/steamcmd:rust"), False),
    (I(1, "pulse", "Pulse", "https://github.com/a/pulse", "", "a/pulse"), I(2, "pulse", "Pulse", "https://github.com/b/other", "", "b/other"), False),
    (I(1, "blog", "Mon blog", "", "", "nginx:1"), I(2, "site", "Mon site", "", "", "nginx:1"), False),
])
def test_dedupe(a, b, same):
    rep, why = dedupe.group([a, b])
    assert (rep[1] == rep[2]) is same
    assert bool(why) is same


def test_catalog_merges_all_sources_into_one_app(env, fixture_tree):
    for i, f in enumerate(FORMATS):
        env.s.db.run("INSERT INTO sources(id,name,format,url,priority) VALUES(?,?,?,?,?)", (f"t-{f}", f, f, "", i))
        env.s.catalog.sync(f"t-{f}", tree=fixture_tree(f))
    r = env.c.get("/api/catalog/apps", params={"q": "notes demo"}).json()
    assert r["total"] == 1 and r["items"][0]["sources"] == len(FORMATS)
    a = env.c.get(f"/api/catalog/apps/{r['items'][0]['id']}").json()
    assert all(t["evidence"] for t in a["templates"]) and a["description_fr"] == "Prenez des notes."
    c = env.c.get("/api/catalog/meta").json()["counts"]
    assert c["unique"] == 2 and c["installable"] == 2 and c["tested"] == 0


def test_history_and_removed_entries(env):
    env.s.db.run("INSERT INTO sources(id,name,format,url) VALUES('t','t','compose','')")
    env.s.catalog.sync("t", tree=SourceTree(files={"a/compose.yml": "services: {a: {image: 'x/a:1'}}", "b/compose.yml": "services: {b: {image: 'x/b:1'}}"}))
    env.s.catalog.sync("t", tree=SourceTree(files={"a/compose.yml": "services: {a: {image: 'x/a:2'}}"}))
    ch = [(h["entry"], h["change"]) for h in env.s.db.all("SELECT * FROM template_history")]
    assert ("a/compose.yml", "modifié") in ch and ("b/compose.yml", "retiré") in ch
    with pytest.raises(ValueError):
        env.s.catalog.sync("t", tree=SourceTree(files={}))
    assert env.s.catalog.counts()["unique"] == 1


def test_search_filters_accents_and_operators(env):
    env.load("Éditeur Café", "services: {a: {image: 'x/cafe:1', ports: ['80']}}")
    q = lambda **p: env.c.get("/api/catalog/apps", params=p).json()["total"]  # noqa: E731
    assert q(q="cafe") == 1 and q(q="edit") == 1 and q(q="absent") == 0
    assert q(q='" OR 1=1 --') == 0 and q(q="cafe*)(") == 1 and q(q="'; DROP TABLE apps;--") == 0 and q(q="***") == 0
    assert q(category="nexus") == 1 and q(category="' OR '1'='1") == 0 and q(state="installable") == 1 and q(risk="critical") == 0


@pytest.mark.parametrize("tags,name,cat", [(["media"], "Jellyfin", "multimedia"), (["ai"], "Flowise", "ai"), (["Smart Home"], "Home Assistant", "smarthome"), ([], "Zzz", "other")])
def test_categories(tags, name, cat):
    assert classify(tags, name, "") == cat


def test_nexus_schema_is_in_sync():
    from pathlib import Path

    from nexus.models import Manifest
    p = Path(__file__).parent.parent / "catalog/schemas/nexus-manifest.schema.json"
    assert json.loads(p.read_text(encoding="utf-8")) == Manifest.model_json_schema()


def test_deux_logiciels_homonymes_ne_sont_pas_relies_par_un_modele_sans_depot():
    """Cas réel : Firefly III (finances) et Firefly (serveur WireGuard)."""
    from nexus.catalog.dedupe import Item, group
    F, W = "https://github.com/firefly-iii/firefly-iii", "https://github.com/Safe3/firefly"
    items = [Item(1, "firefly-iii", "Firefly III", F, "https://www.firefly-iii.org", "fireflyiii/core:6"), Item(2, "Firefly", "Firefly", W, "https://qq.uusec.com", "uusec/firefly"),
             Item(3, "firefly", "Firefly", "", "https://firefly-iii.org", "fireflyiii/core:6.7")]
    for order in (items, items[::-1]):
        g, _ = group(order)
        assert g[1] == g[3] != g[2]


def test_homonymes_sans_depot_mais_sites_differents():
    from nexus.catalog.dedupe import Item, group
    g, _ = group([Item(1, "zen", "Zen", "", "https://zen-browser.app", "linuxserver/zen"), Item(2, "zen", "Zen", "https://github.com/sheshbabu/zen", "https://sheshbabu.com/zen", "ghcr.io/sheshbabu/zen")])
    assert g[1] != g[2]
    # une variante « avec » et un changement de nom de dépôt chez le même éditeur restent une seule application
    g, _ = group([Item(1, "wordpress", "WordPress", "https://github.com/WordPress/WordPress", "https://wordpress.org", "wordpress"), Item(2, "wordpress-with-ols", "Wordpress With OpenLiteSpeed", "", "https://openlitespeed.org", "litespeedtech/openlitespeed")])
    assert g[1] == g[2]
    g, _ = group([Item(1, "lobe-chat", "Lobe Chat", "https://github.com/lobehub/lobe-chat", "https://a.com", "x/a"), Item(2, "lobe-chat", "Lobe Chat", "https://github.com/lobehub/lobehub", "https://b.com", "x/b")])
    assert g[1] == g[2]


def test_cosmos_secret_cite_dans_une_valeur_initiale():
    """« {Passwords.1} » ne doit jamais devenir le mot de passe réel d'une application."""
    class Tree:
        def read(self, p):
            return {"servapps/X/description.json": '{"name":"X"}', "servapps/X/cosmos-compose.json": """{"cosmos-installer":{"form":[
                {"name":"admin","label":"Mot de passe","initialValue":"{Passwords.1}","type":"text"},{"name":"hote","label":"Hôte","initialValue":"{Hostnames.{StaticServiceName}.{StaticServiceName}.host}","type":"text"}]},
                "services":{"{ServiceName}":{"image":"exemple/x:1","environment":["ADMIN={Context.admin}","DB={Passwords.0}","URL={Context.hote}","TZ=auto"],"healthcheck":{"test":["CMD","/x","-healthcheck","auto"]}}}}"""}.get(p)

        def file_url(self, p):
            return "https://exemple.org/" + p
    m = REGISTRY["cosmos"].parse(Tree(), "servapps/X/cosmos-compose.json")
    v = {x.name: x for x in m.variables}
    assert v["admin"].default == "${PASSWORD_1}" and v["admin"].type == "password" and v["PASSWORD_1"].type == "secret"
    assert v["hote"].default == "${NEXUS_APP_HOSTPORT}"
    s = m.services[0]
    assert s.environment["TZ"] == "${NEXUS_TZ}" and s.healthcheck.test[-1] == "auto"
    assert "{Passwords" not in m.model_dump_json() and "{Hostnames" not in m.model_dump_json()
