"""NEXUS CATALOG : synchronisation, regroupement, recherche."""
import hashlib
import json
import re
import threading
import time
import zlib
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from .. import __version__
from ..compose import DB_IMAGES
from ..db import DB
from ..models import INSTALLABLE, STATES, Manifest
from ..security import LEVELS, analyse, state
from . import badges, dedupe, trust
from .adapters import REGISTRY, SourceTree
from .categories import CATEGORIES, classify
from .fetcher import download, probe

APP_COLS = 32
SNAPSHOTS = 3
REREAD = 7 * 86400  # relecture complète au moins une fois par semaine, même sans changement de révision
LAB = "(SELECT MAX(level) FROM lab_runs l WHERE l.app_id=a.id AND l.status='réussi')"
SORTS = {
    "name": "a.sort", "trust": "a.trust DESC, a.coverage DESC, a.sources DESC, a.sort", "stars": "a.stars DESC, a.sort", "released": "a.released DESC, a.sort", "popular": "a.sources DESC, a.sort", "recent": "a.updated DESC, a.sort", "category": "(SELECT fr FROM categories c WHERE c.id=a.category), a.sort",
    "added": "(SELECT MIN(created) FROM templates t WHERE t.app_id=a.id) DESC, a.sort", "certified": f"coalesce({LAB},0) DESC, a.sources DESC, a.sort", "memory": "(a.min_memory=0), a.min_memory, a.sort", "light": "a.services, (a.min_memory=0), a.min_memory, a.sort",
}
RANK = {s: i for i, s in enumerate(["discovered", "metadata", "blocked", "deprecated", "incompatible", "incomplete", "valid", "compatible", "tested", "verified"])}


FILTERS = {
    "license": "(CASE ? WHEN 'open' THEN a.badge_ids LIKE '%,open-source,%' WHEN 'known' THEN a.license<>'' ELSE a.license='' END)", "arch": "(','||a.architectures||',') LIKE '%,'||?||',%'", "gpu": "a.gpu=?", "max_memory": "a.min_memory>0 AND a.min_memory<=?",
    "containers": "(CASE ? WHEN 'multi' THEN a.services>1 ELSE a.services=1 END)", "maintenance": "a.maintenance=?", "french": "a.description_fr<>'' AND ?", "min_sources": "a.sources>=?", "trust_min": "a.trust>=?",
    "installed": "(CASE ? WHEN 'yes' THEN a.id IN (SELECT app_id FROM installs WHERE app_id IS NOT NULL) ELSE a.id NOT IN (SELECT app_id FROM installs WHERE app_id IS NOT NULL) END)", "since": "a.released>=?",
    "lab_min": "a.id IN (SELECT app_id FROM lab_runs WHERE level>=? AND status='réussi')", "added_after": "a.id IN (SELECT app_id FROM templates GROUP BY app_id HAVING MIN(created)>?)",
}
STOP = {"tools", "tool", "utilities", "other", "server", "application", "applications", "apps", "self", "hosted", "network", "software", "service", "services", "docker", "media"}


def plain(s: str) -> str:
    """Retire la mise en forme Markdown : les descriptions sont affichées comme du simple texte."""
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    return re.sub(r"(?m)^\s{0,3}#{1,6}\s+|\*\*|__(?=\S)|(?<=\S)__", "", s).strip()


def brief(s: str, n: int = 180) -> str:
    """Début du texte, coupé entre deux mots."""
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def main_service(m: Manifest):
    if m.web:
        for s in m.services:
            if s.name == m.web.service:
                return s
    return next((s for s in m.services if not DB_IMAGES.search(s.image)), m.services[0] if m.services else None)


class Catalog:
    def __init__(self, db: DB, cache: Path, sources_file: Path, server=lambda: None):
        self.db, self.cache, self.server = db, cache, server
        self._lock = threading.Lock()
        with db.tx() as c:
            for i, (cid, fr, en, _) in enumerate(CATEGORIES):
                c.execute("INSERT INTO categories VALUES(?,?,?,0,?) ON CONFLICT(id) DO UPDATE SET fr=excluded.fr,en=excluded.en,position=excluded.position", (cid, fr, en, i))
            for s in json.loads(sources_file.read_text(encoding="utf-8")):
                c.execute("""INSERT INTO sources(id,name,format,url,ref,homepage,license,priority,note,enabled,builtin) VALUES(:id,:name,:format,:url,:ref,:homepage,:license,:priority,:note,:enabled,1)
                    ON CONFLICT(id) DO UPDATE SET name=excluded.name,format=excluded.format,url=excluded.url,ref=excluded.ref,homepage=excluded.homepage,license=excluded.license,priority=excluded.priority,note=excluded.note""", {"enabled": 1, "ref": "", **s})

    # --- synchronisation ---------------------------------------------------
    def sync_many(self, ids: list[str], force: bool = False, log=lambda *a: None, step=lambda *a: None) -> dict:
        ok, bad, same = [], {}, []
        for i, sid in enumerate(ids, 1):
            step(i, len(ids) + 1, f"Synchronisation de {sid}")
            try:
                if self.unchanged(sid) and not force:
                    same.append(sid)
                    log(f"{sid} : inchangée depuis la dernière lecture, rien à télécharger")
                else:
                    self.sync(sid, log, rebuild=False)
                ok.append(sid)
            except (RuntimeError, ValueError, KeyError, OSError) as e:
                bad[sid] = str(e.args[0] if e.args else e)[:300]
                log(f"{sid} : {bad[sid]} ; l'ancien contenu est conservé", "error")
        step(len(ids) + 1, len(ids) + 1, "Déduplication et indexation")
        if len(same) < len(ok) or not self.db.val("SELECT 1 FROM apps LIMIT 1"):
            self.rebuild(log)
        if not ok and bad:
            raise RuntimeError("aucune source n'a pu être synchronisée : " + " ; ".join(f"{k} : {v}" for k, v in bad.items()))
        return {"ok": ok, "unchanged": same, "errors": bad, **{k: v for k, v in self.counts().items() if k != "states"}}

    def unchanged(self, sid: str) -> bool:
        """Vrai si le dépôt est à la même révision que lors d'une lecture récente faite par cette version de NEXUS."""
        src = self.db.one("SELECT * FROM sources WHERE id=?", (sid,))
        if not src or not src["revision"] or src["status"] != "ok" or src["read_by"] != __version__ or time.time() - src["read_at"] > REREAD or src["format"] == "linuxserver" or src["url"].split("?")[0].endswith(".json"):
            return False
        if probe(src) != src["revision"]:
            return False
        self.db.run("UPDATE sources SET last_sync=? WHERE id=?", (time.time(), sid))
        return True

    def sync(self, source_id: str, log=lambda *a: None, tree: SourceTree | None = None, rebuild: bool = True) -> dict:
        src = self.db.one("SELECT * FROM sources WHERE id=?", (source_id,))
        if not src:
            raise KeyError("source inconnue")
        with self._lock:
            try:
                rev, t0 = "local", time.monotonic()
                if tree is None:
                    log(f"Téléchargement de {src['name']}")
                    tree, rev = download(src, self.cache)
                res = self._store(src, tree, log)
                if tree.root is None or rev != "local":
                    self._snapshot(source_id, rev, res)
            except Exception as e:
                self.db.run("UPDATE sources SET status='error',error=? WHERE id=?", (str(e)[:500], source_id))
                raise
            self.db.run("UPDATE sources SET status='ok',error='',last_sync=?,revision=?,entries=?,complete=?,failed=?,seconds=?,read_at=?,read_by=? WHERE id=?", (time.time(), rev, res["entries"], res["complete"], res["failed"], time.monotonic() - t0, time.time(), __version__, source_id))
            if rebuild:
                self.rebuild(log)
        return res

    # --- instantanés -------------------------------------------------------
    def _snapshot(self, sid: str, rev: str, res: dict) -> None:
        """Garde les derniers contenus lus, pour revenir en arrière si une source publie de mauvaises données."""
        rows = self.db.all("SELECT entry,manifest FROM templates WHERE source_id=? ORDER BY entry", (sid,))
        data = zlib.compress(json.dumps([[r["entry"], r["manifest"]] for r in rows], ensure_ascii=False).encode(), 6)
        last = self.db.one("SELECT id,data FROM source_snapshots WHERE source_id=? ORDER BY id DESC LIMIT 1", (sid,))
        if last and last["data"] == data:
            return
        with self.db.tx() as c:
            c.execute("INSERT INTO source_snapshots(source_id,at,revision,entries,complete,data) VALUES(?,?,?,?,?,?)", (sid, time.time(), rev, res["entries"], res["complete"], data))
            c.execute("DELETE FROM source_snapshots WHERE source_id=? AND id NOT IN (SELECT id FROM source_snapshots WHERE source_id=? ORDER BY id DESC LIMIT ?)", (sid, sid, SNAPSHOTS))

    def restore_snapshot(self, sid: str, snap: int, log=lambda *a: None, step=lambda *a: None) -> dict:
        r = self.db.one("SELECT * FROM source_snapshots WHERE id=? AND source_id=?", (snap, sid))
        src = self.db.one("SELECT * FROM sources WHERE id=?", (sid,))
        if not r or not src:
            raise KeyError("instantané introuvable")
        items = [(e, Manifest.model_validate_json(m), "") for e, m in json.loads(zlib.decompress(r["data"]))]
        with self._lock:
            res = self._store(src, None, log, items)
            self.db.run("UPDATE sources SET status='ok',error='',revision=?,entries=?,complete=?,failed=0,read_at=0 WHERE id=?", (r["revision"], res["entries"], res["complete"], sid))
            self.rebuild(log)
        return res

    def probe(self, sid: str) -> dict:
        """Teste l'accès à une source sans rien enregistrer."""
        src = self.db.one("SELECT * FROM sources WHERE id=?", (sid,))
        if not src or not src["url"]:
            raise KeyError("source inconnue ou locale")
        t0 = time.monotonic()
        rev = probe(src)
        return {"ok": True, "revision": rev, "changed": rev != src["revision"], "ms": round((time.monotonic() - t0) * 1000)}

    def _store(self, src: dict, tree: SourceTree | None, log, items=None) -> dict:
        now, seen, errors, complete = time.time(), set(), [], 0
        old = {r["entry"]: r for r in self.db.all("SELECT id,entry,hash FROM templates WHERE source_id=?", (src["id"],))}
        server = self.server()
        rows = []
        for entry, m, err in items if items is not None else REGISTRY[src["format"]].run(tree):
            if m is None:
                errors.append((src["id"], entry, err))
                continue
            seen.add(entry)
            js = m.model_dump_json(exclude_defaults=True)
            h = hashlib.sha256(js.encode()).hexdigest()
            risk = analyse(m)
            complete += not m.missing and bool(m.services)
            rows.append((entry, js, h, self._state(m, h, risk, server), risk["level"], m))
        if not rows and old:
            raise ValueError("la source ne contient plus aucune entrée lisible ; le catalogue précédent est conservé")
        with self.db.tx() as c:
            c.execute("DELETE FROM import_errors WHERE source_id=?", (src["id"],))
            c.executemany("INSERT OR REPLACE INTO import_errors VALUES(?,?,?)", errors)
            for entry, js, h, st, level, m in rows:
                o = old.get(entry)
                if o and o["hash"] != h:
                    before = Manifest.model_validate_json(c.execute("SELECT manifest FROM templates WHERE id=?", (o["id"],)).fetchone()[0])
                    ia, ib = [s.image for s in before.services], [s.image for s in m.services]
                    c.execute("INSERT INTO template_history(source_id,entry,at,change,detail) VALUES(?,?,?,?,?)", (src["id"], entry, now, "modifié", f"{', '.join(ia)[:400]} → {', '.join(ib)[:400]}" if ia != ib else "configuration modifiée"))
                elif not o:
                    c.execute("INSERT INTO template_history(source_id,entry,at,change) VALUES(?,?,?,'ajouté')", (src["id"], entry, now))
                c.execute("""INSERT INTO templates(source_id,entry,manifest,hash,state,risk,created,updated) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(source_id,entry) DO UPDATE SET manifest=excluded.manifest,state=excluded.state,risk=excluded.risk,
                    updated=CASE WHEN hash=excluded.hash THEN updated ELSE excluded.updated END,hash=excluded.hash""", (src["id"], entry, js, h, st, level, now, now))
            for entry in old.keys() - seen:
                c.execute("DELETE FROM templates WHERE id=?", (old[entry]["id"],))
                c.execute("INSERT INTO template_history(source_id,entry,at,change) VALUES(?,?,?,'retiré')", (src["id"], entry, now))
        log(f"{src['name']} : {len(rows)} entrées lues, {complete} modèles complets, {len(errors)} illisibles")
        return {"entries": len(rows), "complete": complete, "failed": len(errors)}

    def _state(self, m: Manifest, h: str, risk: dict, server) -> str:
        st = state(m, risk, server)
        if st in ("valid", "compatible"):
            t = self.db.val("SELECT level FROM tests WHERE template_hash=?", (h,))
            return t or st
        return st

    def refresh_states(self, log=lambda *a: None, step=lambda *a: None) -> None:
        """Après découverte du serveur ou test d'installation."""
        server = self.server()
        rows = [(self._state(m := Manifest.model_validate_json(r["manifest"]), r["hash"], analyse(m), server), r["id"]) for r in self.db.all("SELECT id,manifest,hash FROM templates")]
        with self.db.tx() as c:
            c.executemany("UPDATE templates SET state=? WHERE id=?", rows)
        self.rebuild(log)

    # --- regroupement ------------------------------------------------------
    def decisions(self) -> tuple[list, list]:
        """(fusions, séparations) décidées à la main et non annulées."""
        ids = {(r["source_id"], r["entry"]): r["id"] for r in self.db.all("SELECT id,source_id,entry FROM templates")}
        merges, splits = [], []
        for r in self.db.all("SELECT kind,data FROM catalog_decisions WHERE undone IS NULL ORDER BY id"):
            d = json.loads(r["data"])
            t = [ids[tuple(x)] for x in d["templates"] if tuple(x) in ids]
            if len(t) > (r["kind"] == "merge"):
                (merges if r["kind"] == "merge" else splits).append((t, d.get("name", "")))
        return merges, splits

    def rebuild(self, log=lambda *a: None, step=lambda *a: None) -> None:
        src = {s["id"]: s for s in self.db.all("SELECT id,priority,format FROM sources WHERE enabled=1")}
        prio = {k: v["priority"] for k, v in src.items()}
        rows, ms = {}, {}
        for r in self.db.conn.execute("SELECT * FROM templates"):
            if r["source_id"] in prio:
                rows[r["id"]] = {k: r[k] for k in r.keys() if k != "manifest"}
                ms[r["id"]] = Manifest.model_validate_json(r["manifest"])
        tests = defaultdict(list)
        for r in self.db.all("SELECT * FROM tests"):
            tests[r["template_hash"]].append(r)
        merges, splits = self.decisions()
        today = date.today()
        items = []
        for i, m in ms.items():
            s = main_service(m)
            items.append(dedupe.Item(i, m.key, m.name, m.repository, m.website, s.image if s else "", f"{rows[i]['entry'].split('/')[0]}/{re.split('[-_ ]', m.name.lower())[0]}" if any(x.startswith("application en plusieurs modèles") for x in m.missing) else ""))
        apart = {t: i for i, (ts, _) in enumerate(splits) for t in ts}
        rep, why = dedupe.group([i for i in items if i.tid not in apart])
        for ts, _ in splits:
            for t in ts:
                if t in rows:
                    rep[t], why[t] = min(x for x in ts if x in rows), "séparation manuelle"
        for ts, _ in merges:
            ts = [t for t in ts if t in rep]
            for t in ts[1:]:
                a, b = rep[ts[0]], rep[t]
                for x in [x for x, r in rep.items() if r == b]:
                    rep[x] = a
                    why[x] = why.get(x) or "fusion manuelle"
        named = {t: n for ts, n in splits if n for t in ts}
        groups = defaultdict(list)
        for t, r in rep.items():
            groups[r].append(t)
        over = {r["app_id"]: r for r in self.db.all("SELECT * FROM app_overrides")}
        cats = {r["id"] for r in self.db.all("SELECT id FROM categories")}
        apps, tpl, fts, taken = [], [], [], set()

        def quality(t: int):
            m, r = ms[t], rows[t]
            return (RANK[r["state"]], prio[r["source_id"]] - 15 * (r["risk"] in ("high", "critical")) - 10 * bool(re.search(r"-with-|-only$", r["entry"])), -t)
        for tids in sorted(groups.values(), key=lambda g: (-len(g), min(g))):
            tids.sort(key=quality, reverse=True)
            best, m = tids[0], ms[tids[0]]
            by_prio = sorted(tids, key=lambda t: -prio[rows[t]["source_id"]])

            def pick(attr, order=by_prio):
                return next((v for t in order if (v := getattr(ms[t], attr))), "")
            aid0 = Counter(dedupe.slug(ms[t].key or ms[t].name) for t in tids if not re.search(r"-with-|-\d+$", ms[t].key)).most_common(1)
            aid0 = (aid0[0][0] if aid0 else dedupe.slug(m.key or m.name)) or f"app-{best}"
            # L'identifiant d'une application déjà connue ne change pas quand une source s'ajoute.
            old = Counter(rows[t]["app_id"] for t in tids if rows[t]["app_id"] and t not in named).most_common(1)
            if old and old[0][0] not in taken and old[0][1] * 2 >= sum(1 for t in tids if rows[t]["app_id"]):
                aid0 = old[0][0]
            if tids[0] in named:
                aid0 = dedupe.slug(named[tids[0]]) or aid0
            aid, n = aid0, 2
            while aid in taken:
                aid, n = f"{aid0}-{n}", n + 1
            taken.add(aid)
            names = Counter(re.sub(r"\s+(with|\().*$", "", ms[t].name, flags=re.I).strip() or ms[t].name for t in by_prio)
            name = named.get(tids[0]) or names.most_common(1)[0][0]
            tags = sorted({c.strip() for t in tids for c in ms[t].categories if c.strip()})
            desc = max((ms[t].description for t in by_prio[:4]), key=lambda d: (len(d) >= 60, -abs(len(d) - 500)), default="")
            o = over.get(aid) or {}
            cat = o.get("category") if o.get("category") in cats else ("nexus" if any(rows[t]["source_id"].startswith("local") for t in tids) else classify(tags, name, desc))
            st, svc = rows[best]["state"], main_service(m)
            image_tag = svc.image.split("@")[0].rsplit("/", 1)[-1].partition(":")[2] if svc else ""
            arch = sorted({{"x86_64": "amd64"}.get(a, a) for t in tids for a in ms[t].architectures})
            info = {"license": pick("license"), "description": desc, "state": st, "risk": rows[best]["risk"], "architectures": arch, "best": m, "min_memory": max((ms[t].min_memory for t in tids), default=0),
                    "released": max((ms[t].released for t in tids), default=""), "archived": any(ms[t].archived for t in tids)}
            bs = badges.compute(info, {src[rows[t]["source_id"]]["format"] for t in tids}, [ms[t] for t in tids], [x for t in tids for x in tests.get(rows[t]["hash"], [])], today)
            bids = {b["id"] for b in bs}
            # Les fiches Unraid donnent un fil d'entraide propre à leur auteur, pas la documentation du logiciel.
            home = pick("repository").rstrip("/").lower()
            docs = next((ms[t].documentation for t in by_prio if ms[t].documentation and (src[rows[t]["source_id"]]["format"] != "unraid" or (home and ms[t].documentation.lower().startswith(home)))), "")
            extra = (docs, info["released"], info["min_memory"], "required" if "gpu-required" in bids else "optional" if bids & {"gpu-optional", "intel-gpu"} else "none", max(ms[t].stars for t in tids), max(ms[t].pulls for t in tids),
                     sum(x.kind in ("app", "volume") for s in m.services for x in s.mounts), ",".join(dict.fromkeys(f"{p.container}/{p.protocol}" for s in m.services for p in s.ports))[:300],
                     "active" if "active" in bids else "abandoned" if "abandoned" in bids else "unknown", json.dumps(bs, ensure_ascii=False), "," + ",".join(sorted(bids)) + ",")
            apps.append((aid, name, dedupe.slug(name), pick("logo"), desc, o.get("description_fr") or pick("description_fr"), cat, tags[0] if tags else "", m.version or image_tag, pick("publisher"), pick("website"), pick("repository"), pick("license"),
                         st, rows[best]["risk"], len({rows[t]["source_id"] for t in tids}), len(tids), len(m.services), ",".join(arch), best, max(rows[t]["updated"] for t in tids), *extra))
            fts.append((aid, name + " " + aid.replace("-", " "), " ".join(tags), pick("publisher"), f"{desc[:1500]} {pick('description_fr')[:1500]}"))
            tpl += [(aid, why.get(t, "") if len(tids) > 1 else "", t) for t in tids]
        with self.db.tx() as c:
            c.execute("DELETE FROM apps")
            c.execute("DELETE FROM apps_fts")
            c.execute("UPDATE templates SET app_id=NULL")
            c.executemany(f"INSERT INTO apps VALUES({','.join('?' * APP_COLS)},0,0)", apps)
            c.executemany("INSERT INTO apps_fts VALUES(?,?,?,?,?)", fts)
            c.executemany("UPDATE templates SET app_id=?,evidence=? WHERE id=?", tpl)
            c.execute("UPDATE template_history SET app_id=(SELECT app_id FROM templates t WHERE t.source_id=template_history.source_id AND t.entry=template_history.entry) WHERE app_id IS NULL")
        self.retrust()
        log(f"Catalogue : {len(apps)} applications uniques à partir de {len(rows)} entrées")

    def retrust(self, app_id: str | None = None) -> None:
        """Recalcule l'indice de confiance d'une application, ou de toutes."""
        rows = self.db.all(f"SELECT a.id,a.sources,a.maintenance,a.released,a.services,a.risk,a.state,a.license,a.repository,a.website,a.documentation,coalesce({LAB},0) lab FROM apps a" + (" WHERE a.id=?" if app_id else ""), (app_id,) if app_id else ())
        res = [(t["score"], t["coverage"], r["id"]) for r in rows for t in [trust.score(r, r["lab"])]]
        with self.db.tx() as c:
            c.executemany("UPDATE apps SET trust=?,coverage=? WHERE id=?", res)

    # --- lecture -----------------------------------------------------------
    def counts(self) -> dict:
        by = {r["state"]: r["n"] for r in self.db.all("SELECT state,COUNT(*) n FROM apps GROUP BY state")}
        return {"unique": sum(by.values()), "installable": sum(by.get(s, 0) for s in INSTALLABLE), "tested": by.get("tested", 0) + by.get("verified", 0), "verified": by.get("verified", 0),
                "templates": self.db.val("SELECT COUNT(*) FROM templates WHERE app_id IS NOT NULL"), "states": [{"id": k, "label": v, "count": by.get(k, 0)} for k, v in STATES.items()]}

    def search(self, q: str = "", category: str = "", states: list[str] | None = None, source: str = "", risk: str = "", sort: str = "relevance", page: int = 1, size: int = 48, user: int = 0, **f) -> dict:
        where, args, join, order = [], [], "", "a.sort"
        terms = re.findall(r"\w+", q)[:8]
        if terms:
            join = "JOIN apps_fts f ON f.id=a.id"
            where.append("apps_fts MATCH ?")
            args.append(" ".join(f'"{t}"*' for t in terms))
            order = "bm25(apps_fts,0,12,4,2,1) - (CASE WHEN a.sort=? THEN 50 WHEN a.sort LIKE ?||'%' THEN 15 ELSE 0 END) - a.sources*0.4"
        elif q.strip():
            return {"total": 0, "page": 1, "size": size, "items": []}
        # Filtres combinables : une condition par critère, valeurs toujours passées en paramètre.
        for key, sql in FILTERS.items():
            v = f.get(key)
            if v in (None, "", False, 0):
                continue
            where.append(sql)
            args += [v] * sql.count("?")
        if f.get("favorite"):
            where.append("a.id IN (SELECT app_id FROM favorites WHERE user_id=?)")
            args.append(user)
        for b in f.get("badges") or []:
            where.append("a.badge_ids LIKE ?")
            args.append(f"%,{re.sub('[^a-z0-9-]', '', b)},%")
        if category:
            where.append("a.category=?")
            args.append(category)
        if states:
            where.append(f"a.state IN ({','.join('?' * len(states))})")
            args += states
        if risk:
            where.append("a.risk=?")
            args.append(risk)
        if source:
            where.append("a.id IN (SELECT app_id FROM templates WHERE source_id=?)")
            args.append(source)
        oargs = []
        if terms and sort not in SORTS:
            oargs = [dedupe.slug(q)] * 2
        else:
            order = SORTS.get(sort, SORTS["popular"] if sort == "relevance" else SORTS["name"])
        w = f"WHERE {' AND '.join(where)}" if where else ""
        total = self.db.val(f"SELECT COUNT(*) FROM apps a {join} {w}", args)
        size, page = max(1, min(size, 100)), max(1, page)
        items = self.db.all(f"SELECT a.id,a.name,a.logo<>'' has_logo,substr(CASE WHEN a.description_fr<>'' THEN a.description_fr ELSE a.description END,1,220) summary,a.category,a.version,a.publisher,a.state,a.risk,a.sources,a.variants,a.services,a.badges,a.maintenance,a.stars,a.released,a.license,a.min_memory,a.gpu,a.architectures,a.trust,a.coverage,{LAB} lab,EXISTS(SELECT 1 FROM favorites v WHERE v.app_id=a.id AND v.user_id=?) favorite FROM apps a {join} {w} ORDER BY {order} LIMIT ? OFFSET ?", [user, *args, *oargs, size, (page - 1) * size])
        for i in items:
            i["badges"] = [b["id"] for b in json.loads(i["badges"])]
            i["summary"] = plain(i["summary"]).replace("\n", " ")
        return {"total": total, "page": page, "size": size, "items": items}

    def shelves(self, user: int, n: int = 8) -> list[dict]:
        """Rayons de l'accueil. Chaque rayon dit son critère ; aucun chiffre de popularité n'est inventé."""
        ok = ["valid", "compatible", "tested", "verified"]
        calm = {"states": ok, "risk": "low"}
        first = self.db.val("SELECT MIN(created) FROM templates") or 0
        plan = [
            ("popular", {"sort": "stars", "states": ok}), ("recommended", {"sort": "trust", "trust_min": 70, "maintenance": "active", "license": "open", **calm}), ("certified", {"lab_min": 5, "sort": "popular"}),
            ("ugreen", {"badges": ["ugreen"], "sort": "popular", "states": ok}), ("updated", {"sort": "released", "states": ok}), ("added", {"added_after": first + 3600, "sort": "recent"}), ("light", {"badges": ["light"], "sort": "popular", "states": ok}),
            ("ai", {"category": "ai", "sort": "popular", "states": ok}), ("productivity", {"category": "productivity", "sort": "popular", "states": ok}), ("media", {"category": "multimedia", "sort": "popular", "states": ok}),
            ("security", {"category": "security", "sort": "popular", "states": ok}), *((x, {"category": x, "sort": "popular", "states": ok}) for x in ("smarthome", "development", "sysadmin", "network", "cloud", "backup", "communication", "automation", "monitoring", "database")), ("documents", {"q": "document", "category": "productivity", "sort": "popular", "states": ok}), ("favorites", {"favorite": True, "sort": "name"}),
        ]
        out = []
        for sid, f in plan:
            r = self.search(size=n, user=user, **f)
            out.append({"id": sid, "total": r["total"], "items": [i for i in r["items"] if sid != "popular" or i["stars"]]})
        return out

    def app(self, app_id: str) -> dict | None:
        a = self.db.one("SELECT * FROM apps WHERE id=?", (app_id,))
        if not a:
            return None
        a["architectures"] = [x for x in a["architectures"].split(",") if x]
        o = self.db.one("SELECT * FROM app_overrides WHERE app_id=?", (app_id,)) or {}
        a["description_fr_by"] = o.get("description_fr_by") or ("source" if a["description_fr"] else "")
        a["badges"] = json.loads(a["badges"])
        a["description"], a["description_fr"] = plain(a["description"]), plain(a["description_fr"])
        a["templates"] = []
        tests = {r["template_hash"]: r for r in self.db.all("SELECT * FROM tests")}
        for t in self.db.all("""SELECT t.*,s.name source_name,s.last_sync,s.license source_license FROM templates t JOIN sources s ON s.id=t.source_id WHERE t.app_id=? ORDER BY t.id=? DESC, s.priority DESC""", (app_id, a["template_id"])):
            m = Manifest.model_validate_json(t["manifest"])
            a["templates"].append({"id": t["id"], "source": t["source_id"], "source_name": t["source_name"], "source_license": t["source_license"], "entry": t["entry"], "state": t["state"], "evidence": t["evidence"], "hash": t["hash"], "test": tests.get(t["hash"]), "updated": t["updated"], "last_sync": t["last_sync"],
                                   "risk": analyse(m), "manifest": m.model_dump(exclude={"files", "description", "description_fr"}), "files": [f.path for f in m.files]})
        a["history"] = self.db.all("SELECT at,change,detail,source_id source FROM template_history WHERE app_id=? ORDER BY id DESC LIMIT 30", (app_id,))
        a["lab"] = self.db.all("SELECT at,host,level,status,detail FROM lab_runs WHERE app_id=? ORDER BY id DESC LIMIT 10", (app_id,))
        a["trust"] = trust.score({**a, "documentation": a["documentation"]}, max((r["level"] for r in a["lab"] if r["status"] == "réussi"), default=0))
        a["alternatives"] = self.alternatives(a)
        a["homonyms"] = self.db.all("SELECT id,name,publisher,sources FROM apps WHERE lower(name)=lower(?) AND id<>? LIMIT 6", (a["name"], app_id))
        return a

    def compare(self, ids: list[str]) -> list[dict]:
        """Faits comparables, tirés des fiches et des essais. None : information absente des sources, jamais devinée."""
        out = []
        for i in dict.fromkeys(ids):
            a = self.app(i)
            if not a:
                continue
            t = a["templates"][0] if a["templates"] else None
            m = t["manifest"] if t else {"services": [], "variables": []}
            sv, main = m["services"], (m.get("web") or {}).get("service")
            tests = [x["test"] for x in a["templates"] if x["test"]]
            done = [r for r in a["lab"] if r["status"] == "réussi"]
            tags = [s["image"].split("@")[0].rsplit("/", 1)[-1].partition(":")[2] for s in sv if "@" not in s["image"]]
            data = [x for s in sv for x in s["mounts"] if x["kind"] in ("app", "volume")]
            out.append({
                "id": a["id"], "name": a["name"], "has_logo": bool(a["logo"]), "summary": brief(plain(a["description_fr"] or a["description"])) or None, "category": a["category"], "license": a["license"] or None, "version": a["version"] or None, "publisher": a["publisher"] or None,
                "architectures": a["architectures"] or None, "state": a["state"], "risk": a["risk"] if sv else None, "findings": [f["text"] for f in t["risk"]["findings"]][:12] if t else [], "gpu": a["gpu"] if sv else None,
                "containers": len(sv) or None, "dependencies": [s["name"] for s in sv if s["name"] != main and len(sv) > 1], "ports": sorted({f"{p['container']}/{p['protocol']}" for s in sv for p in s["ports"]}),
                "memory_measured": max((x["memory"] for x in tests), default=0) or None, "memory_asked": a["min_memory"] or None, "storage": len(data) if sv else None,
                "settings": sum(1 for v in m["variables"] if v["required"] and v["type"] != "secret" and not v["default"]) if sv else None, "lab": max((r["level"] for r in done), default=None), "ugreen": any(x["host"] == "ugreen" for x in tests),
                "trust": a["trust"]["score"], "coverage": a["trust"]["coverage"], "maintenance": a["maintenance"] if a["maintenance"] != "unknown" else None, "released": a["released"] or None, "sources": sorted({x["source_name"] for x in a["templates"]}), "pinned": (not any(x in ("", "latest", "main", "master", "nightly", "edge", "develop") for x in tags)) if sv else None,
                "website": a["website"], "documentation": a["documentation"], "repository": a["repository"]})
        return out

    def alternatives(self, a: dict, n: int = 6) -> list[dict]:
        """Applications installables de même usage : étiquettes communes d'abord, puis nombre de sources."""
        tags = self.db.val("SELECT tags FROM apps_fts WHERE id=?", (a["id"],)) or ""
        words = [w for w in dict.fromkeys(re.findall(r"[a-z]{4,}", tags.lower())) if w not in STOP][:8]
        cols = "a.id,a.name,a.logo<>'' has_logo,a.state,a.risk,a.sources"
        ok = f"a.id<>? AND a.category=? AND a.state IN ({','.join(repr(s) for s in INSTALLABLE)})"
        res = self.db.all(f"SELECT {cols} FROM apps a JOIN apps_fts f ON f.id=a.id WHERE {ok} AND apps_fts MATCH ? ORDER BY bm25(apps_fts,0,1,8,0,1)-a.sources*0.3 LIMIT ?", (a["id"], a["category"], "tags:(" + " OR ".join(f'"{w}"' for w in words) + ")", n)) if words else []
        return res

    def template(self, tid: int) -> tuple[Manifest, dict]:
        r = self.db.one("SELECT id,app_id,hash,source_id,state FROM templates WHERE id=?", (tid,))
        if not r:
            raise KeyError("modèle introuvable")
        return Manifest.model_validate_json(self.db.val("SELECT manifest FROM templates WHERE id=?", (tid,))), r

    def record_test(self, template_hash: str, app_id: str | None, level: str, detail: str = "", host: str = "", memory: int = 0) -> None:
        cur = self.db.val("SELECT level FROM tests WHERE template_hash=?", (template_hash,))
        if cur == "verified" and level == "tested":
            return
        self.db.run("INSERT INTO tests VALUES(?,?,?,?,?,?,?) ON CONFLICT(template_hash) DO UPDATE SET level=excluded.level,at=excluded.at,detail=excluded.detail,host=excluded.host,memory=excluded.memory", (template_hash, app_id, level, time.time(), detail, host, memory))
        self.db.run("UPDATE templates SET state=? WHERE hash=? AND state IN ('valid','compatible','tested')", (level, template_hash))
        # Mise à jour de la seule application concernée : recalculer tout le catalogue serait inutile.
        for a in self.db.all("SELECT DISTINCT a.id,a.state,a.badges FROM apps a JOIN templates t ON t.app_id=a.id WHERE t.hash=? AND t.state=?", (template_hash, level)):
            if RANK[level] >= RANK[a["state"]]:
                tid = self.db.val("SELECT id FROM templates WHERE hash=? AND app_id=? ORDER BY id LIMIT 1", (template_hash, a["id"]))
                bs = [b for b in json.loads(a["badges"]) if b["id"] not in ("tested", "ugreen-verified")] + [{"id": "tested", "why": "installation réelle réussie avec NEXUS"}]
                if host == "ugreen" and level == "verified":
                    bs.append({"id": "ugreen-verified", "why": "installée et vérifiée sur un serveur UGREEN"})
                self.db.run("UPDATE apps SET state=?,template_id=?,badges=?,badge_ids=? WHERE id=?", (level, tid, json.dumps(bs, ensure_ascii=False), "," + ",".join(sorted(b["id"] for b in bs)) + ",", a["id"]))
                self.retrust(a["id"])


assert set(RANK) == set(STATES) and LEVELS
