import json
import re

from ...compose import ComposeError, Context, build, load_yaml, safe_name
from ...models import Manifest, Variable
from .base import Adapter, Skip, adapter, as_list, clean, https

REPO = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?(?:#.*)?$")


def variables(env) -> dict[str, Variable]:
    out = {}
    for e in env or []:
        n = str(e.get("name", "")).strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", n):
            continue
        opts = [str(o.get("value")) for o in e.get("select") or []]
        default = next((str(o.get("value")) for o in e.get("select") or [] if o.get("default")), str(e.get("default") if e.get("default") is not None else e.get("set") or ""))
        label = clean(e.get("label") or n, 200)
        out[n] = Variable(name=n, label=label, description=clean(e.get("description", ""), 600), default=default, options=opts, required="(required)" in label.lower(),
                          type="select" if opts else "password" if re.search(r"PASS|SECRET|TOKEN", n) else "text")
    return out


@adapter
class Portainer(Adapter):
    """templates.json v2/v3. Les stacks sont lues dans leur dépôt d'origine, préchargé dans l'arborescence sous _stacks/."""
    format, label = "portainer", "Portainer Templates"
    sparse = ["*template*.json", "portainer*.json", "/stacks/**", "/sources/stacks/**"]

    def _load(self, tree):
        """Le fichier principal, sinon le plus complet : certains dépôts en publient un par architecture."""
        def read(p):
            try:
                d = json.loads(tree.read(p) or "[]")
            except ValueError:
                return []
            d = d.get("templates") if isinstance(d, dict) else d
            return [t for t in d if isinstance(t, dict)] if isinstance(d, list) else []
        if tree.read("templates.json"):
            d = json.loads(tree.read("templates.json"))
            return d["templates"] if isinstance(d, dict) else d
        found = [(len(t), p, t) for p in tree.match(r"(?:.*/)?[\w.-]*(?:template|portainer)[\w.-]*\.json") if (t := read(p))]
        return max(found, key=lambda x: x[0])[2] if found else []

    def entries(self, tree):
        self._cache = (id(tree), self._load(tree))
        return iter(str(i) for i in range(len(self._cache[1])))

    def stacks(self, tree) -> set[tuple[str, str]]:
        """(dépôt GitHub, fichier) nécessaires aux entrées de type stack."""
        out = set()
        for t in self._load(tree):
            r = t.get("repository") or {}
            m = REPO.match(str(r.get("url", "")))
            if t.get("type") == 3 and m and r.get("stackfile"):
                out.add((f"{m[1]}/{m[2]}", str(r["stackfile"]).lstrip("/")))
        return out

    def parse(self, tree, entry):
        cache = getattr(self, "_cache", (0, []))
        t = (cache[1] if cache[0] == id(tree) else self._load(tree))[int(entry)]
        if t.get("type") == 2 or t.get("platform") == "windows":
            raise Skip
        title = str(t["title"])
        env = variables(t.get("env"))
        note = clean(t.get("note", ""), 1500)
        desc = clean(t.get("description", ""))
        src = re.search(r"Source: (https?://\S+)", desc)
        meta = dict(key=re.sub(r"[^a-z0-9]+", "-", str(t.get("name") or title).lower()).strip("-"), name=title, description=desc, categories=[str(c) for c in as_list(t.get("categories"))],
                    logo=https(t.get("logo")), repository=https(src[1]) if src else "", notes=[note] if note else [])
        if t.get("type") == 3:
            r = t.get("repository") or {}
            m = REPO.match(str(r.get("url", "")))
            path = str(r.get("stackfile", "")).lstrip("/")
            raw = None
            if m:
                raw = tree.read(f"_stacks/{m[1]}/{m[2]}/{path}".lower()) or tree.read(f"_stacks/{m[1]}/{m[2]}/{path}") or tree.read(path)
                meta["template_url"] = f"https://github.com/{m[1]}/{m[2]}/blob/HEAD/{path}"
            if not raw:
                return Manifest(**{**meta, "missing": ["fichier de stack introuvable dans son dépôt d'origine"]})
            base = path.rsplit("/", 1)[0] if "/" in path else ""

            def read(p, m=m, base=base):
                return tree.read(f"_stacks/{m[1]}/{m[2]}/{base}/{p}".lower().replace("//", "/"))
            data = load_yaml(raw)
            return build(data, Context(variables=env, read_file=read, builtins={"TZ": "${NEXUS_TZ}"}.get if "TZ" not in env else (lambda n: None)), **meta)
        if not t.get("image"):
            raise ComposeError("image absente")
        svc = safe_name(meta["key"] or "app")
        if t.get("registry"):
            t = {**t, "image": f"{t['registry'].rstrip('/')}/{t['image']}"}
        d = {"image": t["image"], "environment": {n: f"${{{n}}}" for n in env}, "ports": [p for p in t.get("ports") or []], "privileged": bool(t.get("privileged")), "restart": t.get("restart_policy"),
             "volumes": [f"{v['bind']}:{v['container']}{':ro' if v.get('readonly') else ''}" if v.get("bind") else v["container"] for v in t.get("volumes") or [] if v.get("container")]}
        if t.get("command"):
            d["command"] = t["command"]
        if t.get("hostname"):
            d["hostname"] = t["hostname"]
        if t.get("network") == "host":
            d["network_mode"] = "host"
        elif t.get("network") not in (None, "", "bridge"):
            meta["notes"].append(f"réseau d'origine ignoré : {t['network']}")
        rx = re.compile(r"^(?:/portainer/Files/AppData(?:/Config)?|!config|/docker|/opt/appdata|/volume1/docker|/srv/[^/]*)/[^/]+(?:/(.*))?$", re.I)
        return build({"services": {svc: d}}, Context(variables=env, app_path=lambda p: (rx.match(p)[1] or "data") if rx.match(p) else None), **meta)
