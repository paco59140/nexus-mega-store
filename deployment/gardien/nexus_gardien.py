#!/usr/bin/python3 -I
"""NEXUS FIREWALL GUARD : gardien des règles de pare-feu de NEXUS MEGA STORE sur UGREEN.

Service du serveur, séparé de NEXUS et de Docker. Il n'écoute sur aucun port. Il lit une demande écrite par l'agent,
la vérifie auprès de Docker, puis pose les règles manquantes dans la chaîne UG_FORWARD. Il ne lit et ne retire que les
règles dont le commentaire commence par « NEXUS-MEGA-STORE: ». Il ne vide jamais une chaîne et ne change jamais une politique.

Même si NEXUS était compromis, il refuserait d'ouvrir autre chose que des échanges entre deux conteneurs d'une même
application, dans les réseaux réservés à NEXUS, ou une sortie vers Internet sur un port précis.

  (sans option)     vérifie et applique
  --simuler         montre ce qui serait changé, sans rien changer
  --diagnostic      explique l'état du pare-feu pour NEXUS, sans rien changer
  --etat            affiche le dernier état
  --retirer         retire toutes les règles de NEXUS, et aucune autre
  --restaurer=F     remet les règles de NEXUS contenues dans une sauvegarde du gardien, et aucune autre
"""
import ipaddress
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time

VERSION = "1.2.1"
TAG = "NEXUS-MEGA-STORE:"
CHAIN = "UG_FORWARD"
CONF = "/etc/nexus-mega-store/gardien.json"
CORE = ("nexus-frontend", "nexus-backend", "nexus-docker-agent")
STATE = ["-m", "conntrack", "--ctstate", "NEW,ESTABLISHED"]
MAX_RULES, MAX_PLAN, KEEP = 400, 2_000_000, 50
IFACE = re.compile(r"[a-zA-Z0-9_.@-]{1,15}")
CID = re.compile(r"[0-9a-f]{64}")


class Refus(Exception):
    pass


def run(*cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=40, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    if check and r.returncode:
        raise RuntimeError(f"{cmd[0]} : {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


# --- calcul des règles (fonctions pures, testées sans pare-feu) ---------------
def rule(src, dst, out, proto, port, name, verdict):
    """Même ordre que la sortie de « iptables -S », pour comparer mot à mot."""
    r = ["-s", src] + (dst if isinstance(dst, list) else ["-d", dst])
    if out:
        r += ["-o", out]
    return tuple(r + ["-p", proto, "-m", proto, "--dport", str(port), *STATE, "-m", "comment", "--comment", TAG + name, "-j", verdict])


def clean(x):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(x))[:60]


def core_rules(conf, out):
    e, a = conf["edge"], conf["agent"]
    r = [rule(e, e, "", "tcp", 8000, "interface-backend", "ACCEPT"), rule(a, a, "", "tcp", 8900, "backend-agent", "ACCEPT")]
    return r + ([rule(e, [], out, "tcp", 443, "catalogue-https", "RETURN")] if out else []) + ([rule(e, ["-d", f"{t[0]}/32"], out, "tcp", t[1], "copies", "RETURN")] if out and (t := target(conf)) else [])


def target(conf):
    """Serveur des copies de sauvegarde (SFTP, S3), choisi par l'administrateur : une seule adresse IPv4 et un seul port."""
    if not conf.get("copies"):
        return None
    ip, _, port = str(conf["copies"]).partition(":")
    a = ipaddress.IPv4Address(ip)
    if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535 or a.is_loopback or a.is_multicast or a.is_unspecified or a.is_link_local:
        raise ValueError("adresse des copies refusée")
    return str(a), int(port)


def address(c, pool):
    """Adresses d'un conteneur dans les réseaux réservés à NEXUS. L'adresse fixe est connue avant le démarrage."""
    res = {}
    for name, n in ((c.get("NetworkSettings") or {}).get("Networks") or {}).items():
        ip = n.get("IPAddress") or ((n.get("IPAMConfig") or {}).get("IPv4Address") or "")
        try:
            if ip and ipaddress.ip_address(ip) in pool:
                res[name] = ip
        except ValueError:
            continue
    return res


def app_rules(plan, containers, conf, out, lan):
    """Traduit la demande de l'agent. Chaque conteneur est revérifié auprès de Docker ; tout écart est refusé et signalé."""
    pool, rules, refused = ipaddress.ip_network(conf["pool"]), [], []

    def get(cid, inst):
        if not CID.fullmatch(str(cid)):
            raise Refus("identifiant de conteneur invalide")
        c = containers.get(cid)
        if not c:
            raise Refus(f"conteneur {cid[:12]} introuvable")
        lb = (c.get("Config") or {}).get("Labels") or {}
        if lb.get("com.nexus.managed") != "true" or lb.get("com.nexus.instance") != inst or lb.get("com.nexus.core") == "true":
            raise Refus(f"{c.get('Name', '')[1:]} n'appartient pas à l'application {inst}")
        return address(c, pool)

    def port(x):
        if x.get("protocol") not in ("tcp", "udp") or type(x.get("port")) is not int or not 1 <= x["port"] <= 65535:
            raise Refus("protocole ou port invalide")
        return x["protocol"], x["port"]

    for app in plan.get("apps") or []:
        inst = str(app.get("instance", ""))
        for f in app.get("flows") or []:
            try:
                proto, p = port(f)
                a, b = get(f.get("from"), inst), get(f.get("to"), inst)
                common = sorted(set(a) & set(b))
                if not common:
                    raise Refus("pas encore d'adresse commune")
                if f["from"] != f["to"]:
                    rules.append(rule(a[common[0]] + "/32", b[common[0]] + "/32", "", proto, p, f"app:{clean(inst)}:{clean(f.get('from_service'))}-{clean(f.get('to_service'))}", "ACCEPT"))
            except Refus as e:
                refused.append(f"{inst} : {e}")
        for x in app.get("egress") or []:
            try:
                proto, p = port(x)
                for ip in get(x.get("from"), inst).values():
                    if not out or not lan:
                        raise Refus("carte réseau principale introuvable")
                    # « ! -d » : la sortie vers Internet n'ouvre pas l'accès au réseau de la maison.
                    rules.append(rule(ip + "/32", ["!", "-d", lan], out, proto, p, f"internet:{clean(inst)}:{clean(x.get('service'))}", "RETURN"))
            except Refus as e:
                refused.append(f"{inst} : {e}")
    return list(dict.fromkeys(rules)), sorted(set(refused))


def parse(text):
    """Lignes « -A UG_FORWARD … » -> suites de mots."""
    return [tuple(shlex.split(x))[2:] for x in text.splitlines() if x.startswith(f"-A {CHAIN} ")]


def ours(r):
    return "--comment" in r and r[r.index("--comment") + 1].startswith(TAG)


def comment(r):
    return r[r.index("--comment") + 1][len(TAG):]


def diff(current, wanted, keep=lambda r: False):
    """-> (à retirer, à ajouter). Seules les règles de NEXUS sont examinées ; une règle placée après un refus général est inutile."""
    first_drop = next((i for i, r in enumerate(current) if r == ("-j", "DROP")), len(current))
    seen, remove = set(), []
    for i, r in enumerate(current):
        if not ours(r):
            continue
        if r in seen or i > first_drop or (r not in wanted and not keep(r)):
            remove.append(r)
        else:
            seen.add(r)
    return remove, [r for r in wanted if r not in seen]


def conflicts(current, nets):
    """Règles d'autres services qui coupent un réseau de NEXUS avant ses propres règles. Elles sont signalées, jamais modifiées."""
    last = max((i for i, r in enumerate(current) if ours(r)), default=-1)
    pools, out = [ipaddress.ip_network(n) for n in nets], []
    for i, r in enumerate(current):
        if ours(r) or r[-2:] not in (("-j", "DROP"), ("-j", "REJECT")) or r == ("-j", "DROP") or i > last:
            continue
        ends = []
        for k in ("-s", "-d"):
            if k in r and (r.index(k) == 0 or r[r.index(k) - 1] != "!"):
                try:
                    ends.append(ipaddress.ip_network(r[r.index(k) + 1], strict=False))
                except ValueError:
                    continue
        if any(e.version == p.version and e.overlaps(p) for e in ends for p in pools):
            out.append(" ".join(r))
    return out


def overlaps(bridges, conf):
    """Réseaux Docker d'autres services qui empiètent sur les adresses réservées à NEXUS."""
    pools, out = [ipaddress.ip_network(conf[k]) for k in ("pool", "edge", "agent")], []
    for b in bridges:
        if b["name"].startswith("nexus-"):
            continue
        for x in b["subnets"]:
            n = ipaddress.ip_network(x, strict=False)
            if any(n.version == p.version and n.overlaps(p) for p in pools):
                out.append(f"{b['name']} ({x})")
    return out


def was_reset(before, current):
    """Les règles posées au dernier contrôle ont toutes disparu : la chaîne a été refaite par le système."""
    return bool(before.get("had", before.get("rules"))) and not any(ours(r) for r in current)


# --- serveur ------------------------------------------------------------------
def route():
    """(carte principale, réseau local) d'après la route par défaut."""
    out = next((w[w.index("dev") + 1] for w in (x.split() for x in run("ip", "-4", "route", "show", "default").splitlines()) if "dev" in w), "")
    if not IFACE.fullmatch(out):
        return "", ""
    lan = next((x.split()[0] for x in run("ip", "-4", "route", "show", "dev", out, "scope", "link").splitlines() if "/" in x.split()[0]), "")
    return out, lan


def docker_state(plan):
    nets = json.loads(run("docker", "network", "inspect", *run("docker", "network", "ls", "-q", "--no-trunc").split()) or "[]")
    ids = {str(f.get(k)) for a in plan.get("apps") or [] for f in [*(a.get("flows") or []), *(a.get("egress") or [])] for k in ("from", "to")}
    ids = sorted(i for i in ids if CID.fullmatch(i))
    # Un conteneur disparu fait échouer la commande groupée, mais les autres sont tout de même rendus.
    raw = run("docker", "inspect", "--type", "container", *ids, check=False) if ids else "[]"
    core = run("docker", "ps", "--filter", "label=com.nexus.core=true", "--format", "{{.Names}}").split()
    return {c["Id"]: c for c in json.loads(raw or "[]")}, nets, [n for n in CORE if n in core]


def safe_dir(path):
    """Le dossier est rangé chez l'utilisateur : ni lien symbolique, ni dossier d'un autre propriétaire."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    if os.fstat(fd).st_uid != 0:
        os.close(fd)
        raise SystemExit(f"{path} doit appartenir à root")
    return fd


def write_at(dfd, name, text):
    tmp = "." + name + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)


def read_plan(conf):
    try:
        fd = os.open(conf["plan"], os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None, "aucune demande de l'agent"
    with os.fdopen(fd, encoding="utf-8") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_size > MAX_PLAN:
            return None, "demande refusée : fichier d'origine douteuse"
        try:
            d = json.load(f)
        except ValueError:
            return None, "demande illisible"
    return (d, "") if isinstance(d, dict) and d.get("format") == "nexus-firewall-plan-1" else (None, "format de demande inconnu")


class Gardien:
    def __init__(self, conf, dry=False):
        self.conf, self.dry, self.dir = conf, dry, safe_dir(conf["state"])

    def log(self, action, r=(), detail=""):
        line = json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "action": action, "rule": " ".join(r), "detail": detail}, ensure_ascii=False)
        print(line, flush=True)
        if self.dry:
            return
        fd = os.open("journal.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o644, dir_fd=self.dir)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            big = f.tell() > 2_000_000
        if big:
            os.replace("journal.log", "journal.log.1", src_dir_fd=self.dir, dst_dir_fd=self.dir)

    def recent(self, n=30):
        try:
            with os.fdopen(os.open("journal.log", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.dir), encoding="utf-8") as f:
                return [json.loads(x) for x in f.readlines()[-n:]]
        except (OSError, ValueError):
            return []

    def last(self):
        try:
            with os.fdopen(os.open("etat.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.dir), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def current(self):
        r = subprocess.run(["iptables", "-w", "10", "-S", CHAIN], capture_output=True, text=True, timeout=40)
        return (r.stdout, True) if r.returncode == 0 else ("", False)

    def backup(self, text):
        """Copie datée de la chaîne avant toute modification."""
        try:
            os.mkdir("sauvegardes", 0o700, dir_fd=self.dir)
        except FileExistsError:
            pass
        d = os.open("sauvegardes", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.dir)
        try:
            write_at(d, time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() // 1000 % 1000000:06d}.regles", text)
            for old in sorted(x for x in os.listdir(d) if x.endswith(".regles"))[:-KEEP]:
                os.unlink(old, dir_fd=d)
        finally:
            os.close(d)

    def apply(self, text, remove, add):
        """Ajoute puis retire. En cas d'échec, défait uniquement ce qui vient d'être fait."""
        if not remove and not add:
            return
        if any(not ours(r) for r in [*remove, *add]):
            raise RuntimeError("règle étrangère à NEXUS : opération abandonnée")
        if self.dry:
            for r in add:
                self.log("ajouterait", r)
            for r in remove:
                self.log("retirerait", r)
            return
        self.backup(text)
        undo = []
        try:
            # Une règle mal placée est retirée avant d'être remise. Sinon l'ajout précède le retrait : aucune coupure.
            for r in [x for x in remove if x in add]:
                run("iptables", "-w", "10", "-D", CHAIN, *r)
                self.log("retirée", r, "mal placée")
            for r in reversed(add):
                run("iptables", "-w", "10", "-I", CHAIN, "1", *r)
                undo.append(["-D", CHAIN, *r])
                self.log("ajoutée", r)
            for r in [x for x in remove if x not in add]:
                run("iptables", "-w", "10", "-D", CHAIN, *r)
                undo.append(["-I", CHAIN, "1", *r])
                self.log("retirée", r, "obsolète ou en double")
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            self.log("échec", detail=str(e))
            for u in reversed(undo):
                run("iptables", "-w", "10", *u, check=False)
            self.log("retour arrière", detail=f"{len(undo)} opération(s) annulée(s)")
            raise

    def check(self):
        conf = self.conf
        s = {"format": "nexus-gardien-1", "version": VERSION, "checked": time.time(), "ok": True, "seq": 0, "message": "", "refused": [], "added": 0, "removed": 0, "rules": []}
        text, s["chain"] = self.current()
        out, lan = route()
        plan, why = read_plan(conf)
        containers, nets, core = docker_state(plan or {})
        fwd = run("iptables", "-w", "10", "-S", "FORWARD", check=False)
        s.update({"interface": out, "lan": lan, "core": core, "forward_policy": next((x.split()[-1] for x in fwd.splitlines() if x.startswith("-P FORWARD")), ""),
                  "bridges": [{"name": n["Name"], "bridge": (n.get("Options") or {}).get("com.docker.network.bridge.name") or "br-" + n["Id"][:12], "subnets": [x["Subnet"] for x in (n.get("IPAM") or {}).get("Config") or [] if x.get("Subnet")]} for n in nets if n.get("Driver") == "bridge"]})
        before = self.last()
        s["had"] = int(before.get("had") or len(before.get("rules") or []))
        if not s["chain"]:
            s.update({"message": "Ce serveur n'a pas la chaîne UG_FORWARD : aucune règle n'est nécessaire.", "seq": (plan or {}).get("seq", 0)})
            return s
        cur = parse(text)
        s["reset"], s["resets"], s["reset_at"] = was_reset(before, cur), int(before.get("resets") or 0), before.get("reset_at")
        if s["reset"]:
            s["resets"], s["reset_at"] = s["resets"] + 1, time.time()
            self.log("réinitialisation détectée", detail=f"{s['had']} règle(s) de NEXUS avaient disparu")
        s["overlaps"] = overlaps(s["bridges"], conf)
        s["ipv6"] = self.ipv6(nets)
        rules, s["refused"] = app_rules(plan, containers, conf, out, lan) if plan else ([], [])
        wanted = core_rules(conf, out) + rules
        if len(wanted) > MAX_RULES:
            raise RuntimeError(f"{len(wanted)} règles demandées, {MAX_RULES} au plus")
        subnets = {x for b in s["bridges"] for x in b["subnets"]}
        covered = {x for a in (plan or {}).get("apps") or [] for b in s["bridges"] if b["name"] == f"nexus-{a.get('instance')}" for x in b["subnets"]}

        def keep(r):
            """Sans demande lisible, rien n'est retiré. Une règle « app-PORT » posée à la main reste tant que l'agent ne couvre pas l'application."""
            return not plan or (comment(r).startswith("app-") and r[1] in subnets and r[1] not in covered)
        remove, add = diff(cur, wanted, keep)
        self.apply(text, remove, add)
        s.update({"seq": (plan or {}).get("seq", 0), "added": len(add), "removed": len(remove), "message": why})
        after = parse(self.current()[0])
        missing = [r for r in wanted if r not in after]
        s["conflicts"] = conflicts(after, [conf[k] for k in ("pool", "edge", "agent")])
        s["missing"], s["obsolete"] = (len(add), len(remove)) if self.dry else (len(missing), 0)
        if missing and not self.dry:
            s.update({"ok": False, "message": f"{len(missing)} règle(s) absente(s) après l'application"})
        if ("-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT") not in after:
            s.update({"ok": False, "message": "la règle UGREEN qui laisse passer les réponses est absente : les échanges peuvent échouer"})
        drop = [x.split() for x in run("iptables", "-w", "10", "-nvxL", CHAIN, check=False).splitlines() if x.split()[2:3] == ["DROP"]]
        s["had"] = sum(ours(r) for r in after)
        s.update({"rules": [" ".join(r) for r in after if ours(r)], "foreign": sum(not ours(r) for r in after), "dropped_packets": int(drop[-1][0]) if drop else None})
        return s

    @staticmethod
    def ipv6(nets):
        """Les réseaux de NEXUS sont en IPv4 seulement : aucune règle IPv6 n'est posée. Ce contrôle le vérifie."""
        used = sorted(n["Name"] for n in nets if n["Name"].startswith("nexus-") and (n.get("EnableIPv6") or any(":" in x.get("Subnet", "") for x in (n.get("IPAM") or {}).get("Config") or [])))
        r = subprocess.run(["ip6tables", "-w", "10", "-S", CHAIN], capture_output=True, text=True, timeout=40) if os.path.exists("/usr/sbin/ip6tables") or os.path.exists("/sbin/ip6tables") else None
        return {"chain": bool(r and r.returncode == 0), "networks": used}

    @staticmethod
    def units():
        """Services et minuteries propres à ce serveur : noms et états seulement, pour l'inventaire."""
        d = "/etc/systemd/system/"
        names = sorted(x for x in os.listdir(d) if x.endswith((".service", ".timer", ".path")) and not os.path.islink(d + x))
        st = run("systemctl", "is-active", *names, check=False).split() if names else []
        return [{"name": n, "state": x} for n, x in zip(names, st)]

    def save(self, s):
        if self.dry:
            return
        s["recent"] = self.recent()
        try:
            s["units"] = self.units()
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            s["units"] = []
        write_at(self.dir, "etat.json", json.dumps(s, ensure_ascii=False, indent=1))


def explain(s):
    """Diagnostic en clair. Rien n'est modifié."""
    out = [f"Gardien {s['version']}, diagnostic sans modification."]
    if not s.get("chain"):
        return out + [s["message"], "Mode adapté : le gardien surveille sans poser de règle."]
    out += [f"Chaîne {CHAIN} présente : {len(s['rules'])} règle(s) de NEXUS, {s['foreign']} règle(s) d'autres services (jamais modifiées).",
            f"Politique FORWARD : {s['forward_policy'] or 'inconnue'}. Carte principale : {s['interface'] or 'introuvable'}.",
            f"À ajouter : {s['missing']}. À retirer (obsolètes, en double ou mal placées) : {s['obsolete']}.",
            "Réinitialisation : les règles de NEXUS ont disparu depuis le dernier contrôle." if s["reset"] else f"Réinitialisations déjà vues : {s['resets']}.",
            f"IPv6 : {'réseaux NEXUS avec IPv6, non couverts par le gardien : ' + ', '.join(s['ipv6']['networks']) if s['ipv6']['networks'] else 'aucun réseau NEXUS ne l’utilise, aucune règle nécessaire'}."]
    out += [f"Conflit, règle d'un autre service placée avant celles de NEXUS : {x}" for x in s["conflicts"]] + [f"Conflit d'adresses avec le réseau {x}." for x in s["overlaps"]] + [f"Demande refusée : {x}" for x in s["refused"]]
    return out + ([f"Attention : {s['message']}"] if s["message"] else []) + (["Aucun conflit."] if not s["conflicts"] and not s["overlaps"] else [])


def main(argv):
    import fcntl
    mode, _, arg = argv[0].partition("=") if argv else ("", "", "")
    if mode not in ("", "--simuler", "--diagnostic", "--etat", "--retirer", "--restaurer") or len(argv) > 1:
        raise SystemExit(__doc__)
    if os.geteuid() != 0:
        raise SystemExit("à lancer en administrateur")
    with open(CONF, encoding="utf-8") as f:
        conf = json.load(f)
    for k in ("pool", "edge", "agent"):
        n = ipaddress.ip_network(conf[k])
        if not n.is_private or n.prefixlen < 16:
            raise SystemExit(f"{CONF} : réseau {k} refusé")
    try:
        target(conf)
    except ValueError as e:
        raise SystemExit(f"{CONF} : copies, attendu ADRESSE_IPV4:PORT ({e})") from e
    g = Gardien(conf, dry=mode in ("--simuler", "--diagnostic"))
    if mode == "--etat":
        with open(os.path.join(conf["state"], "etat.json"), encoding="utf-8") as f:
            print(f.read())
        return 0
    lock = open("/run/nexus-mega-store-gardien.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    if mode in ("--retirer", "--restaurer"):
        text, present = g.current()
        cur = parse(text) if present else []
        if mode == "--retirer":
            mine = [r for r in cur if ours(r)]
            g.apply(text, mine, [])
            print(f"{len(mine)} règle(s) de NEXUS retirée(s).")
        else:
            with open(arg, encoding="utf-8") as f:
                old = [r for r in parse(f.read()) if ours(r)]
            g.apply(text, *diff(cur, old))
            print(f"{len(old)} règle(s) de NEXUS remise(s). Le contrôle suivant les alignera sur l'état actuel des applications.")
        return 0
    if mode == "--diagnostic":
        g.log = lambda *a, **k: None
        s = g.check()
        print("\n".join(explain(s)))
        return 0
    s = {}
    for _ in range(3):
        try:
            s = g.check()
        except (RuntimeError, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as e:
            s = {"format": "nexus-gardien-1", "version": VERSION, "checked": time.time(), "ok": False, "seq": 0, "message": f"{type(e).__name__} : {e}"[:400]}
        g.save(s)
        p, _why = read_plan(conf)
        if g.dry or not s["ok"] or not p or p.get("seq", 0) <= s["seq"]:
            break  # une demande arrivée pendant le contrôle est traitée tout de suite
    if s["message"]:
        print(s["message"])
    return 0 if s["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
