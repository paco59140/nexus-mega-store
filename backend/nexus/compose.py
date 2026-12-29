"""Docker Compose -> manifeste NEXUS. Tout ce qui n'est pas compris est signalé, jamais ignoré en silence."""
import posixpath
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field

import yaml

from . import interp
from .models import FileSpec, Health, Manifest, MountSpec, PortSpec, ServiceSpec, Variable, WebSpec

MAX_YAML = 1_000_000
SYSTEM_PATHS = ("/proc", "/sys", "/dev", "/etc", "/var/run", "/run", "/lib", "/boot", "/root", "/usr", "/bin", "/sbin", "/var/lib/docker", "/var/log")
FILE_EXT = re.compile(r"\.(conf|cfg|ini|ya?ml|json|toml|env|sh|py|js|xml|properties|sql|crt|pem|key|txt|db|sqlite3?|html|php|cnf|lua|rb|config|template|htpasswd|cer|pub)$", re.I)
WEB_PORTS = (80, 8080, 3000, 8000, 5000, 8081, 9000, 8888, 443, 8443)
NON_WEB = {22, 25, 53, 1883, 3306, 5432, 6379, 27017, 5672, 11211, 9092, 1433, 389, 636, 143, 993, 587, 465, 110, 995}
DB_IMAGES = re.compile(r"(^|/)(postgres|postgresql|mysql|mariadb|redis|valkey|mongo|memcached|rabbitmq|elasticsearch|clickhouse-server|pgvector|minio|meilisearch|opensearch|dragonfly|keydb|zookeeper|kafka|nats|qdrant|etcd|influxdb)(:|@|$)")


class ComposeError(ValueError):
    pass


class _Loader(yaml.CSafeLoader if hasattr(yaml, "CSafeLoader") else yaml.SafeLoader):
    """YAML 1.2 : « 22:22 » n'est pas un nombre sexagésimal et « on » n'est pas un booléen."""


_Loader.yaml_implicit_resolvers = {
    k: [(t, r) for t, r in v if t not in ("tag:yaml.org,2002:int", "tag:yaml.org,2002:float", "tag:yaml.org,2002:bool", "tag:yaml.org,2002:timestamp")]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))
_Loader.add_implicit_resolver("tag:yaml.org,2002:int", re.compile(r"^(?:[-+]?(?:0|[1-9][0-9_]*)|0x[0-9a-fA-F]+)$"), list("-+0123456789"))
_Loader.add_implicit_resolver("tag:yaml.org,2002:float", re.compile(r"^[-+]?(?:\.[0-9]+|[0-9]+\.[0-9]*)(?:[eE][-+]?[0-9]+)?$"), list("-+0123456789."))


def load_yaml(text: str):
    if len(text) > MAX_YAML:
        raise ComposeError("fichier YAML trop volumineux")
    try:
        data = yaml.load(text, Loader=_Loader)  # noqa: S506 - dérivé de SafeLoader
    except (yaml.YAMLError, ValueError, RecursionError) as e:
        raise ComposeError(f"YAML invalide : {str(e)[:300]}") from e
    _bounded(data)
    return data


def _bounded(data, limit: int = 100_000) -> None:
    """Refuse les bombes d'alias : le parcours développé doit rester borné."""
    n, stack = 0, [(data, 0)]
    while stack:
        x, d = stack.pop()
        n += 1
        if n > limit or d > 60:
            raise ComposeError("structure YAML trop grande ou trop profonde")
        if isinstance(x, dict):
            stack += [(v, d + 1) for v in x.values()]
        elif isinstance(x, list):
            stack += [(v, d + 1) for v in x]


def seconds(v, default: float) -> float:
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return float(v)
    parts = re.findall(r"([\d.]+)(ms|us|h|m|s)", str(v))
    if not parts:
        try:
            return float(v)
        except ValueError:
            return default
    return sum(float(n) * {"h": 3600, "m": 60, "s": 1, "ms": .001, "us": 1e-6}[u] for n, u in parts)


def size(v) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    m = re.fullmatch(r"\s*([\d.]+)\s*([kmgt]?)i?b?\s*", str(v or ""), re.I)
    return int(float(m[1]) * 1024 ** " kmgt".index(m[2].lower() or " ")) if m else 0


def text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def argv(v) -> list[str] | None:
    if v is None:
        return None
    if isinstance(v, list):
        return [text(x) for x in v]
    try:
        return shlex.split(text(v))
    except ValueError as e:
        raise ComposeError(f"commande illisible : {e}") from e


def safe_name(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_.-]+", "-", s).strip("-._")
    return s[:60] or "service"


@dataclass
class Context:
    """Ce qu'un adaptateur sait de son format d'origine."""
    variables: dict[str, Variable] = field(default_factory=dict)
    # Variables propres à la plateforme d'origine -> texte de remplacement NEXUS.
    builtins: Callable[[str], str | None] = lambda name: None
    # Chemin d'origine -> chemin relatif au dossier de l'application, ou None.
    app_path: Callable[[str], str | None] = lambda p: None
    # Lecture d'un fichier livré avec le modèle (chemin relatif) ou None.
    read_file: Callable[[str], str | None] = lambda p: None
    list_files: Callable[[str], list[str]] = lambda p: []
    skip_services: set[str] = field(default_factory=set)
    web: tuple[str, int] | None = None
    extra_files: dict[str, str] = field(default_factory=dict)


class Normalizer:
    def __init__(self, ctx: Context):
        self.c = ctx
        self.missing: list[str] = []
        self.notes: list[str] = []
        self.files: dict[str, str] = {}
        self.templated: set[str] = set(ctx.extra_files)
        self.vars: dict[str, Variable] = dict(ctx.variables)
        self.gpu = False

    def _miss(self, msg: str) -> None:
        if msg not in self.missing:
            self.missing.append(msg)

    def _note(self, msg: str) -> None:
        if msg not in self.notes:
            self.notes.append(msg)

    def _s(self, v, where: str = "", strict: bool = False) -> str:
        """Applique les variables de plateforme et déclare les variables citées."""
        s = text(v)
        if "$" not in s:
            return s
        try:
            s = interp.rename(s, self.c.builtins)
            refs = interp.references(s)
        except interp.InterpError as e:
            self._miss(f"{where} : {e}")
            return ""
        for name, default, required in refs:
            if name.startswith("NEXUS_"):
                continue
            cur = self.vars.get(name)
            if cur is None:
                if strict and default is None:
                    self._miss(f"variable « {name} » non documentée, utilisée par {where}")
                simple = default is not None and "$" not in default
                self.vars[name] = Variable(name=name, label=name, default=default if simple else "", required=required,
                                           type="password" if re.search(r"PASS|SECRET|TOKEN|API_?KEY", name) else "text")
            elif default and not cur.default and not cur.generator and "$" not in default:
                self.vars[name] = cur.model_copy(update={"default": default})
        return s

    def _static(self, v, where: str) -> str:
        """Valeur nécessaire dès l'analyse : résolue avec les valeurs par défaut."""
        s = self._s(v, where, strict=True)
        try:
            return interp.substitute(s, lambda n: (self.vars[n].default or None) if n in self.vars else None)
        except interp.InterpError:
            return ""

    # --- éléments ----------------------------------------------------------
    def _ports(self, items, svc: str) -> list[PortSpec]:
        out = []
        for it in items or []:
            if isinstance(it, dict):
                tgt, pub, proto = self._static(it.get("target"), "un port"), self._static(it.get("published"), "un port"), it.get("protocol", "tcp")
            else:
                s = self._static(it, "un port")
                s, _, proto = s.partition("/")
                proto = proto or "tcp"
                m = re.fullmatch(r"(?:(?P<ip>\[[^\]]+\]|[\d.]+|):)?(?:(?P<pub>\d*(?:-\d+)?):)?(?P<tgt>\d+(?:-\d+)?)", s)
                if not m:
                    self._miss(f"port illisible pour {svc} : {text(it)[:60]}")
                    continue
                ip, pub, tgt = m["ip"], m["pub"] or "", m["tgt"]
                if ip and "." not in ip and "[" not in ip and not pub:
                    pub = ip
            try:
                t0, _, t1 = str(tgt).partition("-")
                p0, _, _p1 = str(pub).partition("-")
                lo, hi = int(t0), int(t1 or t0)
                if hi - lo > 100:
                    self._miss(f"plage de ports trop large pour {svc} : {tgt}")
                    continue
                for i in range(hi - lo + 1):
                    for pr in (("tcp", "udp") if str(proto) == "tcp/udp" else (str(proto).lower(),)):
                        spec = PortSpec(container=lo + i, host=int(p0) + i if p0 else None, protocol=pr)
                        if not any(o.container == spec.container and o.protocol == pr for o in out):
                            out.append(spec)
            except ValueError:
                self._miss(f"port illisible pour {svc} : {str(it)[:60]}")
        return out

    def _mount(self, it, svc: str, named: dict) -> MountSpec | None:
        if isinstance(it, dict):
            typ, src, tgt, ro = it.get("type", "volume"), text(it.get("source")), text(it.get("target")), bool(it.get("read_only"))
            if typ == "tmpfs":
                return MountSpec(kind="tmpfs", target=tgt)
        else:
            s = text(it)
            # Ne pas couper dans ${VAR:-défaut}.
            parts, depth, cur = [], 0, ""
            for i, ch in enumerate(s):
                depth += s.startswith("${", i) - (ch == "}" and depth > 0)
                if ch == ":" and not depth:
                    parts.append(cur)
                    cur = ""
                else:
                    cur += ch
            parts.append(cur)
            if len(parts) == 1:
                src, tgt, opts = "", parts[0], ""
            else:
                src, tgt, opts = parts[0], parts[1], parts[2] if len(parts) > 2 else ""
            ro = "ro" in opts.split(",")
        tgt = self._static(tgt, f"un volume de {svc}")
        if not tgt.startswith("/"):
            self._miss(f"volume illisible pour {svc} : {text(it)[:80]}")
            return None
        tgt = posixpath.normpath(tgt)
        if not src:
            return MountSpec(kind="volume", source=safe_name("anon-" + svc + tgt.replace("/", "-")).lower(), target=tgt, read_only=ro)
        src = re.sub(r"^~(?=/|$)", "./home", src)
        rel = self.c.app_path(src)
        if rel is None and not src.startswith((".", "/")) and "$" not in src:
            if src in named and isinstance(named[src], dict) and named[src].get("external"):
                self._miss(f"volume externe requis : {src}")
            return MountSpec(kind="volume", source=safe_name(src).lower(), target=tgt, read_only=ro)
        user_path = ""
        if rel is None:
            src = self._static(src, f"un volume de {svc}")
            rel = self.c.app_path(src)
        if rel is None:
            if not src:
                return None
            if src.startswith("."):
                rel = src
            elif not src.startswith("/"):
                return MountSpec(kind="volume", source=safe_name(src).lower(), target=tgt, read_only=ro)
            else:
                src = posixpath.normpath(src)
                if src == "/" or any(src == p or src.startswith(p + "/") for p in SYSTEM_PATHS):
                    return MountSpec(kind="host", source=src, target=tgt, read_only=ro)
                user_path, rel = src, "partage/" + safe_name(posixpath.basename(src))
        elif "$" in rel:
            rel = self._static(rel, f"un volume de {svc}")
        rel = posixpath.normpath(rel.lstrip("/"))
        if rel.startswith(".."):
            self._miss(f"chemin hors du modèle : {src}")
            return None
        rel = "" if rel == "." else rel
        content = self.c.extra_files.get(rel)
        if content is None and rel:
            content = self.c.read_file(rel)
        if content is not None:
            self.files[rel] = content
        elif FILE_EXT.search(tgt) and rel and not user_path:
            self._miss(f"fichier de configuration non fourni par le modèle : {rel}")
        elif rel and not user_path:
            for p in self.c.list_files(rel)[:200]:
                if p.endswith((".gitkeep", ".gitignore", ".template")):
                    continue
                data = self.c.read_file(p)
                if data is not None and len(data) < 500_000:
                    self.files[p] = data
        return MountSpec(kind="app", source=rel, target=tgt, read_only=ro, user_path=user_path)

    def _env(self, env, svc: str) -> dict[str, str]:
        out: dict[str, str] = {}
        items = env.items() if isinstance(env, dict) else [text(x).partition("=")[::2] if "=" in text(x) else (text(x), None) for x in env or []]
        for k, v in items:
            k = self._s(k).strip()
            if not k or re.search(r"[\s=]", k):
                continue
            if v is None:
                r = self.c.builtins(k)
                if r is None:
                    self._s(f"${{{k}}}" if re.fullmatch(r"[A-Za-z_]\w*", k) else "")
                    r = f"${{{k}}}"
                out[k] = r
            else:
                out[k] = self._s(v, f"la variable {k}")
        return out

    def service(self, name: str, d: dict, top: dict) -> ServiceSpec | None:
        if not isinstance(d, dict):
            raise ComposeError(f"service {name} illisible")
        if d.get("profiles"):
            self._note(f"service facultatif non installé : {name}")
            return None
        for k, why in (("extends", "héritage « extends »"), ("env_file", "fichier d'environnement externe"), ("secrets", "secrets Compose")):
            if d.get(k):
                self._miss(f"{why} requis par {name}")
        image = self._static(d.get("image"), "l'image") if d.get("image") else ""
        if not image:
            self._miss(f"image Docker absente pour {name}" + (" (construction depuis les sources)" if d.get("build") else ""))
        nm = text(d.get("network_mode"))
        if nm.startswith(("service:", "container:")):
            self._miss(f"réseau partagé avec un autre conteneur ({name})")
            nm = ""
        for k in ("pid", "ipc", "userns_mode", "uts"):
            if text(d.get(k)) == "host":
                self._miss(f"accès direct au système hôte requis par {name} ({k}: host)")
        deploy = d.get("deploy") or {}
        res = deploy.get("resources") or {}
        for dev in (res.get("reservations") or {}).get("devices") or []:
            if "gpu" in text(dev):
                self.gpu = True
        if d.get("runtime") == "nvidia" or d.get("gpus"):
            self.gpu = True
        hc = None
        h = d.get("healthcheck")
        if isinstance(h, dict) and h.get("test") and not h.get("disable"):
            t = h["test"]
            hc = Health(test=[self._s(x, "le test de santé") for x in t] if isinstance(t, list) else ["CMD-SHELL", self._s(t, "le test de santé")],
                        interval=seconds(h.get("interval"), 30), timeout=seconds(h.get("timeout"), 30),
                        retries=int(self._static(h.get("retries") or 3, "le test de santé") or 3), start_period=seconds(h.get("start_period"), 0))
        dep = d.get("depends_on") or {}
        deps = {x: "service_started" for x in dep} if isinstance(dep, list) else {k: (v or {}).get("condition", "service_started") for k, v in dep.items() if (v or {}).get("required", True)}
        mounts = [m for m in (self._mount(v, name, top.get("volumes") or {}) for v in d.get("volumes") or []) if m]
        for t in [d["tmpfs"]] if isinstance(d.get("tmpfs"), str) else d.get("tmpfs") or []:
            mounts.append(MountSpec(kind="tmpfs", target=text(t).split(":")[0]))
        for c in d.get("configs") or []:
            src = c if isinstance(c, str) else c.get("source")
            conf = (top.get("configs") or {}).get(src) or {}
            if "content" in conf:
                rel = f"configs/{safe_name(src)}"
                self.files[rel] = self._s(conf["content"], f"la configuration {src}")
                self.templated.add(rel)
                mounts.append(MountSpec(kind="app", source=rel, target=(c.get("target") if isinstance(c, dict) else None) or f"/{src}", read_only=True))
            else:
                self._miss(f"configuration externe requise : {src}")
        seen, uniq = set(), []
        for m in mounts:
            if m.target not in seen:
                seen.add(m.target)
                uniq.append(m)
        ul = {k: ([int(v["soft"]), int(v["hard"])] if isinstance(v, dict) else [int(v)]) for k, v in (d.get("ulimits") or {}).items()}
        sysctls = d.get("sysctls") or {}
        if isinstance(sysctls, list):
            sysctls = dict(text(x).split("=", 1) for x in sysctls)
        eh = d.get("extra_hosts") or []
        eh = [f"{k}:{v}" for k, v in eh.items()] if isinstance(eh, dict) else [text(x).replace("=", ":", 1) for x in eh]
        restart = text(d.get("restart")).split(":")[0]
        if "$" in restart or restart not in ("no", "always", "unless-stopped", "on-failure"):
            restart = "unless-stopped"
        cn = self._static(d["container_name"], "le nom du conteneur") if d.get("container_name") else ""
        aliases = {name, cn}
        for n in (d.get("networks") or {}).values() if isinstance(d.get("networks"), dict) else []:
            aliases |= set((n or {}).get("aliases") or [])
            if (n or {}).get("ipv4_address"):
                self._note("adresse IP fixe du modèle ignorée ; les services se joignent par leur nom")
        mem = size(self._static((res.get("limits") or {}).get("memory") or d.get("mem_limit") or 0, "la mémoire"))
        return ServiceSpec(
            name=safe_name(name), image=image or "absente", command=[self._s(x, "la commande") for x in argv(d.get("command")) or []] if d.get("command") else None,
            entrypoint=[self._s(x, "le point d'entrée") for x in argv(d.get("entrypoint")) or []] if d.get("entrypoint") else None,
            environment=self._env(d.get("environment"), name), ports=self._ports(d.get("ports"), name) if nm != "host" else [], mounts=uniq,
            depends_on={safe_name(k): v for k, v in deps.items() if k not in self.c.skip_services}, aliases=sorted(a for a in aliases if a and "$" not in a),
            healthcheck=hc, restart=restart, network_mode=nm if nm in ("host", "none") else "", user=self._static(d.get("user"), "l'utilisateur") if d.get("user") is not None else "",
            working_dir=text(d.get("working_dir")), hostname=self._static(d.get("hostname"), "le nom d'hôte") if d.get("hostname") else "",
            privileged=self._static(d.get("privileged"), "le mode privilégié") == "true",
            cap_add=[text(x) for x in d.get("cap_add") or []], cap_drop=[text(x) for x in d.get("cap_drop") or []],
            devices=[self._static(x, "un périphérique") if isinstance(x, str) else f"{x.get('source')}:{x.get('target')}" for x in d.get("devices") or []],
            security_opt=[text(x) for x in d.get("security_opt") or []], sysctls={k: text(v) for k, v in sysctls.items()}, ulimits=ul, extra_hosts=[self._s(x, "un hôte") for x in eh],
            shm_size=size(d.get("shm_size")), memory=mem, init=bool(d.get("init")), read_only=bool(d.get("read_only")), tty=bool(d.get("tty")), stdin_open=bool(d.get("stdin_open")),
        )

    def run(self, data: dict) -> tuple[list[ServiceSpec], WebSpec | None]:
        if not isinstance(data, dict) or not isinstance(data.get("services"), dict) or not data["services"]:
            raise ComposeError("aucun service dans ce fichier Compose")
        if len(data["services"]) > 60:
            raise ComposeError("trop de services")
        out = []
        for name, d in data["services"].items():
            if name in self.c.skip_services:
                continue
            try:
                s = self.service(text(name), d, data)
            except (AttributeError, TypeError, ValueError, KeyError) as e:
                if isinstance(e, ComposeError):
                    raise
                raise ComposeError(f"service {name} invalide : {str(e)[:200]}") from e
            if s:
                out.append(s)
        names = {s.name for s in out}
        if not out:
            raise ComposeError("aucun service installable")
        for s in out:
            for dep in list(s.depends_on):
                if dep not in names:
                    del s.depends_on[dep]
        order(out)
        return out, self._web(out)

    def _web(self, services: list[ServiceSpec]) -> WebSpec | None:
        if self.c.web:
            svc, port = self.c.web
            s = next((x for x in services if x.name == safe_name(svc)), None)
            if s:
                if s.network_mode != "host" and not any(p.container == port and p.protocol == "tcp" for p in s.ports):
                    s.ports.insert(0, PortSpec(container=port))
                return WebSpec(service=s.name, port=port, scheme="https" if port in (443, 8443, 9443) else "http")
        best = None
        for s in services:
            for i, p in enumerate(s.ports):
                if p.protocol != "tcp" or p.container in NON_WEB:
                    continue
                rank = (bool(DB_IMAGES.search(s.image)), WEB_PORTS.index(p.container) if p.container in WEB_PORTS else 50, i)
                if best is None or rank < best[0]:
                    best = (rank, s.name, p.container)
        return WebSpec(service=best[1], port=best[2], scheme="https" if best[2] in (443, 8443, 9443) else "http") if best else None


def order(services: list[ServiceSpec]) -> list[ServiceSpec]:
    """Ordre de démarrage ; refuse les cycles."""
    by, out, state = {s.name: s for s in services}, [], {}

    def visit(n: str) -> None:
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            raise ComposeError("dépendances circulaires entre services")
        state[n] = 1
        for d in by[n].depends_on:
            if d in by:
                visit(d)
        state[n] = 2
        out.append(by[n])

    for s in services:
        visit(s.name)
    return out


def build(data: dict, ctx: Context, **meta) -> Manifest:
    n = Normalizer(ctx)
    services, web = n.run(data)
    used: set[str] = set()

    def scan(s: str) -> None:
        try:
            used.update(x[0] for x in interp.references(s))
        except interp.InterpError:
            pass
    for s in services:
        for v in [*s.environment.values(), *(s.command or []), *(s.entrypoint or []), *(s.healthcheck.test if s.healthcheck else []), *s.extra_hosts]:
            scan(v)
    for k in n.templated & n.files.keys():
        used.update(x for x in re.findall(r"\$\{(\w+)\}", n.files[k]) if x in n.vars)
    todo = list(used)
    while todo:  # variables citées par la valeur par défaut d'une autre
        v = n.vars.get(todo.pop())
        if v and "$" in v.default:
            new = {x[0] for x in interp.references(v.default)} - used
            used |= new
            todo += new
            for x in new:
                if x not in n.vars and not x.startswith("NEXUS_"):
                    n.vars[x] = Variable(name=x, label=x)
    return Manifest(
        services=services, web=web, variables=[v for k, v in n.vars.items() if k in used],
        files=[FileSpec(path=k, content=v, interpolate=k in n.templated) for k, v in n.files.items()], requires_gpu=n.gpu,
        missing=n.missing + meta.pop("missing", []), notes=n.notes + meta.pop("notes", []), **meta)
