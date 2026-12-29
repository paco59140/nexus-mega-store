"""NEXUS AUTO NETWORK : qui parle à qui, sur quel port, et avec quelle preuve. Rien n'est ouvert sans raison écrite dans le modèle."""
import ipaddress
import re

# Port d'écoute documenté des images de service les plus courantes.
KNOWN = [(r"immich-machine-learning", 3003, "ai"), (r"postgres|postgis|timescale|pgvector|supabase/postgres|cockroach", 5432, "database"), (r"mysql|mariadb|percona", 3306, "database"), (r"mongo", 27017, "database"), (r"redis|valkey|keydb|dragonfly", 6379, "cache"), (r"memcached", 11211, "cache"),
         (r"rabbitmq", 5672, "queue"), (r"\bnats\b", 4222, "queue"), (r"kafka|redpanda", 9092, "queue"), (r"elasticsearch|opensearch(?!-dash)", 9200, "search"), (r"meilisearch", 7700, "search"), (r"typesense", 8108, "search"),
         (r"clickhouse", 8123, "database"), (r"influxdb", 8086, "database"), (r"minio", 9000, "storage"), (r"chroma", 8000, "database"), (r"qdrant", 6333, "database"), (r"weaviate", 8080, "database"), (r"ollama", 11434, "ai"), (r"mailhog|mailpit", 1025, "mail")]
SCHEMES = {"postgres": 5432, "postgresql": 5432, "mysql": 3306, "mariadb": 3306, "mongodb": 27017, "redis": 6379, "rediss": 6379, "amqp": 5672, "nats": 4222, "http": 80, "https": 443, "clickhouse": 9000, "memcached": 11211}
MAIL = {25, 465, 587, 2525}


def role(image: str) -> tuple[int | None, str]:
    repo = image.split("@")[0].lower()
    for rx, port, kind in KNOWN:
        if re.search(rx, repo):
            return port, kind
    return None, "app"


def analyse(services: list[dict], depends: dict, files: list[dict], exposed: dict[str, list[str]] | None = None) -> dict:
    """services : conteneurs résolus du plan. exposed : ports déclarés par les images téléchargées, {image: ['5432/tcp']}."""
    exposed = exposed or {}
    alias = {a.lower(): s["service"] for s in services for a in {s["service"], *s["aliases"], s["name"], s["hostname"]} if a}
    by = {s["service"]: s for s in services}
    flows: dict[tuple[str, str, str, int], dict] = {}
    notes, internet_ports = [], set()

    def add(a: str, b: str, port: int, why: str, proof: str, proto: str = "tcp") -> None:
        if a != b and by[a]["network"] and by[b]["network"] and 1 <= port <= 65535:
            flows.setdefault((a, b, proto, port), {"source": a, "target": b, "protocol": proto, "port": port, "why": why, "proof": proof})

    def default_ports(t: dict) -> tuple[list[int], str]:
        """Port par défaut d'un service, de la preuve la plus solide à la plus faible."""
        p = role(t["image"])[0]
        img = sorted({int(x.split("/")[0]) for x in exposed.get(t["image"], []) if x.endswith("/tcp")})
        if p and (p in img or not img):
            return [p], "port documenté de l'image"
        if 0 < len(img) <= 4:
            return img, "ports déclarés par l'image"
        mine = sorted({x["container"] for x in t["ports"] if x["protocol"] == "tcp"})
        return (mine[:4], "ports du modèle") if mine else ([p] if p else [], "port documenté de l'image")

    names = "|".join(sorted((re.escape(a) for a in alias), key=len, reverse=True))
    ref = re.compile(rf"(?:(?P<scheme>[a-z][a-z0-9+]*)://(?:[^\s/@\"']*@)?)?(?<![\w.-])(?P<host>{names})(?![\w-]|\.\w)(?::(?P<port>\d{{2,5}}))?", re.I) if names else None
    for s in services:
        a = s["service"]
        if not s["network"]:
            continue
        env = s["environment"]
        texts = [(f"variable {k}", k, str(v)) for k, v in env.items()] + [("commande", "", " ".join([*(s["command"] or []), *(s["entrypoint"] or [])]))]
        mounted = {m["source"] for m in s["mounts"] if m["type"] == "bind"}
        texts += [(f"fichier {f['path']}", "", f["content"][:200_000]) for f in files if any(src.endswith("/" + f["path"]) or f"/{f['path']}".startswith(src[src.find("/" + s["instance"]) + len(s["instance"]) + 1:].rstrip("/") + "/") for src in mounted)]
        for where, key, text in texts:
            if not ref or not text:
                continue
            for x in ref.finditer(text):
                b = alias[x["host"].lower()]
                if b == a:
                    continue
                # Un mot isolé (« app ») n'est une adresse que s'il a un protocole, un port, ou s'il est toute la valeur d'une variable d'hôte.
                whole = text.strip().lower() == x["host"].lower() and re.search(r"(HOST(NAME)?S?|SERVERS?|ADDR(ESS)?|UR[LI]|ENDPOINT|NODES?|BROKERS?)$|^(REDIS|CACHE|MONGO)$", key, re.I)
                if x["port"]:
                    add(a, b, int(x["port"]), where, "adresse et port écrits dans le modèle")
                elif x["scheme"]:
                    p, k = SCHEMES.get(x["scheme"].lower().split("+")[0]), role(by[b]["image"])[0]
                    if x["scheme"].lower() in ("http", "https") or not k:
                        if p:
                            add(a, b, p, where, "protocole écrit dans le modèle")
                    else:
                        add(a, b, k, where, "protocole écrit dans le modèle")
                elif whole:
                    stem = re.sub(r"_?(HOST(NAME)?|SERVER|ADDR(ESS)?|URL|ENDPOINT)$", "", key, flags=re.I)
                    pk = next((v for k, v in env.items() if re.fullmatch(re.escape(stem) + r"_?PORT(_NUMBER)?", k, re.I) and str(v).isdigit()), None)
                    if pk:
                        add(a, b, int(pk), where, "hôte et port écrits dans le modèle")
                    else:
                        ports, proof = default_ports(by[b])
                        for p in ports:
                            add(a, b, p, where, proof)
        for b, cond in (depends.get(a) or {}).items():
            if b in by and cond != "service_completed_successfully" and not any(f[0] == a and f[1] == b for f in flows):
                ports, proof = default_ports(by[b])
                for p in ports:
                    add(a, b, p, f"dépendance de {a}", proof)
                if not ports and by[b]["network"]:
                    notes.append(f"{a} dépend de {b}, mais aucun port n'est connu avant le téléchargement de l'image.")
        for k, v in env.items():
            if re.search(r"(SMTP|MAIL|EMAIL).*PORT$", k, re.I) and str(v).isdigit() and int(v) in MAIL and any(re.search(r"(SMTP|MAIL|EMAIL).*(HOST|SERVER)", x, re.I) and str(y).strip() and str(y).lower() not in alias for x, y in env.items()):
                internet_ports.add((a, int(v)))
    # Adresse gardée dans le programme et non dans le modèle (Immich et son service d'apprentissage) : sans ce passage, le service serait inutilisable.
    fronts = [s for s in services if s["network"] and s["ports"]]
    for t in services:
        b = t["service"]
        if not t["network"] or t["ports"] or any(f[1] == b for f in flows) or any(o is not t and o["image"] == t["image"] for o in services):
            continue
        ports, proof = default_ports(t)
        for s in fronts if len(ports) == 1 else []:
            add(s["service"], b, ports[0], "aucune adresse écrite dans le modèle", proof)
        if fronts and len(ports) != 1:
            notes.append(f"{b} n'est joint par aucun service dans le modèle, et son port n'est pas connu. Si une fonction manque, c'est peut-être ce passage.")
    linked = {x for f in flows for x in f[:2]}
    alone = [s["service"] for s in services if s["network"] and s["service"] not in linked]
    if len([s for s in services if s["network"]]) > 1 and alone:
        notes.append("Aucun échange interne trouvé pour : " + ", ".join(alone) + ".")
    return {"flows": sorted(flows.values(), key=lambda f: (f["source"], f["target"], f["port"])), "notes": notes, "mail": sorted(internet_ports),
            "roles": {s["service"]: role(s["image"])[1] for s in services}}


INTERNET = {"none": [], "https": [443], "web": [80, 443]}


def egress(services: list[dict], choice: str, extra: list[int], mail: list) -> list[dict]:
    """Sorties vers Internet. Les bases de données et les caches n'en ont jamais besoin."""
    out = []
    for s in services:
        if not s["network"] or role(s["image"])[1] in ("database", "cache", "queue", "search"):
            continue
        ports = {*INTERNET.get(choice, []), *(extra if choice != "none" else [])}
        out += [{"service": s["service"], "protocol": "tcp", "port": p} for p in sorted(ports)]
        if choice != "none":
            out += [{"service": a, "protocol": "tcp", "port": p} for a, p in mail if a == s["service"] and p not in ports]
    return out


def addresses(subnet: str, services: list[dict]) -> dict[str, str]:
    """Adresse fixe de chaque conteneur : connue avant le démarrage, stable après un redémarrage."""
    hosts = list(ipaddress.ip_network(subnet).hosts())
    return {s["service"]: str(hosts[9 + i]) for i, s in enumerate(s for s in services if s["network"])}
