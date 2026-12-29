import re

from ...compose import ComposeError, Context, build, load_yaml
from ...models import Variable
from .base import Adapter, Skip, adapter, as_list, clean, https, reader


def ver(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4]) or (0,)


@adapter
class OnePanel(Adapter):
    format, label = "onepanel", "1Panel App Store"
    sparse = ["/apps/*/data.yml", "/apps/*/README_en.md", "/apps/*/*/data.yml", "/apps/*/*/docker-compose.yml", "/apps/*/*/scripts/*", "/apps/*/*/conf/**", "/apps/*/*/config/**"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?apps/[^/]+/data\.yml"))

    def parse(self, tree, entry):
        base = entry.rsplit("/", 1)[0]
        top = load_yaml(tree.read(entry) or "")
        p = top.get("additionalProperties") or {}
        if p.get("type") in ("runtime", "php", "node", "java", "go", "python", "dotnet"):
            raise Skip  # environnements d'exécution, pas des applications
        versions = sorted((x.split("/")[-2] for x in tree.paths() if x.startswith(base + "/") and x.count("/") == base.count("/") + 2 and x.endswith("/docker-compose.yml")), key=ver)
        if not versions:
            raise ComposeError("aucune version")
        v = versions[-1]
        form = ((load_yaml(tree.read(f"{base}/{v}/data.yml") or "") or {}).get("additionalProperties") or {}).get("formFields") or []
        variables, missing = {}, []
        for f in form:
            n, t = str(f.get("envKey")), f.get("type")
            if t in ("apps", "service"):
                missing.append(f"service externe requis : {clean(f.get('labelEn') or n, 80)}")
            opts = [str(x.get("value")) for x in as_list(f.get("values")) if isinstance(x, dict)]
            d = f.get("default")
            variables[n] = Variable(name=n, label=clean(f.get("labelEn") or n, 200), required=bool(f.get("required")) and not f.get("random"), default="" if d is None or f.get("random") else str(d), options=opts,
                                    type="secret" if f.get("random") else "select" if opts else {"password": "password", "number": "number"}.get(t, "text"), generator="alnum" if f.get("random") else "", length=20)
        if any(x.startswith(f"{base}/{v}/scripts/") and x.endswith(("init.sh",)) for x in tree.paths()):
            missing.append("script d'initialisation 1Panel non exécuté")
        data = load_yaml(tree.read(f"{base}/{v}/docker-compose.yml") or "")
        ctx = Context(variables=variables, builtins=lambda n: {"CONTAINER_NAME": "app-principal", "HOST_IP": "", "TZ": "${NEXUS_TZ}", "CPUS": "0", "MEMORY_LIMIT": "0"}.get(n) if n not in variables else None, **reader(tree, f"{base}/{v}"))
        desc = p.get("description") if isinstance(p.get("description"), dict) else {}
        return build(data, ctx, key=str(p.get("key") or base.rsplit("/", 1)[-1]), name=str(p.get("name") or top.get("name")), description=clean(desc.get("en") or p.get("shortDescEn")), description_fr=clean(desc.get("fr", "")),
                     categories=[str(x) for x in as_list(p.get("tags"))], version=v, website=https(p.get("website")), repository=https(p.get("github")), architectures=[str(a) for a in as_list(p.get("architectures"))], min_memory=int(p.get("memoryRequired") or 0) * 1024 * 1024,
                     missing=missing, template_url=tree.file_url(f"{base}/{v}"))
