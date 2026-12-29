import re

from ...compose import ComposeError, Context, build, load_yaml
from ...models import Variable
from .base import Adapter, adapter, clean, https


@adapter
class CapRover(Adapter):
    format, label = "caprover", "CapRover One-Click"
    sparse = ["/public/v4/apps/*", "/public/v5/apps/*"]

    def entries(self, tree):
        return iter(tree.match(r"(?:.*/)?public/v\d/apps/[^/]+\.ya?ml"))

    def parse(self, tree, entry):
        d = load_yaml(tree.read(entry) or "")
        info = d.get("caproverOneClickApp") or {}
        key = entry.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        variables, names = {}, {"$$cap_appname": "app", "$$cap_root_domain": "${NEXUS_HOST}"}
        for v in info.get("variables") or []:
            vid = str(v["id"])
            n = re.sub(r"\W", "_", vid.removeprefix("$$cap_").lstrip("$"))
            n = n if re.match(r"[A-Za-z_]", n) else "V_" + n
            default = str(v.get("defaultValue") if v.get("defaultValue") is not None else "")
            rnd = re.fullmatch(r"\$\$cap_gen_random_hex\((\d+)\)", default)
            names[vid] = f"${{{n}}}"
            variables[n] = Variable(name=n, label=clean(v.get("label") or n, 200), description=clean(v.get("description", ""), 600), default="" if "$$cap" in default else default, type="secret" if rnd else "password" if re.search("pass|secret|token|key", n, re.I) else "text",
                                    generator="hex" if rnd else "", length=int(rnd[1]) if rnd else 32, required=not default and "empty" not in str(v.get("validRegex", "")) and bool(v.get("validRegex")))
        order = sorted(names, key=len, reverse=True)

        def rnd_hex(m):
            n = f"GENERATED_{len(variables)}"
            variables[n] = Variable(name=n, label="Secret généré", type="secret", generator="hex", length=min(int(m[1]) or 32, 512))
            return f"${{{n}}}"

        def fix(s: str) -> str:
            s = re.sub(r"\$\$cap_gen_random_hex\((\d+)\)", rnd_hex, s)
            for _ in range(2):
                for k in order:
                    s = s.replace(k, names[k])
            s = s.replace("srv-captain--", "")
            return re.sub(r"\$(?!\{|\$)", "$$$$", s)
        missing = []

        def walk(x):
            if isinstance(x, dict):
                return {fix(str(k)): walk(v) for k, v in x.items()}
            return [walk(v) for v in x] if isinstance(x, list) else fix(x) if isinstance(x, str) else x
        data = walk({"services": d.get("services") or {}})
        web = None
        for name, s in data["services"].items():
            ex = s.pop("caproverExtra", None) or {}
            if ex.get("dockerfileLines"):
                lines = [str(x).strip() for x in ex["dockerfileLines"] if str(x).strip()]
                if len(lines) == 1 and lines[0].upper().startswith("FROM "):
                    s["image"] = lines[0].split()[1]
                else:
                    missing.append(f"image à construire pour {name}")
            if not web and not ex.get("notExposeAsWebApp"):
                web = (name, int(str(ex.get("containerHttpPort") or 80)) if str(ex.get("containerHttpPort") or 80).isdigit() else 80)
        if any("$$cap" in str(v) for v in data["services"].values()):
            raise ComposeError("expression CapRover non prise en charge")
        ins = info.get("instructions") or {}
        doc = re.search(r"https?://[^\s)\]\"']+", str(info.get("documentation", "")))
        # Les volumes CapRover sont nommés d'après l'application : « app-data ».
        return build(data, Context(variables=variables, web=web), key=key, name=str(info.get("displayName") or key), description=clean(info.get("description")), website=https(doc[0]) if doc else "",
                     repository=https(doc[0]) if doc and re.match(r"https://github\.com/[^/]+/[^/]+/?$", doc[0]) else "", notes=[clean(ins["start"], 1500)] if isinstance(ins.get("start"), str) else [], missing=missing, template_url=tree.file_url(entry))
