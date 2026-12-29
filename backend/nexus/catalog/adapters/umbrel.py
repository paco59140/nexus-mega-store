from ...compose import Context, build, load_yaml
from ...models import Variable
from .base import Adapter, adapter, as_list, clean, https, reader

BUILTIN = {"DEVICE_DOMAIN_NAME": "${NEXUS_HOST}", "DEVICE_HOSTNAME": "${NEXUS_HOST}", "APP_DOMAIN": "${NEXUS_HOST}", "APP_PASSWORD": "${APP_PASSWORD}", "APP_SEED": "${APP_SEED}"}


def app_path(p: str) -> str | None:
    if p.startswith("${APP_DATA_DIR}"):
        return p[len("${APP_DATA_DIR}"):].lstrip("/") or "."
    if p.startswith("${UMBREL_ROOT}/data/storage"):
        return "partage/" + p.rsplit("/", 1)[-1]
    return None


@adapter
class Umbrel(Adapter):
    format, label = "umbrel", "Umbrel"
    sparse = ["/*/umbrel-app.yml", "/*/docker-compose.yml", "/*/data/**"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?[^/]+/umbrel-app\.yml"))

    def parse(self, tree, entry):
        base = entry.rsplit("/", 1)[0]
        a = load_yaml(tree.read(entry) or "")
        data = load_yaml(tree.read(f"{base}/docker-compose.yml") or "")
        key = str(a["id"])
        proxy = ((data.get("services") or {}).get("app_proxy") or {}).get("environment") or {}
        if isinstance(proxy, list):
            proxy = dict(str(x).split("=", 1) for x in proxy)
        web = None
        host = str(proxy.get("APP_HOST", ""))
        for name in data.get("services") or {}:
            if host in (name, f"{key}_{name}_1", f"{key}-{name}-1") and str(proxy.get("APP_PORT", "")).isdigit():
                web = (name, int(proxy["APP_PORT"]))
        ctx = Context(
            variables={"APP_PASSWORD": Variable(name="APP_PASSWORD", label="Mot de passe de l'application", type="secret", generator="alnum", length=24),
                       "APP_SEED": Variable(name="APP_SEED", label="Graine secrète", type="secret", generator="hex", length=64)},
            builtins=lambda n: None if n in ("APP_PASSWORD", "APP_SEED") else BUILTIN.get(n),
            app_path=app_path, **reader(tree, base), skip_services={"app_proxy", "tor", "tor_server"}, web=web)
        missing = [f"dépend d'une autre application Umbrel : {d}" for d in as_list(a.get("dependencies"))]
        m = build(data, ctx, key=key, name=str(a["name"]), description=clean(a.get("description") or a.get("tagline")), categories=[str(a.get("category", ""))],
                  version=str(a.get("version", "")), publisher=str(a.get("developer", "")), website=https(a.get("website")), repository=https(a.get("repo")),
                  logo=https(a.get("icon")), deprecated=bool(a.get("disabled")), template_url=tree.file_url(base), missing=missing)
        # exports.sh définit des variables propres à Umbrel que nous n'exécutons pas.
        for v in [v for v in m.variables if v.name.startswith("APP_") and v.name not in ("APP_PASSWORD", "APP_SEED") and not v.default]:
            m.missing.append(f"variable fournie seulement par Umbrel : {v.name}")
        for s in m.services:
            s.aliases = sorted({*s.aliases, f"{key}_{s.name}_1", f"{key}-{s.name}-1"})
            for p in s.ports:
                if m.web and s.name == m.web.service and p.container == m.web.port and not p.host and str(a.get("port", "")).isdigit():
                    p.host = int(a["port"])
        if m.web and isinstance(a.get("path"), str) and a["path"].startswith("/"):
            m.web.path = a["path"]
        return m
