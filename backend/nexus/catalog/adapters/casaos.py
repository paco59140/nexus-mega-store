from ...compose import ComposeError, Context, build, load_yaml
from .base import Adapter, adapter, clean, https, reader

BUILTIN = {"TZ": "${NEXUS_TZ}", "PUID": "${NEXUS_UID}", "PGID": "${NEXUS_GID}", "AppID": "casa-app", "default_username": "admin", "default_pwd": "casaos"}


def app_path(p: str) -> str | None:
    p = p.replace("${AppID}", "casa-app").replace("$AppID", "casa-app")
    if p.startswith("/DATA/AppData/"):
        return "/".join(p[len("/DATA/AppData/"):].split("/")[1:]) or "."
    return None


def loc(v, *langs) -> str:
    if isinstance(v, dict):
        low = {str(k).lower().replace("-", "_"): x for k, x in v.items()}
        return next((str(low[k]) for k in langs if low.get(k)), "")
    return str(v or "") if langs and langs[0].startswith("en") else ""


@adapter
class CasaOS(Adapter):
    format, label = "casaos", "CasaOS"
    sparse = ["/Apps/*/docker-compose.yml", "/Apps/*/docker-compose.yaml"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?Apps/[^/]+/docker-compose\.ya?ml"))

    def parse(self, tree, entry):
        base = entry.rsplit("/", 1)[0]
        data = load_yaml(tree.read(entry) or "")
        if not isinstance(data, dict):
            raise ComposeError("fichier Compose vide")
        x = data.get("x-casaos") or {}
        web = None
        try:
            pm, main = str(x.get("port_map") or ""), x.get("main")
            for p in data["services"][main].get("ports") or []:
                pub, tgt = (str(p.get("published")), p.get("target")) if isinstance(p, dict) else str(p).split("/")[0].split(":")[-2:]
                if pub == pm:
                    web = (main, int(tgt))
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        ctx = Context(builtins=BUILTIN.get, app_path=app_path, web=web, **reader(tree, base))
        image = str((data["services"].get(x.get("main")) or {}).get("image", ""))
        m = build(data, ctx, key=str(data.get("name") or base.rsplit("/", 1)[-1]), name=loc(x.get("title"), "en_us", "en_gb", "en") or base.rsplit("/", 1)[-1],
                  description=clean(loc(x.get("description"), "en_us", "en_gb", "en")), description_fr=clean(loc(x.get("description"), "fr_fr", "fr")),
                  categories=[str(x.get("category", ""))], version=image.rsplit(":", 1)[-1] if ":" in image else "", publisher=str(x.get("developer") or x.get("author") or ""),
                  website=https(x.get("website")), repository=https(x.get("repo") or x.get("repository")), logo=https(x.get("icon")),
                  architectures=[str(a) for a in x.get("architectures") or []], template_url=tree.file_url(base))
        if m.web:
            if x.get("scheme") in ("http", "https"):
                m.web.scheme = x["scheme"]
            if isinstance(x.get("index"), str) and x["index"].startswith("/"):
                m.web.path = x["index"]
        return m
