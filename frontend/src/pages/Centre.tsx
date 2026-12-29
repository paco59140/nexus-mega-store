import { HardDrive, Network as Net, ShieldAlert } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, get, useApi, type Any } from "../api";
import { ago, bytes, num, t } from "../prefs";
import { Btn, Card, Dialog, DOCKER_TABS, Load, NAS_TABS, Note, Page, Run, Stat, Table, Tag, toast, useCan } from "../ui";

const KIND: Record<string, [string, string]> = { core: ["info", "NEXUS lui-même"], managed: ["ok", "Géré par NEXUS"], adopted: ["info", "Adopté"], external: ["", "Lecture seule"] };

/** Centre Docker : une carte par application, avec ses conteneurs, réseaux, volumes, ports et consommation. */
export function Centre() {
  const q = useApi("/docker/overview", 15000), can = useCan(), [f, setF] = useState(""), [text, setText] = useState(""), [logs, setLogs] = useState<{ name: string; text: string } | null>(null);
  const act = (c: Any, a: string) => async () => { await api("POST", `/docker/containers/${c.name}/${a}`); toast(t("Opération effectuée")); q.reload(); };
  return <Page title={t("Centre Docker")} intro={t("Tout ce qui tourne sur ce serveur. Les services que NEXUS n'a pas créés sont montrés, jamais modifiés.")} sub={DOCKER_TABS()}><Load q={q}>{(d) => { const c = d.counts, low = text.toLowerCase(), l = d.groups.filter((g: Any) => (!f || g.kind === f) && `${g.name} ${g.containers.map((x: Any) => `${x.name} ${x.image}`).join(" ")}`.toLowerCase().includes(low)); return <>
    <div className="stats"><Stat label={t("Conteneurs actifs")} value={`${c.running} / ${c.containers}`} hint={t("{n} d'autres services", { n: c.external })} to="/containers" /><Stat label={t("Réseaux")} value={num(c.networks)} to="/networks" /><Stat label={t("Volumes")} value={num(c.volumes)} hint={t("{n} non utilisés", { n: c.volumes_unused })} to="/volumes" /><Stat label={t("Images")} value={num(c.images)} hint={bytes(c.images_size)} to="/images" /></div>
    {d.trouble.map((x: Any) => <Note key={x.id} kind="warn"><strong>{x.name}</strong> : {x.text}</Note>)}
    <div className="filters"><input type="search" aria-label={t("Filtrer")} placeholder={t("Nom ou image")} value={text} onChange={(e) => setText(e.target.value)} /><select aria-label={t("Origine")} value={f} onChange={(e) => setF(e.target.value)}><option value="">{t("Toutes les origines")}</option>{Object.entries(KIND).map(([k, v]) => <option key={k} value={k}>{t(v[1])}</option>)}</select></div>
    {l.length ? <div className="grid two">{l.map((g: Any) => <Card key={g.id} title={g.kind === "managed" ? <Link to={`/apps/${g.id}`}>{g.name}</Link> : g.name} actions={<Tag kind={KIND[g.kind][0]}>{t(KIND[g.kind][1])}</Tag>}>
      <ul className="plain">{g.containers.map((x: Any) => <li key={x.id} className="boxrow"><div><strong>{x.service || x.name}</strong> <Run s={x.state} /><br /><small>{x.status}{x.cpu != null && ` · ${num(x.cpu, 1)} % CPU`}{x.memory != null && ` · ${bytes(x.memory)}`}{x.rx != null && ` · ↓ ${bytes(x.rx)}/s ↑ ${bytes(x.tx)}/s`}</small><br /><small><code>{x.image}</code></small></div>
        {can("operator") && <div className="row">{x.can_control && (x.state === "running" ? <><Btn kind="small" run={act(x, "restart")}>{t("Redémarrer")}</Btn><Btn kind="small" run={act(x, "stop")}>{t("Arrêter")}</Btn></> : <Btn kind="small" run={act(x, "start")}>{t("Démarrer")}</Btn>)}<Btn kind="small" run={async () => setLogs({ name: x.name, text: (await get(`/docker/containers/${x.id}/logs`)).logs })}>{t("Journaux")}</Btn></div>}</li>)}</ul>
      <div className="chips">{[...new Set(g.containers.flatMap((x: Any) => x.ports.map((p: Any) => `${p.host}/${p.protocol}`)))].map((p) => <Tag key={String(p)}>{t("port {p}", { p: String(p) })}</Tag>)}{g.networks.map((n: string) => <span key={n} className="tag"><Net size={13} aria-hidden /> {n}</span>)}</div>
      {g.volumes.length > 0 && <details><summary><HardDrive size={14} aria-hidden /> {t("{n} emplacement(s) de données", { n: g.volumes.length })}</summary>{g.volumes.map((v: string) => <div key={v}><code>{v}</code></div>)}</details>}
      {g.check && <small>{g.check.ok ? t("L'interface répond, contrôlée {d}", { d: ago(g.check.last) }) : t("L'interface ne répond pas : {e}", { e: g.check.error })}</small>}</Card>)}</div> : <p className="empty">{t("Aucun conteneur ne correspond.")}</p>}</>; }}</Load>
    {logs && <Dialog wide title={t("Journaux de {n}", { n: logs.name })} onClose={() => setLogs(null)}><pre className="block" tabIndex={0}>{logs.text || t("Aucun journal.")}</pre><p className="muted">{t("Les valeurs qui ressemblent à des secrets sont masquées.")}</p></Dialog>}</Page>;
}

const STATE: Record<string, [string, string]> = { ok: ["ok", "Conforme"], bad: ["error", "À corriger"], warn: ["warn", "À surveiller"], unknown: ["", "Inconnu"] };
const LEVEL: Record<string, [string, string]> = { certified: ["ok", "Certifiée"], tested: ["ok", "Essayée"], analysed: ["info", "Analysée"], theoretical: ["", "Théorique"] };

/** Système reconnu : ce qui est contrôlé ici, et ce qui a vraiment été essayé ailleurs. */
export function Compatibility() {
  const q = useApi("/compatibility");
  return <Page title={t("Compatibilité")} intro={t("Le système de ce serveur et les exigences de NEXUS. Une mesure absente est marquée « inconnue », jamais « conforme ».")} sub={NAS_TABS()}><Load q={q}>{(d) => <>
    {d.error && <Note kind="error">{d.error}</Note>}
    <Card title={d.name} actions={<Tag kind={LEVEL[d.level][0]}>{t(LEVEL[d.level][1])}</Tag>}><Table caption={t("Exigences")} head={[t("Exigence"), t("Relevé"), t("Attendu"), t("Résultat")]}>{d.checks.map((c: Any) => <tr key={c.id}><td>{c.label}</td><td>{c.value}</td><td>{c.need}</td><td><Tag kind={STATE[c.status][0]}>{t(STATE[c.status][1])}</Tag></td></tr>)}</Table>
      {d.notes.length > 0 && <ul>{d.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>}</Card>
    <Card title={t("Systèmes prévus")}><Table caption={t("Systèmes prévus")} head={[t("Système"), t("Preuve disponible"), t("Priorité")]}>{d.platforms.map((p: Any) => <tr key={p.id}><td>{p.name}</td><td><Tag kind={LEVEL[p.level][0]}>{t(LEVEL[p.level][1])}</Tag></td><td>{p.priority}</td></tr>)}</Table>
      <small>{t("Théorique : jamais essayé. Analysée : exigences étudiées dans la documentation. Essayée : NEXUS y a fonctionné pour de vrai. Certifiée : tous les essais du laboratoire y ont réussi.")}</small></Card></>}</Load></Page>;
}

const ROWS: Record<string, string> = { docker: "Conteneurs", images: "Images et applications", acces: "Accès à NEXUS", secrets: "Secrets et sauvegardes", reseau: "Réseau", conception: "Protections intégrées" };
const NAMES: Record<string, string> = { privileged: "Conteneurs privilégiés", socket: "Accès au socket Docker", host: "Réseau, processus ou mémoire du serveur", caps: "Capacités et périphériques sensibles", paths: "Dossiers système montés", cve: "Vulnérabilités critiques connues", maintained: "Applications maintenues", https: "Connexion HTTPS", cookie: "Cookie de session", totp: "Double authentification des administrateurs", vault: "Secrets chiffrés", recovery: "Phrase de récupération", backup: "Sauvegarde récente et relue", copy: "Copie hors du serveur", ports: "Ports ouverts sur toutes les interfaces", guard: "Gardien du pare-feu", ssrf: "Adresses contactées par NEXUS", csrf: "Requêtes falsifiées et scripts injectés", separation: "Séparation des privilèges", code: "Catalogues lus sans être exécutés" };

/** Contrôles calculés par le serveur, sans IA. */
export function Shield() {
  const can = useCan(), [fresh, setFresh] = useState(0), q = useApi(can("operator") ? `/security/shield?fresh=${fresh > 0}&n=${fresh}` : null);
  if (!can("operator")) return null;
  return <Card title={<><ShieldAlert size={17} aria-hidden /> {t("Contrôles de sécurité")}</>} actions={<Btn kind="small" run={() => setFresh(fresh + 1)}>{t("Contrôler maintenant")}</Btn>}><Load q={q}>{(d) => <>
    <div className="row">{(["bad", "warn", "unknown", "ok"] as const).map((k) => d.counts[k] > 0 && <Tag key={k} kind={STATE[k][0]}>{d.counts[k]} · {t(STATE[k][1])}</Tag>)}</div>
    {Object.entries(ROWS).map(([g, name]) => { const l = d.checks.filter((c: Any) => c.group === g), todo = l.some((c: Any) => c.status !== "ok"); return <details key={g} open={todo}><summary>{t(name)} <small>{todo ? t("{n} point(s) à voir", { n: l.filter((c: Any) => c.status !== "ok").length }) : t("rien à traiter")}</small></summary>
      <ul className="plain">{l.map((c: Any) => <li key={c.id}><Tag kind={STATE[c.status][0]}>{t(STATE[c.status][1])}</Tag><span><strong>{t(NAMES[c.id] ?? c.label)}</strong><br /><small>{c.detail}{c.fix && <><br />{c.fix}</>}</small></span></li>)}</ul></details>; })}
    {d.certificate.local && <p><a className="btn small" href="/api/https/ca" download>{t("Télécharger l'autorité locale")}</a> <small>{t("À installer sur vos appareils pour supprimer l'avertissement du navigateur.")}</small></p>}
    <small>{t("Ces contrôles lisent la configuration réelle. Ils ne remplacent pas une analyse des vulnérabilités.")}</small></>}</Load></Card>;
}
