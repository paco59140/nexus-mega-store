import re

from ...compose import Context, build, load_yaml
from ...models import Variable
from .base import Adapter, Skip, adapter, clean, https


def magic(name: str, made: dict[str, Variable]) -> str | None:
    """Variables SERVICE_* de Coolify : identifiants et adresses générés."""
    m = re.fullmatch(r"SERVICE_(URL|FQDN|USER|PASSWORD|HEX|BASE64|REALBASE64)_(.+)", name)
    if not m:
        return None
    kind, rest = m[1], m[2]
    if kind in ("URL", "FQDN"):
        return "${NEXUS_APP_URL}" if kind == "URL" else "${NEXUS_APP_HOSTPORT}"
    n = re.match(r"(\d+)_", rest)
    length = int(n[1]) if n else 32
    if kind == "USER":
        length = 16
    gen = {"HEX": "hex", "BASE64": "alnum", "REALBASE64": "base64"}.get(kind, "alnum")
    made[name] = Variable(name=name, label=rest.replace("_", " ").title(), type="secret", generator=gen, length=min(max(length, 1), 512))
    return f"${{{name}}}"


@adapter
class Coolify(Adapter):
    format, label = "coolify", "Coolify Templates"
    sparse = ["/templates/compose/*"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?templates/compose/[^/]+\.ya?ml"))

    def parse(self, tree, entry):
        raw = tree.read(entry) or ""
        head = dict(re.findall(r"^#\s*(\w+)\s*:\s*(.+?)\s*$", raw, re.M))
        if head.get("ignore") == "true":
            raise Skip
        key = entry.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        data = load_yaml(raw)
        made: dict[str, Variable] = {}
        web, files = None, {}
        for name, s in (data.get("services") or {}).items():
            env = s.get("environment") or []
            keys = [str(x).split("=")[0] for x in env] if isinstance(env, list) else list(env)
            for k in keys:
                m = re.fullmatch(r"SERVICE_(?:URL|FQDN)_.+?_(\d+)", k)
                if m and not web:
                    web = (name, int(m[1]))
            # « volumes » peut contenir le fichier lui-même (content).
            vols = []
            for v in s.get("volumes") or []:
                if isinstance(v, dict) and "content" in v:
                    rel = re.sub(r"^(\./)+", "", str(v.get("source", "")))
                    files[rel] = re.sub(r"\$\{?(SERVICE_\w+)\}?", lambda m: magic(m[1], made) or "", str(v["content"]))
                vols.append(v)
            s["volumes"] = vols
        if not web and head.get("port", "").isdigit() and data.get("services"):
            web = (next(iter(data["services"])), int(head["port"]))
        ctx = Context(builtins=lambda n: magic(n, made), app_path=lambda p: p[2:] or "." if p.startswith("./") else None, extra_files=files, web=web)
        ctx.variables = made  # partagé : rempli pendant la normalisation
        from ...compose import Normalizer
        probe = Normalizer(ctx)
        probe.run(load_yaml(raw)) if not files else None
        ctx.variables = dict(made)
        doc = https(head.get("documentation", "").split("?")[0])
        return build(data, ctx, key=key, name=key.replace("-", " ").title(), description=clean(head.get("slogan")), categories=[c.strip() for c in (head.get("category", "") + "," + head.get("tags", "")).split(",") if c.strip()],
                     website=doc if "github.com" not in doc else "", repository=doc if re.match(r"https://github\.com/[^/]+/[^/]+$", doc) else "", template_url=tree.file_url(entry))
