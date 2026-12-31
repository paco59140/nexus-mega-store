"""La configuration d'une application : ses écarts avec l'origine, sa forme affichable et son écriture Compose.

Une seule représentation : les fiches envoyées à l'agent (plan["services"]). Le formulaire et le fichier Compose en sont deux vues.
Les réglages de la personne sont gardés à part (plan["options"]["custom"]), sous forme d'écarts : une mise à jour change le modèle, jamais ces réglages.
"""
import copy
import ipaddress
import json
import posixpath
import re

import yaml

from . import interp
from .compose import ComposeError, _Loader, argv, load_yaml, safe_name, seconds, size, text

MASK = "••••••"
SENSITIVE = re.compile(r"pass|pwd|secret|token|key|seed|salt|credential|auth|dsn|private|jwt|cookie", re.I)
SECRET_ARG = re.compile(r"(?i)((?:pass(?:word|wd)?|secret|token|api[_-]?key)[\"']?\s*[=: ]\s*[\"']?)[^\s\"',;$]+")
URL_PASS = re.compile(r"(\w+://[^\s:/@]*:)[^\s@/]+@")

# Champ -> valeur par défaut. Mêmes noms que la fiche de l'agent.
FIELDS: dict = {
    "command": None, "entrypoint": None, "working_dir": "", "user": "", "hostname": "", "restart": "unless-stopped", "restart_retries": 0, "healthcheck": None, "stop_timeout": None, "stop_signal": "",
    "cpus": 0, "cpuset": "", "cpu_shares": 0, "memory": 0, "memory_reservation": 0, "memory_swap": 0, "pids_limit": 0, "shm_size": 0, "devices": [], "gpus": "", "group_add": [],
    "ip": "", "aliases": [], "networks": [], "dns": [], "dns_search": [], "extra_hosts": [],
    "cap_add": [], "cap_drop": [], "privileged": False, "security_opt": [], "sysctls": {}, "ulimits": {}, "read_only": False, "init": False, "tty": False, "stdin_open": False, "labels": {},
}
LIMITS = ("memory", "memory_reservation", "cpus", "cpuset", "cpu_shares")  # Docker les change à chaud, mais ne sait pas les retirer
LIVE = {*LIMITS, "memory_swap", "pids_limit", "restart", "restart_retries"}
PAPER = {"depends", "web", "extra", "saved"}  # NEXUS seulement : le conteneur ne change pas


def sensitive(name: str, value: str) -> bool:
    return bool(value) and value.lower() not in ("true", "false", "0", "1") and bool(SENSITIVE.search(name) or URL_PASS.search(value))


def all_specs(plan: dict) -> list[dict]:
    """Fiches actuelles et fiches d'origine : un changement d'emplacement ou d'image concerne les deux."""
    return [*plan["services"], *((plan.get("base") or {}).get("services") or [])]


def value(spec: dict, k: str):
    v = spec.get(k)
    return copy.deepcopy(FIELDS[k]) if v is None else v


# --- secrets -----------------------------------------------------------------
def secrets_of(specs: list[dict]) -> set[str]:
    return {v for s in specs for k, v in s["environment"].items() if len(v) >= 6 and sensitive(k, v)}


def hide(x, secret: set[str]):
    """Même structure, valeurs secrètes masquées."""
    if isinstance(x, str):
        for v in sorted(secret, key=len, reverse=True):
            x = x.replace(v, MASK)
        return URL_PASS.sub(rf"\1{MASK}@", SECRET_ARG.sub(rf"\1{MASK}", x))
    if isinstance(x, list):
        out = [hide(v, secret) for v in x]
        for i in range(1, len(out)):  # « --requirepass valeur » : le nom et la valeur sont deux arguments
            if isinstance(out[i], str) and isinstance(out[i - 1], str) and re.fullmatch(r"--?[\w-]*(pass|password|secret|token|api-?key)", out[i - 1], re.I) and out[i] and not out[i].startswith("-"):
                out[i] = MASK
        return out
    if isinstance(x, dict):
        return {k: MASK if isinstance(v, str) and sensitive(str(k), v) else hide(v, secret) for k, v in x.items()}
    return x


def _strings(x, out: list) -> list:
    if isinstance(x, str):
        out.append(x)
    elif isinstance(x, (list, dict)):
        for v in x.values() if isinstance(x, dict) else x:
            _strings(v, out)
    return out


def unhide(new, olds: list, secret: set[str], where: str):
    """Remet les valeurs masquées que la personne n'a pas touchées."""
    if MASK not in json.dumps(new, ensure_ascii=False):
        return new
    known: dict[str, str] = {}
    for old in olds:
        plain, masked = _strings(old, []), _strings(hide(old, secret), [])
        for a, b in zip(plain, masked, strict=True):
            known.setdefault(b, a)

    def back(x, key=""):
        if isinstance(x, str) and MASK in x:
            if x == MASK and key:
                for old in olds:
                    if isinstance(old, dict) and isinstance(old.get(key), str):
                        return old[key]
            if x not in known:
                raise ComposeError(f"{where} : une valeur masquée ne peut pas être modifiée en partie, saisissez-la en entier")
            return known[x]
        if isinstance(x, list):
            return [back(v) for v in x]
        if isinstance(x, dict):
            return {k: back(v, k) for k, v in x.items()}
        return x
    return back(new)


# --- écarts avec l'origine -----------------------------------------------------
def inside(path: str, home: str) -> bool:
    return bool(home) and (path == home or path.startswith(home + "/"))


def same_ip(a: str, b: str) -> bool:
    """Deux adresses d'écoute se gênent-elles sur le même port ?"""
    wild = ("", "0.0.0.0", "::", None)
    return a in wild or b in wild or a == b


def ports_of(spec: dict) -> list[dict]:
    return sorted(({"container": p["container"], "host": p["host"], "protocol": p["protocol"], "host_ip": p.get("host_ip") or ""} for p in spec["ports"]), key=lambda p: (p["container"], p["protocol"], p["host"], p["host_ip"]))


def mount(m: dict) -> dict:
    return {"type": m["type"], "source": m.get("source") or "", "target": m["target"].rstrip("/") or "/", "read_only": bool(m.get("read_only"))}


def web_of(plan: dict) -> dict | None:
    """Interface web, désignée par son port interne : elle suit ainsi le port du serveur quand il change."""
    w = plan.get("web")
    if not w:
        return None
    p = next(((s["service"], x["container"]) for s in plan["services"] for x in s["ports"] if x["host"] == w["port"] and x["protocol"] == "tcp"), None)
    return {"service": p[0], "port": p[1], "path": w["path"], "scheme": w["scheme"]} if p else None


def base_of(plan: dict) -> dict:
    """Ce que l'application serait sans aucun réglage de la personne."""
    return plan.get("base") or {"services": plan["services"], "depends": plan["depends"], "web": web_of(plan), "mounts": plan["mounts"], "shared": plan.get("shared") or [], "dirs": plan["dirs"], "saved_paths": plan["options"].get("saved_paths") or []}


def rebase(plan: dict) -> None:
    """Un dossier d'origine vient de changer d'emplacement : l'origine le suit, pour qu'une remise à zéro ne perde pas les données."""
    b = plan.get("base")
    if not b:
        return
    now = {m["key"]: m for m in plan["mounts"] if not m.get("custom")}
    chosen = {f"{n}:{t}" for n, x in ((plan["options"].get("custom") or {}).get("services") or {}).items() for t in x.get("saved") or {}}
    b["mounts"] = [*({**now[m["key"]], "read_only": m["read_only"]} if m["key"] in now else m for m in b["mounts"]), *(m for k, m in now.items() if k not in {x["key"] for x in b["mounts"]})]
    b["shared"] = [*(x for x in b["shared"] if x["key"] not in now), *(x for x in plan.get("shared") or [] if x["key"] in now)]
    hidden = {m["source"] for m in b["mounts"] if m["key"] not in now}
    b["dirs"] = [*(d for d in b["dirs"] if d["path"] in hidden), *(d for d in plan["dirs"] if not d.get("custom"))]
    saved = set(plan["options"].get("saved_paths") or [])
    b["saved_paths"] = sorted({k for k in b["saved_paths"] if k not in now or k in chosen} | {k for k in saved if k in now and k not in chosen})


def delta(plan: dict, want: dict) -> dict:
    """want = {"services": fiches voulues, "depends", "web", "saved": {svc: [cibles]}, "extra": {svc: {...}}, "top"}. Retourne les seuls écarts."""
    base, out = base_of(plan), {}
    saved0 = set(base["saved_paths"])
    for b in base["services"]:
        n = b["service"]
        d = next((s for s in want["services"] if s["service"] == n), None)
        if not d:
            continue
        x: dict = {}
        env = {"set": {k: v for k, v in d["environment"].items() if b["environment"].get(k) != v}, "unset": [k for k in b["environment"] if k not in d["environment"]]}
        if env["set"] or env["unset"]:
            x["env"] = env
        if ports_of(d) != ports_of(b):
            x["ports"] = ports_of(d)
        bm, dm = {mount(m)["target"]: mount(m) for m in b["mounts"]}, {mount(m)["target"]: mount(m) for m in d["mounts"]}
        saved = set(want["saved"].get(n) or [])
        kept = [{**m, "saved": t in saved} for t, m in dm.items() if bm.get(t) != m]
        gone = [t for t in bm if t not in dm]
        if kept or gone:
            x["mounts"] = {"set": kept, "unset": gone}
        same = {t: t in saved for t, m in dm.items() if bm.get(t) == m and m["type"] == "bind" and f"{n}:{t}" in plan["options"]["paths"] and (t in saved) != (f"{n}:{t}" in saved0)}
        if same:
            x["saved"] = same
        f = {k: value(d, k) for k in FIELDS if value(d, k) != value(b, k)}
        if f:
            x["fields"] = f
        if (want["depends"].get(n) or {}) != (base["depends"].get(n) or {}):
            x["depends"] = want["depends"].get(n) or {}
        if want["extra"].get(n):
            x["extra"] = want["extra"][n]
        if x:
            out[n] = x
    c: dict = {"services": out} if out else {}
    if want["web"] != base["web"]:
        c["web"] = want["web"]
    if want.get("top"):
        c["extra"] = want["top"]
    return c


def overlay(plan: dict, custom: dict, *, home: str, host_ip: str) -> list[str]:
    """Applique les écarts à un plan sorti du modèle. Retourne les réglages qui n'ont plus d'objet dans ce modèle."""
    lost = []
    base = plan.get("base") or copy.deepcopy(base_of(plan))
    old = {s["service"]: s for s in plan["services"]}
    specs = copy.deepcopy(base["services"])
    for s in specs:  # l'image et l'adresse suivent l'application en place, pas l'origine
        s["image"] = old[s["service"]]["image"] if s["service"] in old else s["image"]
    plan["depends"] = copy.deepcopy(base["depends"])
    ds = custom.get("services") or {}
    lost += [f"le service « {n} », que vous aviez personnalisé, n'existe plus" for n in ds if n not in {s["service"] for s in specs}]
    keep, saved = {m["key"]: m for m in copy.deepcopy(base["mounts"])}, set(base["saved_paths"])
    dirs, shared, prefix = copy.deepcopy(base["dirs"]), copy.deepcopy(base["shared"]), f"nexus-{plan['instance']}-"
    rows = []
    for s in specs:
        n, x = s["service"], ds.get(s["service"]) or {}
        s.setdefault("networks", [])  # fiche écrite avant la V1.2.3
        e = x.get("env") or {}
        s["environment"] = {**{k: v for k, v in s["environment"].items() if k not in (e.get("unset") or [])}, **(e.get("set") or {})}
        if "ports" in x:
            s["ports"] = copy.deepcopy(x["ports"])
        for k, v in (x.get("fields") or {}).items():
            if k in FIELDS:
                s[k] = copy.deepcopy(v)
        if "depends" in x:
            plan["depends"][n] = dict(x["depends"])
        for t, on in (x.get("saved") or {}).items():
            (saved.add if on else saved.discard)(f"{n}:{t}")
        m = x.get("mounts") or {}
        cur = {mount(y)["target"]: y for y in s["mounts"] if mount(y)["target"] not in (m.get("unset") or [])}
        for y in m.get("set") or []:
            key, first = f"{n}:{y['target']}", cur.get(y["target"])
            cur[y["target"]] = mount(y) if y["type"] != "tmpfs" else {"type": "tmpfs", "target": y["target"]}
            row = {"key": key, "service": n, **mount(y), "user_path": False, "customizable": False, "custom": True}
            saved.discard(key)
            if first and mount(first)["source"] == y["source"] and key in keep:  # seul le droit d'écriture change
                keep[key] = {**keep[key], "read_only": y["read_only"]}
                for z in shared:
                    if z["key"] == key:
                        z["read_only"] = y["read_only"]
                if y.get("saved"):
                    saved.add(key)
                continue
            keep.pop(key, None)
            shared = [z for z in shared if z["key"] != key]
            if y["type"] == "bind" and inside(y["source"], home):
                dirs.append({"path": y["source"], "service": n, "custom": True})
                saved.add(key)
            elif y["type"] == "bind" and y["source"].startswith("/") and not y["source"].endswith("docker.sock"):
                shared.append({"path": y["source"], "service": n, "key": key, "read_only": y["read_only"], "personal": True, "custom": True})
                if y.get("saved"):
                    saved.add(key)
            elif y["type"] == "volume" and y["source"].startswith(prefix) and y["source"] not in plan["volumes"]:
                plan["volumes"].append(y["source"])
            if y["type"] != "tmpfs":
                rows.append(row)
        for t in m.get("unset") or []:
            keep.pop(f"{n}:{t}", None)
            shared = [z for z in shared if z["key"] != f"{n}:{t}"]
            saved.discard(f"{n}:{t}")
        s["mounts"] = list(cur.values())
        s["grants"] = sorted({*s.get("grants", []), *(custom.get("grants") or [])})
    plan["services"], plan["dirs"], plan["shared"], plan["mounts"] = sort(specs, plan["depends"]), dirs, shared, [*keep.values(), *rows]
    plan["options"]["saved_paths"] = sorted(saved)
    if custom:
        plan["base"], plan["options"]["custom"] = base, custom
    else:
        plan.pop("base", None)
        plan["options"].pop("custom", None)
    links(plan, base, custom.get("web") if "web" in custom else base["web"], host_ip)
    return lost


def links(plan: dict, base: dict, web: dict | None, host_ip: str) -> None:
    """Ports et adresse affichés dans NEXUS, toujours tirés des fiches réelles."""
    old = {p["key"]: p for p in plan["ports"]}
    out = []
    for s in plan["services"]:
        b = next((x for x in base["services"] if x["service"] == s["service"]), s)
        for p in s["ports"]:
            k = f"{s['service']}/{p['container']}/{p['protocol']}"
            out.append({"key": k, "service": s["service"], "container": p["container"], "protocol": p["protocol"], "suggested": (old.get(k) or {}).get("suggested"), "host": p["host"], "note": "", "host_ip": p.get("host_ip") or ""})
        have = {x["key"] for x in out}
        for k, c, pr in [*((f"{s['service']}/{p['container']}/{p['protocol']}", p["container"], p["protocol"]) for p in b["ports"]), *((k, p["container"], p["protocol"]) for k, p in old.items() if p["service"] == s["service"])]:
            if k not in have:
                have.add(k)
                out.append({"key": k, "service": s["service"], "container": c, "protocol": pr, "suggested": (old.get(k) or {}).get("suggested"), "host": None, "note": "non publié"})
    plan["ports"] = out
    p = next((p for s in plan["services"] if web and s["service"] == web["service"] for p in s["ports"] if p["container"] == web["port"] and p["protocol"] == "tcp"), None)
    ip = (p or {}).get("host_ip") or ""
    plan["web"] = {"port": p["host"], "path": web["path"], "scheme": web["scheme"], **({"host_ip": ip} if ip not in ("", "0.0.0.0", "::") else {})} if p else None
    host = f"[{ip}]" if ":" in ip and ip != "::" else ip if ip not in ("", "0.0.0.0", "::") else host_ip or "localhost"
    plan["url"] = f"{web['scheme']}://{host}:{p['host']}{web['path']}" if p else ""


def sort(specs: list[dict], depends: dict) -> list[dict]:
    """Ordre de démarrage. Les services sans lien gardent leur place."""
    by, out, state = {s["service"]: s for s in specs}, [], {}

    def visit(n: str) -> None:
        if state.get(n) == 1:
            raise ComposeError("dépendances circulaires entre services")
        if n in by and n not in state:
            state[n] = 1
            for d in depends.get(n) or {}:
                visit(d)
            state[n] = 2
            out.append(by[n])
    for s in specs:
        visit(s["service"])
    return out


def for_copy(custom: dict, old: str, new: str, apps_root: str) -> dict:
    """Réglages d'une application restaurée à côté de l'original : ni ses ports, ni ses adresses, ni ses dossiers personnels."""
    c = copy.deepcopy(custom)
    c.pop("web", None)
    for n, x in (c.get("services") or {}).items():
        x.pop("ports", None)
        f = x.get("fields") or {}
        f.pop("ip", None)
        if "networks" in f:
            f["networks"] = []
        for m in (x.get("mounts") or {}).get("set") or []:
            home = f"{apps_root}/{old}/"
            if m["type"] == "volume":
                m["source"] = m["source"].replace(f"nexus-{old}-", f"nexus-{new}-", 1)
            elif m["type"] == "bind" and m["source"].startswith(home):
                m["source"] = f"{apps_root}/{new}/{m['source'][len(home):]}"
            elif m["type"] == "bind" and not m["source"].endswith("docker.sock"):
                m |= {"type": "volume", "source": f"nexus-{new}-copie-{safe_name(n + m['target'].replace('/', '-')).lower()}", "read_only": False}
    return c


# --- forme affichable ------------------------------------------------------------
def view(plan: dict, home: str) -> dict:
    """Configuration sans aucune valeur secrète. C'est elle que l'interface modifie et renvoie."""
    secret, saved = secrets_of(plan["services"]), set(plan["options"].get("saved_paths") or [])
    custom = plan["options"].get("custom") or {}
    out = []
    for s in plan["services"]:
        n = s["service"]
        f = {k: hide(copy.deepcopy(value(s, k)), secret) for k in FIELDS}
        f["networks"] = [{k: x.get(k) or ([] if k == "aliases" else "") for k in ("name", "ip", "aliases")} for x in f["networks"]]
        out.append({"service": n, "name": s["name"], "image": s["image"], "network_mode": s.get("network_mode") or "", "network": s.get("network") or "",
                    "environment": {k: MASK if sensitive(k, v) else v for k, v in s["environment"].items()}, "ports": ports_of(s),
                    "mounts": [{**mount(m), "saved": m["type"] == "volume" or f"{n}:{mount(m)['target']}" in saved or (m["type"] == "bind" and inside(m["source"], home))} for m in s["mounts"]],
                    **f, "depends": plan["depends"].get(n) or {}, "extra": hide(((custom.get("services") or {}).get(n) or {}).get("extra") or {}, secret)})
    return {"services": out, "web": web_of(plan), "extra": hide(custom.get("extra") or {}, secret), "network": plan["network"]}


def specs_from(config: dict, plan: dict, refs: list[dict], apps_root: str) -> dict:
    """Formulaire -> fiches. refs : plans où chercher les valeurs restées masquées (la version rappelée, puis l'actuelle)."""
    inst, prefix = plan["instance"], f"nexus-{plan['instance']}-"
    want: dict = {"services": [], "depends": {}, "saved": {}, "extra": {}, "web": config.get("web") or None, "top": {}}
    given = {s["service"]: s for s in config["services"]}
    if set(given) != {s["service"] for s in plan["services"]}:
        raise ComposeError("ajouter, renommer ou retirer un service n'est pas possible : installez plutôt une autre application et reliez-les par un réseau")
    secret = set().union(*(secrets_of(p["services"]) for p in refs))
    for cur in plan["services"]:
        n, g, s = cur["service"], given[cur["service"]], copy.deepcopy(cur)
        olds = [next((x for x in p["services"] if x["service"] == n), None) for p in refs]
        olds = [x for x in olds if x]
        env = {}
        for k, v in (g.get("environment") or {}).items():
            k, v = str(k).strip(), text(v)
            if not re.fullmatch(r"[^\s=\0]{1,300}", k):
                raise ComposeError(f"{n} : nom de variable invalide « {k[:60]} »")
            if "\0" in v or len(v) > 20000:
                raise ComposeError(f"{n} : valeur invalide pour {k}")
            if v == MASK:
                o = next((x["environment"][k] for x in olds if k in x["environment"]), None)
                if o is None:
                    raise ComposeError(f"{n} : saisissez la valeur de {k}, une valeur masquée ne peut pas être reprise d'une autre variable")
                v = o
            env[k] = v
        s["environment"] = env
        s["ports"] = [{"container": int(p["container"]), "host": int(p.get("host") or 0), "protocol": p.get("protocol") or "tcp", "host_ip": (p.get("host_ip") or "").strip()} for p in g.get("ports") or []]
        s["mounts"], keep = [], []
        for m in g.get("mounts") or []:
            t = "/" + str(m["target"]).strip().strip("/")
            src = str(m.get("source") or "").strip()
            if m["type"] == "tmpfs":
                s["mounts"].append({"type": "tmpfs", "target": t})
                continue
            if inst and m["type"] == "volume" and src and not src.startswith(prefix):
                src = prefix + safe_name(src)
            if m["type"] == "bind" and src and not src.startswith("/"):
                src = f"{apps_root}/{inst}/{src}"
            if m["type"] == "bind" and src and ".." not in src.split("/"):
                src = posixpath.normpath(src)
            s["mounts"].append({"type": m["type"], "source": src, "target": t, "read_only": bool(m.get("read_only"))})
            if m.get("saved"):
                keep.append(t)
        want["saved"][n] = keep
        for k, d in FIELDS.items():
            v = g.get(k, value(s, k))
            v = copy.deepcopy(d) if v is None else v
            v = unhide(v, [value(x, k) for x in olds], secret, f"{n}, {k}")
            s[k] = v
        s["networks"] = [{"name": str(x["name"]), "ip": x.get("ip") or "", "aliases": x.get("aliases") or []} for x in s["networks"]]
        s["aliases"] = sorted({str(a) for a in s["aliases"]} | {n}) if inst and s.get("network") else s["aliases"]
        want["depends"][n] = {str(k): v for k, v in (g.get("depends") or {}).items()}
        ex = [((p["options"].get("custom") or {}).get("services") or {}).get(n, {}).get("extra") or {} for p in refs]
        want["extra"][n] = unhide(g.get("extra") or {}, ex, secret, f"{n}, propriétés avancées")
        want["services"].append(s)
    want["top"] = unhide(config.get("extra") or {}, [(p["options"].get("custom") or {}).get("extra") or {} for p in refs], secret, "propriétés avancées")
    return want


# --- comparaison -----------------------------------------------------------------
def changes(a: dict, b: dict, home: str) -> list[dict]:
    """Différences entre deux plans, lisibles et sans secret, avec ce que chacune exige de Docker."""
    out: list[dict] = []
    va, vb = view(a, home), view(b, home)
    after = {s["service"]: s for s in vb["services"]}
    for x in va["services"]:
        n = x["service"]
        y = after[n]
        ra, rb = (next(s for s in p["services"] if s["service"] == n) for p in (a, b))

        def add(field, label, before, after, action="recreate", n=n):
            out.append({"service": n, "field": field, "label": label, "before": before, "after": after, "action": action})
        for k in dict.fromkeys([*ra["environment"], *rb["environment"]]):
            if ra["environment"].get(k) != rb["environment"].get(k):
                add("environment", k, x["environment"].get(k), y["environment"].get(k))
        pa, pb = ports_of(ra), ports_of(rb)
        for p in [p for p in pa if p not in pb]:
            add("ports", f"{p['container']}/{p['protocol']}", p, None)
        for p in [p for p in pb if p not in pa]:
            add("ports", f"{p['container']}/{p['protocol']}", None, p)
        ma, mb = ({m["target"]: m for m in v["mounts"]} for v in (x, y))
        for t in dict.fromkeys([*ma, *mb]):
            i, j = ma.get(t), mb.get(t)
            if i and j and {**i, "saved": 0} == {**j, "saved": 0}:
                if i["saved"] != j["saved"]:
                    add("saved", t, i["saved"], j["saved"], "none")
            elif i != j:
                add("mounts", t, i, j)
        for k in FIELDS:
            i, j = value(ra, k), value(rb, k)
            if k == "networks":
                i, j = x[k], y[k]
            if i == j:
                continue
            act = "recreate"
            if k == "networks":
                act = "network"
            elif k in LIVE and not (k in LIMITS and not j) and not (k == "memory_swap" and not value(rb, "memory")):
                act = "live"
            add(k, "", x[k], y[k], act)
        if x["depends"] != y["depends"]:
            add("depends", "", x["depends"], y["depends"], "none")
        if x["extra"] != y["extra"]:
            add("extra", "", x["extra"], y["extra"], "none")
    if va["web"] != vb["web"]:
        out.append({"service": "", "field": "web", "label": "", "before": va["web"], "after": vb["web"], "action": "none"})
    if va["extra"] != vb["extra"]:
        out.append({"service": "", "field": "extra", "label": "", "before": va["extra"], "after": vb["extra"], "action": "none"})
    return out


ORDER = {"none": 0, "live": 1, "network": 2, "recreate": 3}


def actions(ch: list[dict]) -> dict[str, str]:
    """Opération la plus forte exigée pour chaque service."""
    out: dict[str, str] = {}
    for c in ch:
        if c["service"] and ORDER[c["action"]] > ORDER.get(out.get(c["service"], "none"), 0):
            out[c["service"]] = c["action"]
    return out


# --- écart avec Docker --------------------------------------------------------------
def _device(d: str) -> str:
    p = d.split(":")
    return ":".join([p[0], p[1] if len(p) > 1 and p[1].startswith("/") else p[0], p[-1] if len(p) > 1 and not p[-1].startswith("/") else "rwm"])


def real_spec(plan_spec: dict, r: dict) -> dict:
    """Configuration lue dans Docker, ramenée au vocabulaire du plan : ce que l'image apporte seule n'est pas un écart."""
    s, d = copy.deepcopy(plan_spec), r["defaults"]
    s["environment"] = {k: v for k, v in r["environment"].items() if k in s["environment"] or d["environment"].get(k) != v}
    s["ports"] = [{k: p[k] for k in ("container", "host", "protocol", "host_ip")} for p in r["ports"]] if ports_of(plan_spec) != ports_of(r) else s["ports"]
    real = {mount(m)["target"]: mount(m) for m in r["mounts"] if not (m["type"] == "volume" and re.fullmatch(r"[0-9a-f]{64}", m["source"]))}
    if real != {mount(m)["target"]: mount(m) for m in s["mounts"]}:
        s["mounts"] = [m if m["type"] != "tmpfs" else {"type": "tmpfs", "target": m["target"]} for m in real.values()]
    for k in ("command", "entrypoint", "working_dir", "user", "stop_signal", "healthcheck"):
        if r[k] != d[k] or value(s, k) != FIELDS[k]:
            if (r[k] or None) != (value(s, k) or None):
                s[k] = r[k] if r[k] is not None else copy.deepcopy(FIELDS[k])
    for k in ("restart", "restart_retries", "memory", "memory_reservation", "memory_swap", "cpus", "cpuset", "cpu_shares", "gpus", "privileged", "init", "read_only", "tty", "stdin_open", "stop_timeout", "hostname"):
        s[k] = r[k]
    s["pids_limit"] = 0 if r["pids_limit"] == 4096 and not value(s, "pids_limit") else r["pids_limit"]
    s["shm_size"] = 0 if r["shm_size"] == 64 << 20 and not value(s, "shm_size") else r["shm_size"]
    for k in ("group_add", "security_opt", "extra_hosts", "dns", "dns_search"):
        if sorted(value(s, k)) != sorted(r[k]):
            s[k] = r[k]
    for k in ("cap_add", "cap_drop"):
        if {c.upper().removeprefix("CAP_") for c in value(s, k)} != set(r[k]):
            s[k] = r[k]
    if sorted(map(_device, value(s, "devices"))) != sorted(map(_device, r["devices"])):
        s["devices"] = r["devices"]
    if {k: [v[0], v[-1]] for k, v in value(s, "ulimits").items() if v} != r["ulimits"]:
        s["ulimits"] = r["ulimits"]
    if value(s, "sysctls") != r["sysctls"]:
        s["sysctls"] = r["sysctls"]
    lb = {k: v for k, v in r["labels"].items() if not k.startswith("com.docker.compose.")}
    if value(s, "labels") != lb:
        s["labels"] = lb
    if s.get("network"):
        every = {x["name"]: x for x in [*([{"name": r["network"], "ip": r["ip"], "aliases": r["aliases"]}] if r["network"] else []), *r["networks"]]}
        main = every.pop(s["network"], None)
        if main:
            if s.get("ip") and main["ip"] != s["ip"]:
                s["ip"] = main["ip"]
            if not set(value(s, "aliases")) <= set(main["aliases"]) | {s["service"], s["name"]}:
                s["aliases"] = main["aliases"]
        want = {x["name"]: x for x in value(s, "networks")}
        if set(want) != set(every) or any(want[k].get("ip") and want[k]["ip"] != every[k]["ip"] for k in want):
            s["networks"] = [{"name": k, "ip": v["ip"], "aliases": [a for a in v["aliases"] if a != s["service"]]} for k, v in every.items()]
    return s


# --- Compose ---------------------------------------------------------------------------
# Propriétés de la spécification Compose que NEXUS applique, puis celles qu'il garde sans les appliquer.
APPLIED = {"image", "container_name", "command", "entrypoint", "environment", "ports", "volumes", "tmpfs", "networks", "network_mode", "depends_on", "restart", "healthcheck", "user", "working_dir", "hostname", "stop_grace_period", "stop_signal", "cpus", "cpuset", "cpu_shares",
           "mem_limit", "mem_reservation", "memswap_limit", "pids_limit", "shm_size", "devices", "gpus", "group_add", "dns", "dns_search", "extra_hosts", "cap_add", "cap_drop", "privileged", "security_opt", "sysctls", "ulimits", "read_only", "init", "tty", "stdin_open", "labels", "deploy"}
KEPT = {"annotations", "attach", "blkio_config", "build", "cgroup", "cgroup_parent", "configs", "cpu_count", "cpu_percent", "cpu_period", "cpu_quota", "cpu_rt_period", "cpu_rt_runtime", "credential_spec", "develop", "device_cgroup_rules", "dns_opt", "domainname", "driver_opts", "env_file", "expose", "extends", "external_links", "isolation",
        "label_file", "links", "logging", "mac_address", "mem_swappiness", "models", "oom_kill_disable", "oom_score_adj", "platform", "post_start", "pre_stop", "profiles", "provider", "pull_policy", "runtime", "scale", "secrets", "storage_opt", "use_api_socket", "uts", "volumes_from"}
REFUSED = {"pid", "ipc", "userns_mode", "cgroup_parent", "volumes_from"}
TOP = {"name", "version", "services", "networks", "volumes", "configs", "secrets", "include", "models"}


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def _str(d, v: str):
    # Sans guillemets, « 22:22 », « on » ou « 1e3 » seraient relus autrement par d'autres outils.
    plain = not re.fullmatch(r"(?i)y|n|yes|no|on|off|~|null|true|false|[-+]?[\d._:]+(e[-+]?\d+)?|0x[\da-f]+|0o[0-7]+", v)
    return d.represent_scalar("tag:yaml.org,2002:str", v, style="|" if "\n" in v else None if plain else '"')


_Dumper.add_representer(str, _str)


def var(k: str) -> str:
    return re.sub(r"\W", "_", k)


def _esc(x):
    return x.replace("$", "$$") if isinstance(x, str) else [_esc(v) for v in x] if isinstance(x, list) else {k: _esc(v) for k, v in x.items()} if isinstance(x, dict) else x


def _bytes(n: int) -> str:
    return next(f"{n >> b}{u}" for b, u in ((30, "g"), (20, "m"), (10, "k"), (0, "b")) if not n % (1 << b))


def _dur(s: float) -> str:
    return f"{s:g}s" if s >= 1 or not s else f"{round(s * 1000)}ms"


def to_compose(config: dict, instance: str, apps_root: str) -> str:
    """Fichier Compose complet. Un secret y est une variable, jamais une valeur."""
    prefix, home, svcs, vols, nets = f"nexus-{instance}-" if instance else "", f"{apps_root}/{instance}" if instance else "", {}, {}, {}
    for s in config["services"]:
        d: dict = {"image": s["image"], "container_name": s["name"]}
        for k in ("entrypoint", "command"):
            if s[k] is not None:
                d[k] = _esc(s[k])
        for k in ("user", "working_dir", "hostname"):
            if s[k]:
                d[k] = s[k]
        d["restart"] = s["restart"] + (f":{s['restart_retries']}" if s["restart"] == "on-failure" and s["restart_retries"] else "")
        if s["environment"]:
            d["environment"] = {k: f"${{{var(k)}}}" if v == MASK else _esc(v) for k, v in s["environment"].items()}
        if s["ports"]:
            d["ports"] = [f"{('[' + p['host_ip'] + ']' if ':' in p['host_ip'] else p['host_ip']) + ':' if p['host_ip'] else ''}{p['host'] or ''}{':' if p['host'] else ''}{p['container']}{'/udp' if p['protocol'] == 'udp' else ''}" for p in s["ports"]]
        if s["mounts"]:
            d["volumes"] = []
            for m in s["mounts"]:
                if m["type"] == "tmpfs":
                    d.setdefault("tmpfs", []).append(m["target"])
                    continue
                src = m["source"]
                if m["type"] == "volume":
                    src = m["source"].removeprefix(prefix)
                    vols[src] = {"name": m["source"], "external": True}
                elif inside(src, home):
                    src = "." + src[len(home):]
                d["volumes"].append(f"{src}:{m['target']}{':ro' if m['read_only'] else ''}")
            if not d["volumes"]:
                del d["volumes"]
        if s["network_mode"]:
            d["network_mode"] = s["network_mode"]
        elif s["network"]:
            nets["principal"] = {"name": s["network"], "external": True}
            d["networks"] = {"principal": {k: v for k, v in (("ipv4_address", s["ip"]), ("aliases", [a for a in s["aliases"] if a != s["service"]])) if v} or None}
            for x in s["networks"]:
                nets[x["name"]] = {"name": x["name"], "external": True}
                d["networks"][x["name"]] = {k: v for k, v in (("ipv4_address", x["ip"]), ("aliases", x["aliases"])) if v} or None
        if s["depends"]:
            d["depends_on"] = {k: {"condition": v} for k, v in s["depends"].items()}
        if s["healthcheck"]:
            h = s["healthcheck"]
            d["healthcheck"] = {"disable": True} if h["test"][:1] == ["NONE"] else {"test": _esc(h["test"]), "interval": _dur(h["interval"]), "timeout": _dur(h["timeout"]), "retries": h["retries"], "start_period": _dur(h["start_period"])}
        if s["stop_timeout"] is not None:
            d["stop_grace_period"] = f"{s['stop_timeout']}s"
        for k, name in (("cpus", "cpus"), ("cpuset", "cpuset"), ("cpu_shares", "cpu_shares"), ("pids_limit", "pids_limit"), ("stop_signal", "stop_signal"), ("gpus", "gpus"), ("privileged", "privileged"), ("read_only", "read_only"), ("init", "init"), ("tty", "tty"), ("stdin_open", "stdin_open"),
                        ("devices", "devices"), ("group_add", "group_add"), ("dns", "dns"), ("dns_search", "dns_search"), ("extra_hosts", "extra_hosts"), ("cap_add", "cap_add"), ("cap_drop", "cap_drop"), ("security_opt", "security_opt"), ("sysctls", "sysctls")):
            if s[k]:
                d[name] = _esc(s[k]) if k != "gpus" or s[k] == "all" else [{"count": int(s[k])}]
        for k, name in (("memory", "mem_limit"), ("memory_reservation", "mem_reservation"), ("memory_swap", "memswap_limit"), ("shm_size", "shm_size")):
            if s[k]:
                d[name] = -1 if s[k] == -1 else _bytes(s[k])
        if s["ulimits"]:
            d["ulimits"] = {k: v[0] if len(v) == 1 else {"soft": v[0], "hard": v[-1]} for k, v in s["ulimits"].items()}
        if s["labels"]:
            d["labels"] = _esc(s["labels"])
        saved = [m["target"] for m in s["mounts"] if m["saved"] and m["type"] == "bind" and not inside(m["source"], home)]
        if saved:
            d["x-nexus-saved"] = saved
        svcs[s["service"]] = {**d, **s["extra"]}
    out: dict = {"name": f"nexus-{instance}" if instance else config["services"][0]["name"].lower(), **({"x-nexus-web": config["web"]} if config["web"] else {}), "services": svcs, **({"networks": nets} if nets else {}), **({"volumes": vols} if vols else {}), **config["extra"]}
    return yaml.dump(out, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000)


def _lines(src: str) -> dict[tuple, int]:
    out: dict[tuple, int] = {}

    def walk(node, path):
        out[path] = node.start_mark.line + 1
        if isinstance(node, yaml.MappingNode) and len(path) < 4:
            for k, v in node.value:
                p = (*path, str(k.value))
                walk(v, p)
                out[p] = k.start_mark.line + 1
    root = yaml.compose(src, Loader=_Loader)
    if root:
        walk(root, ())
    return out


class Reader:
    """Fichier Compose -> formulaire. Chaque erreur dit sa ligne ; rien n'est perdu en silence."""

    def __init__(self, src: str, cur: dict, instance: str, apps_root: str, env: dict[str, str]):
        self.src, self.cur, self.inst, self.root, self.env = src, cur, instance, apps_root, env
        self.errors: list[dict] = []
        self.notes: list[dict] = []
        self.missing: set[str] = set()
        self.lines: dict[tuple, int] = {}

    def at(self, *path) -> int:
        p = tuple(str(x) for x in path)
        while p and p not in self.lines:
            p = p[:-1]
        return self.lines.get(p, 1)

    def err(self, msg: str, *path) -> None:
        self.errors.append({"line": self.at(*path), "text": msg})

    def note(self, msg: str, *path) -> None:
        self.notes.append({"line": self.at(*path), "text": msg})

    def run(self) -> dict:
        try:
            data = load_yaml(self.src)
        except ComposeError as e:
            cause = e.__cause__
            mark = getattr(cause, "problem_mark", None) or getattr(cause, "context_mark", None)
            self.errors.append({"line": mark.line + 1 if mark else 1, "text": f"YAML invalide : {getattr(cause, 'problem', None) or e}"})
            return self.result(None)
        self.lines = _lines(self.src)
        if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
            self.err("le fichier doit contenir « services »")
            return self.result(None)
        self.top = data
        config = copy.deepcopy(self.cur)
        have = {s["service"]: s for s in config["services"]}
        for n in data["services"]:
            if str(n) not in have:
                self.err(f"« {n} » n'est pas un service de cette application : en ajouter un n'est pas possible ici", "services", n)
        for n, s in have.items():
            d = data["services"].get(n)
            if not isinstance(d, dict):
                self.err(f"le service « {n} » manque : le retirer n'est pas possible ici", "services")
                continue
            try:
                self.service(s, d)
            except (ComposeError, ValueError, TypeError, KeyError, AttributeError, IndexError) as e:
                self.err(f"{n} : {e if isinstance(e, ComposeError) else 'valeur illisible (' + str(e)[:120] + ')'}", "services", n)
        w = data.get("x-nexus-web")
        config["web"] = {"service": str(w.get("service")), "port": int(w.get("port") or 0), "path": str(w.get("path") or "/"), "scheme": "https" if w.get("scheme") == "https" else "http"} if isinstance(w, dict) else None
        config["extra"] = {k: v for k, v in data.items() if k not in ("name", "services", "networks", "volumes", "x-nexus-web")}
        for k in config["extra"]:
            if not str(k).startswith("x-"):
                (self.note if k in TOP else self.err)(f"« {k} » est gardé dans le fichier, mais NEXUS ne l'applique pas" if k in TOP else f"« {k} » n'est pas une propriété de Compose", k)
        for v in sorted(self.missing):
            self.errors.append({"line": next((i for i, x in enumerate(self.src.splitlines(), 1) if "${" + v in x or "$" + v in x), 1), "text": f"variable manquante : {v}. Écrivez sa valeur, ou importez un fichier .env qui la contient"})
        return self.result(config)

    def result(self, config) -> dict:
        return {"config": None if self.errors else config, "errors": self.errors, "notes": self.notes}

    def sub(self, v) -> str:
        s = text(v)

        def get(n):
            if n in self.env:
                return self.env[n]
            return None
        for name, default, _ in interp.references(s) if "$" in s else []:
            if name not in self.env and default is None:
                self.missing.add(name)
        return interp.substitute(s, get) if "$" in s and not any(r[0] in self.missing for r in interp.references(s)) else s

    def subs(self, x):
        return [self.subs(v) for v in x] if isinstance(x, list) else {k: self.subs(v) for k, v in x.items()} if isinstance(x, dict) else self.sub(x) if isinstance(x, str) else x

    def service(self, s: dict, d: dict) -> None:
        n, here = s["service"], ("services", s["service"])
        before = {k: v for k, v in s["environment"].items()}
        for k in d:
            if str(k) in REFUSED:
                self.err(f"« {k} » donnerait à l'application un accès au serveur ou à d'autres conteneurs : refusé", *here, k)
            elif str(k) not in APPLIED and str(k) not in KEPT and not str(k).startswith("x-"):
                self.err(f"« {k} » n'est pas une propriété de service Compose", *here, k)
            elif str(k) in KEPT:
                self.note(f"« {k} » est gardé dans le fichier, mais NEXUS ne l'applique pas", *here, k)
        if self.sub(d.get("image")) != s["image"]:
            self.err("l'image se change par la page Mises à jour, qui sauvegarde les données avant", *here, "image")
        if d.get("container_name") and self.sub(d["container_name"]) != s["name"]:
            self.err(f"le nom du conteneur est fixé par NEXUS : {s['name']}", *here, "container_name")
        if text(d.get("network_mode")) != s["network_mode"]:
            self.err("le mode réseau ne se change pas : NEXUS n'ouvre jamais le réseau du serveur à une application", *here, "network_mode")
        env = d.get("environment") or {}
        pairs = env.items() if isinstance(env, dict) else [(text(x).partition("=")[0], text(x).partition("=")[2] if "=" in text(x) else None) for x in env]
        s["environment"] = {}
        for k, v in pairs:
            k = str(k)
            own = text(v) in (f"${{{var(k)}}}", f"${var(k)}") or v is None
            s["environment"][k] = MASK if own and before.get(k) == MASK and var(k) not in self.env else self.sub(v if v is not None else f"${{{k}}}")
        s["ports"] = [p for x in d.get("ports") or [] for p in self.port(x, here)]
        s["mounts"] = [m for m in (self.volume(x, here) for x in d.get("volumes") or []) if m]
        for x in [d["tmpfs"]] if isinstance(d.get("tmpfs"), str) else d.get("tmpfs") or []:
            s["mounts"].append({"type": "tmpfs", "source": "", "target": self.sub(x).split(":")[0], "read_only": False, "saved": False})
        keep = {str(x) for x in d.get("x-nexus-saved") or []}
        for m in s["mounts"]:
            m["saved"] = m["type"] == "volume" or m["target"] in keep or (m["type"] == "bind" and inside(m["source"], f"{self.root}/{self.inst}"))
        for k in ("command", "entrypoint"):
            s[k] = [self.sub(x) for x in argv(d[k]) or []] if d.get(k) is not None else None
        for k in ("user", "working_dir", "hostname", "stop_signal", "cpuset"):
            s[k] = self.sub(d.get(k)) if d.get(k) is not None else ""
        r, _, tries = self.sub(d.get("restart") or "no").partition(":")
        if r not in ("no", "always", "unless-stopped", "on-failure"):
            self.err(f"politique de redémarrage inconnue : {r}", *here, "restart")
        s["restart"], s["restart_retries"] = r, int(tries or 0)
        s["healthcheck"] = self.health(d.get("healthcheck"), here)
        s["stop_timeout"] = None if d.get("stop_grace_period") is None else round(self.duration(d["stop_grace_period"], *here, "stop_grace_period"))
        dep = copy.deepcopy(d.get("deploy") or {})
        res = dep.get("resources") or {}
        lim, rsv = res.pop("limits", None) or {}, res.pop("reservations", None) or {}
        gpu = [x for x in rsv.pop("devices", None) or [] if "gpu" in text(x.get("capabilities"))]
        s["cpus"] = float(self.sub(d.get("cpus") or lim.pop("cpus", 0)) or 0)
        s["cpu_shares"] = int(self.sub(d.get("cpu_shares") or 0))
        s["pids_limit"] = max(0, int(self.sub(d.get("pids_limit") or lim.pop("pids", 0)) or 0))
        s["memory"] = self.size(d.get("mem_limit") or lim.pop("memory", 0), *here, "mem_limit")
        s["memory_reservation"] = self.size(d.get("mem_reservation") or rsv.pop("memory", 0), *here, "mem_reservation")
        s["memory_swap"] = -1 if text(d.get("memswap_limit")) == "-1" else self.size(d.get("memswap_limit") or 0, *here, "memswap_limit")
        s["shm_size"] = self.size(d.get("shm_size") or 0, *here, "shm_size")
        g = d.get("gpus") or gpu
        s["gpus"] = "" if not g else "all" if g == "all" or not isinstance(g, list) else (lambda c: "all" if c in (None, -1, "all") else str(c))((g[0] or {}).get("count") if isinstance(g[0], dict) else None)
        for k in ("privileged", "read_only", "init", "tty", "stdin_open"):
            s[k] = self.sub(d.get(k)) == "true"
        for k in ("group_add", "dns", "dns_search", "cap_add", "cap_drop", "security_opt"):
            s[k] = [self.sub(x) for x in ([d[k]] if isinstance(d.get(k), (str, int)) else d.get(k) or [])]
        s["devices"] = [self.sub(x) if isinstance(x, str) else ":".join(y for y in (x.get("source"), x.get("target"), x.get("permissions")) if y) for x in d.get("devices") or []]
        eh = d.get("extra_hosts") or []
        s["extra_hosts"] = [f"{k}:{self.sub(v)}" for k, v in eh.items()] if isinstance(eh, dict) else [self.sub(x).replace("=", ":", 1) for x in eh]
        for k in ("sysctls", "labels"):
            v = d.get(k) or {}
            s[k] = {str(a): self.sub(b) for a, b in (v.items() if isinstance(v, dict) else (text(x).partition("=")[::2] for x in v))}
        s["ulimits"] = {k: [int(v["soft"]), int(v["hard"])] if isinstance(v, dict) else [int(v)] for k, v in (d.get("ulimits") or {}).items()}
        dp = d.get("depends_on") or {}
        s["depends"] = {str(x): "service_started" for x in dp} if isinstance(dp, list) else {k: (v or {}).get("condition", "service_started") for k, v in dp.items()}
        for k, c in s["depends"].items():
            if k not in {x["service"] for x in self.cur["services"]} or k == n:
                self.err(f"dépendance inconnue : {k}", *here, "depends_on")
            if c not in ("service_started", "service_healthy", "service_completed_successfully"):
                self.err(f"condition de dépendance inconnue : {c}", *here, "depends_on")
        self.networks(s, d, here)
        left = {k: v for k, v in dep.items() if v and k != "resources"} | ({"resources": {a: b for a, b in (("limits", lim), ("reservations", rsv), *res.items()) if b}} if lim or rsv or res else {})
        s["extra"] = {str(k): v for k, v in d.items() if (str(k) in KEPT or str(k).startswith("x-")) and k != "x-nexus-saved"} | ({"deploy": left} if left else {})
        if left:
            self.note("« deploy » : seules les limites de ressources sont appliquées, le reste est gardé dans le fichier", *here, "deploy")

    def duration(self, v, *path) -> float:
        s = self.sub(v)
        if not re.fullmatch(r"\s*\d+(\.\d+)?\s*|(\d+(\.\d+)?(ms|us|h|m|s))+", s):
            self.err(f"durée illisible : {s[:40]}", *path)
            return 0
        return seconds(s, 0)

    def size(self, v, *path) -> int:
        s = self.sub(v)
        if not re.fullmatch(r"\s*\d+(\.\d+)?\s*[kmgt]?i?b?\s*", s, re.I):
            self.err(f"taille illisible : {s[:40]}", *path)
            return 0
        return size(s)

    def health(self, h, here) -> dict | None:
        if not isinstance(h, dict):
            return None
        if h.get("disable"):
            return {"test": ["NONE"], "interval": 30, "timeout": 30, "retries": 3, "start_period": 0}
        if not h.get("test"):
            self.err("test de santé sans « test »", *here, "healthcheck")
            return None
        t = [self.sub(x) for x in h["test"]] if isinstance(h["test"], list) else ["CMD-SHELL", self.sub(h["test"])]
        return {"test": t, "interval": self.duration(h.get("interval", 30), *here, "healthcheck"), "timeout": self.duration(h.get("timeout", 30), *here, "healthcheck"), "retries": int(h.get("retries") or 3), "start_period": self.duration(h.get("start_period", 0), *here, "healthcheck")}

    def port(self, x, here) -> list[dict]:
        if isinstance(x, dict):
            tgt, pub, proto, ip = self.sub(x.get("target")), self.sub(x.get("published")), text(x.get("protocol") or "tcp"), self.sub(x.get("host_ip"))
        else:
            m = re.fullmatch(r"(?:(?P<ip>\[[^\]]+\]|\d+\.\d+\.\d+\.\d+):(?=\d*:?\d))?(?:(?P<pub>\d+(?:-\d+)?)?:)?(?P<tgt>\d+(?:-\d+)?)(?:/(?P<pr>tcp|udp))?", self.sub(x))
            if not m:
                self.err(f"port illisible : {text(x)[:60]}", *here, "ports")
                return []
            ip, pub, tgt, proto = (m["ip"] or "").strip("[]"), m["pub"] or "", m["tgt"], m["pr"] or "tcp"
        a, b = (([int(y) for y in z.split("-")] if z else []) for z in (tgt, pub))
        if not a or len(a) > 1 and a[1] - a[0] > 100 or b and b[-1] - b[0] != a[-1] - a[0]:
            self.err(f"plage de ports illisible : {text(x)[:60]}", *here, "ports")
            return []
        return [{"container": a[0] + i, "host": b[0] + i if b else 0, "protocol": proto, "host_ip": ip} for i in range(a[-1] - a[0] + 1)]

    def volume(self, x, here) -> dict | None:
        if isinstance(x, dict):
            typ, src, tgt, ro = text(x.get("type") or "volume"), self.sub(x.get("source")), self.sub(x.get("target")), bool(x.get("read_only"))
            if typ not in ("volume", "bind", "tmpfs"):
                self.err(f"type de montage non pris en charge : {typ}", *here, "volumes")
                return None
        else:
            p = self.sub(x).split(":")
            if len(p) not in (2, 3):
                self.err(f"volume illisible : {text(x)[:80]} (écrivez source:/dossier)", *here, "volumes")
                return None
            src, tgt, ro = p[0], p[1], len(p) == 3 and "ro" in p[2].split(",")
            typ = "bind" if src.startswith(("/", ".", "~")) else "volume"
        if not tgt.startswith("/") or ".." in tgt.split("/"):
            self.err(f"emplacement illisible dans le conteneur : {tgt[:80]}", *here, "volumes")
            return None
        if typ == "volume":
            src = ((self.top.get("volumes") or {}).get(src) or {}).get("name") or src
            src = src if not self.inst or src.startswith(f"nexus-{self.inst}-") else f"nexus-{self.inst}-{safe_name(src)}"
        elif typ == "bind" and not src.startswith("/"):
            src = f"{self.root}/{self.inst}/{src}"
        if typ == "bind" and ".." not in src.split("/"):
            src = posixpath.normpath(src)
        return {"type": typ, "source": "" if typ == "tmpfs" else src.rstrip("/"), "target": tgt.rstrip("/") or "/", "read_only": ro, "saved": False}

    def networks(self, s: dict, d: dict, here) -> None:
        nets = d.get("networks")
        if s["network_mode"]:
            return
        nets = {str(k): None for k in nets} if isinstance(nets, list) else dict(nets or {})
        names = {k: ((self.top.get("networks") or {}).get(k) or {}).get("name") or (s["network"] if k in ("principal", "default") else str(k)) for k in nets}
        s["networks"] = []
        if nets and s["network"] not in names.values():
            self.err(f"le réseau de l'application ({s['network']}) ne peut pas être retiré", *here, "networks")
        for k, v in nets.items():
            v = v or {}
            al, ip = [str(a) for a in v.get("aliases") or []], self.sub(v.get("ipv4_address"))
            if ip:
                try:
                    ipaddress.IPv4Address(ip)
                except ValueError:
                    self.err(f"adresse IP illisible : {ip}", *here, "networks")
            if names[k] == s["network"]:
                s["ip"], s["aliases"] = ip or s["ip"], sorted({*al, *([s["service"]] if self.inst else [])})
            else:
                s["networks"].append({"name": names[k], "ip": ip, "aliases": al})
