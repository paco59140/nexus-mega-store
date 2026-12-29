import json
import re

from ...compose import ComposeError, Context, build
from ...models import Variable
from .base import Adapter, adapter, as_list, clean, https


def render(s: str, ctx: dict[str, str]) -> str:
    """Conditions {if Context.x}…{else}…{/if} de Cosmos, évaluées avec les valeurs par défaut du formulaire."""
    rx = re.compile(r"\{if ([^{}]+)\}((?:(?!\{if ).)*?)(?:\{else\}((?:(?!\{if ).)*?))?\{/if\}", re.S)

    def cond(e: str) -> bool:
        e = e.strip()
        neg = e.startswith("!")
        v = ctx.get(e.lstrip("!").removeprefix("Context."), "")
        return (v not in ("", "false")) != neg
    for _ in range(50):
        new = rx.sub(lambda m: m[2] if cond(m[1]) else (m[3] or ""), s)
        if new == s:
            break
        s = new
    return s


def tolerant(s: str) -> dict:
    """Virgules finales et doubles virgules laissées par les conditions."""
    out, i, in_str = [], 0, False
    while i < len(s):
        ch = s[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < len(s):
                out.append(s[i + 1])
                i += 1
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif ch == ",":
            m = re.match(r"\s*([,\]}])", s[i + 1:])
            if not m:
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return json.loads("".join(out), strict=False)


@adapter
class Cosmos(Adapter):
    format, label = "cosmos", "Cosmos Cloud"
    sparse = ["/servapps/*/cosmos-compose.json", "/servapps/*/description.json"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?servapps/[^/]+/cosmos-compose\.json"))

    def parse(self, tree, entry):
        base = entry.rsplit("/", 1)[0]
        folder = base.rsplit("/", 1)[-1]
        raw = tree.read(entry) or ""
        d = json.loads(tree.read(f"{base}/description.json") or "{}", strict=False)
        # Le formulaire précède les conditions : première passe pour les valeurs initiales.
        form: list[dict] = []
        m0 = re.search(r'"form"\s*:\s*\[', raw)
        if m0:
            depth, i = 1, m0.end()
            while i < len(raw) and depth:
                depth += (raw[i] == "[") - (raw[i] == "]")
                i += 1
            try:
                form = tolerant(render("[" + raw[m0.end():i], {}))
            except ValueError:
                raise ComposeError("formulaire Cosmos illisible") from None
        values = {f["name"]: ("true" if f.get("initialValue") is True else str(f.get("initialValue") or "").replace("{DefaultDataPath}", "/cosmos-data")) for f in form if f.get("name")}
        data = tolerant(render(raw, values))
        variables = {}
        for f in form:
            n = f.get("name")
            if not n or f.get("type") in ("info", "warning", "error", "hostname", "container", "container-full"):
                continue
            opts = [str(o[0] if isinstance(o, list) else o) for o in f.get("options") or []]
            variables[n] = Variable(name=n, label=clean(f.get("label") or n, 200), default=values[n], options=opts, type="select" if opts else "password" if f.get("type") == "password" else "bool" if f.get("type") == "checkbox" else "text")
        secrets: dict[str, Variable] = {}

        def fix(s: str) -> str:
            s = s.replace("$", "$$")
            s = s.replace("{ServiceName}", "cosmosapp").replace("{StaticServiceName}", "cosmosapp").replace("{DefaultDataPath}", "/cosmos-data")
            s = re.sub(r"\{Hostnames\.[\w.\-]+\.host(name)?\}", "${NEXUS_APP_HOSTPORT}", s)
            s = s.replace("{RootProtocol}", "http").replace("{RootHostname}", "${NEXUS_HOST}")

            def pw(m):
                n = f"PASSWORD_{m[1]}"
                secrets[n] = Variable(name=n, label=f"Secret généré {int(m[1]) + 1}", type="secret", generator="alnum", length=24)
                return f"${{{n}}}"
            s = re.sub(r"\{Passwords\.(\d+)\}", pw, s)
            s = re.sub(r"\{Context\.(\w+)\}", lambda m: f"${{{m[1]}}}", s)
            return re.sub(r"^TZ=auto$", "TZ=${NEXUS_TZ}", s)

        def walk(x):
            if isinstance(x, dict):
                return {fix(str(k)): "${NEXUS_TZ}" if k == "TZ" and v == "auto" else walk(v) for k, v in x.items()}
            return [walk(v) for v in x] if isinstance(x, list) else fix(x) if isinstance(x, str) else x
        data = walk(data)
        # Une valeur initiale peut elle-même citer un secret : sans cela, « {Passwords.0} » deviendrait le mot de passe réel.
        for v in variables.values():
            if re.search(r"\{[A-Z]", v.default):
                v.default = fix(v.default)
                if "${PASSWORD_" in v.default:
                    v.type = "password"
        web, left = None, re.search(r"\{[A-Z][A-Za-z.]+\}", json.dumps(data.get("services") or {}).replace("${", "<"))
        missing = [f"expression Cosmos non prise en charge : {left[0]}"] if left else []
        for name, s in (data.get("services") or {}).items():
            for r in s.get("routes") or []:
                t = re.search(r":(\d+)", str(r.get("target", "")).split("//")[-1])
                if t and not web and r.get("mode", "SERVAPP") == "SERVAPP":
                    web = (name, int(t[1]))
            if s.get("post_install") or s.get("PostInstall"):
                missing.append(f"script d'après-installation non exécuté : {name}")
            if isinstance(s.get("depends_on"), dict):
                s["depends_on"] = {k: v if isinstance(v, dict) else {} for k, v in s["depends_on"].items()}
            if s.get("UID") and not s.get("user") and not any("PUID" in str(e) for e in as_list(s.get("environment"))):
                pass
        ctx = Context(variables={**variables, **secrets}, app_path=lambda p: p[len("/cosmos-data"):].lstrip("/") or "." if p.startswith("/cosmos-data") else None, web=web)
        img = (d.get("image") or [""])[0] if isinstance(d.get("image"), list) else ""
        m = build(data, ctx, key=folder.lower(), name=str(d.get("name") or folder), description=clean(d.get("longDescription") or d.get("description")), categories=[str(t) for t in as_list(d.get("tags"))],
                  repository=https(d.get("repository")), architectures=[str(a) for a in as_list(d.get("supported_architectures"))], logo=https(img), missing=missing, template_url=tree.file_url(base))
        for s in m.services:
            s.name = s.name.replace("cosmosapp", re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-") or "app")
            s.depends_on = {k.replace("cosmosapp", re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-") or "app"): v for k, v in s.depends_on.items()}
        if m.web:
            m.web.service = m.web.service.replace("cosmosapp", re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-") or "app")
        return m
