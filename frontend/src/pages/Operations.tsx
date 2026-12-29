import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api, get, useApi, type Any } from "../api";
import { bytes, date, t } from "../prefs";
import { ACT_TABS, Btn, Card, Confirm, Dialog, Field, Load, Note, Page, Run, Stat, Table, Tag, TaskView, toast, useCan, useStatus, useTask, UpdateTag } from "../ui";
import { Destinations, ExportDialog } from "./Vault";

const KINDS: Record<string, string> = { install: "Installation", uninstall: "Désinstallation", update: "Mise à jour", "update-check": "Recherche de mises à jour", backup: "Sauvegarde", restore: "Restauration", sync: "Synchronisation", scan: "Analyse de sécurité", diagnostic: "Diagnostic", start: "Démarrage", stop: "Arrêt", restart: "Redémarrage", startup: "Vérification au démarrage", recover: "Nettoyage repris" };

export function TasksPage() {
  const [kind, setKind] = useState(""), q = useApi(`/tasks?kind=${kind}`, 4000);
  return <Page title={t("Opérations")} intro={t("Opérations en cours et passées, avec leur journal complet.")} sub={ACT_TABS()}><div className="filters"><select aria-label={t("Type d'opération")} value={kind} onChange={(e) => setKind(e.target.value)}><option value="">{t("Toutes les opérations")}</option>{Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}</select></div>
    <Card><Load q={q} empty={t("Aucune opération pour le moment.")}>{(d) => <Table caption={t("Opérations")} head={[t("Opération"), t("État"), t("Par"), t("Date")]}>{d.map((x: Any) => <tr key={x.id}><td className="wrap"><Link to={`/tasks/${x.id}`}>{x.title}</Link>{x.error && <><br /><small className="err">{x.error}</small></>}</td><td><Run s={x.status} task />{x.status === "running" && x.steps > 0 && <small> {t("Étape {a} sur {b}", { a: x.step, b: x.steps })}</small>}</td><td>{x.user}</td><td>{date(x.created)}</td></tr>)}</Table>}</Load></Card></Page>;
}
export function TaskPage() {
  const { id = "" } = useParams(), q = useApi(`/tasks/${id}`);
  return <Page sub={ACT_TABS()} title={q.data?.title ?? t("Opération")} intro={<Link to="/tasks">{t("Toutes les opérations")}</Link>}><Card><TaskView id={id} /></Card></Page>;
}

const outcome = (r: string) => (r === "réussie" ? "ok" : /échoué/.test(r) ? "error" : "warn");
export function Updates() {
  const q = useApi("/updates"), can = useCan(), task = useTask(), [ask, setAsk] = useState<Any>(null);
  return <Page title={t("Mises à jour")} intro={t("NEXUS compare les images installées avec les registres. Les applications externes ne sont jamais mises à jour.")} actions={can("operator") && <Btn run={() => task("POST", "/updates/check")}>{t("Rechercher")}</Btn>}><Load q={q}>{(d) => <>
    <Card title={t("Applications")}>{d.items.length ? <Table caption={t("Mises à jour")} head={[t("Application"), t("Résultat"), t("Images"), t("Vérifiée le"), ""]}>{d.items.map((u: Any) => <tr key={u.install_id}><td><Link to={`/apps/${u.install_id}`}>{u.name}</Link>{!!u.critical && <><br /><Tag kind="warn">{t("Service critique")}</Tag></>}</td><td><UpdateTag u={u} images={u.detail.images} /></td><td className="wrap">{u.detail.images.filter((i: Any) => i.changed || i.digest_changed || i.error).map((i: Any) => <div key={i.service}><code>{i.to}</code>{i.digest_changed && ` (${t("image republiée")})`} <small className="err">{i.error}</small></div>)}{u.detail.notes.map((n: string) => <div key={n}><small>{n}</small></div>)}</td><td>{date(u.checked)}</td><td>{!!u.available && can("operator") && <button className="btn small" onClick={() => void get(`/installs/${u.install_id}/update-plan`).then((p) => setAsk({ ...u, p })).catch((e) => toast(e.message, "error"))}>{t("Mettre à jour…")}</button>}</td></tr>)}</Table> : <p className="empty">{t("Aucune vérification effectuée.")}</p>}</Card>
    <Card title={t("Historique")}>{d.history.length ? <Table caption={t("Historique des mises à jour")} head={[t("Date"), t("Application"), t("Version"), t("Résultat")]}>{d.history.map((h: Any) => <tr key={h.id}><td>{date(h.at)}</td><td>{h.name ?? h.install_id}</td><td className="wrap">{h.from_version} → {h.to_version}</td><td className="wrap"><Tag kind={outcome(h.result)}>{h.result}</Tag> <small>{h.detail}</small></td></tr>)}</Table> : <p className="empty">{t("Aucune mise à jour effectuée.")}</p>}</Card></>}</Load>
    {ask && <UpdatePlan id={ask.install_id} name={ask.name} p={ask.p} close={() => setAsk(null)} />}</Page>;
}

/** Simulation d'une mise à jour : différences, vulnérabilités connues, limites. Rien n'est modifié avant la confirmation. */
export function UpdatePlan({ id, name, p, close }: { id: string; name: string; p: Any; close: () => void }) {
  const task = useTask(), cnt = (c: Any) => (c ? `${c.counts.CRITICAL ?? 0} ${t("critiques")}, ${c.counts.HIGH ?? 0} ${t("élevées")}` : t("jamais analysée")), bad = p.plan.checks.filter((c: Any) => c.level === "error" || c.level === "warn");
  const body = <><p>{t("Simulation, rien n'a encore été modifié.")}</p>
    <h3>{t("Ce qui change")}</h3>{p.changes.length ? <ul className="steps">{p.changes.map((x: string) => <li key={x}>{x}</li>)}</ul> : <p className="muted">{t("Aucune différence de configuration : seule l'image est republiée.")}</p>}
    {p.vulnerabilities.length > 0 && <><h3>{t("Vulnérabilités connues")}</h3><ul className="steps">{p.vulnerabilities.map((v: Any) => <li key={v.service}>{v.service} : {cnt(v.before)}{v.after || v.before ? ` → ${cnt(v.after)}` : ""}</li>)}</ul></>}
    {bad.map((c: Any) => <Note key={c.text} kind={c.level}>{c.text}</Note>)}{p.notes.map((x: string) => <Note key={x} kind="warn">{x}</Note>)}{p.limits.map((x: string) => <Note key={x} kind="warn">{x}</Note>)}
    <h3>{t("Déroulement")}</h3><ol className="steps">{p.steps.map((x: string) => <li key={x}>{x}</li>)}</ol></>;
  if (!p.available || !p.ok) return <Dialog title={t("Mettre à jour {n}", { n: name })} onClose={close}><div className="stack"><Note kind={p.available ? "error" : "ok"}>{p.available ? t("Cette mise à jour est bloquée. Voici pourquoi :") : t("L'application est déjà à jour.")}</Note>{p.available && body}</div></Dialog>;
  return <Confirm title={t("Mettre à jour {n}", { n: name })} danger={false} word={p.critical ? id : undefined} action={t("Sauvegarder puis mettre à jour")} onClose={close} run={() => task("POST", `/installs/${id}/update`, { confirm: p.critical ? id : "" })}>{body}</Confirm>;
}

export function ScheduleForm({ target, cur, done }: { target: string; cur: Any; done: () => void }) {
  const [h, setH] = useState(String(cur?.every_hours ?? 0)), [k, setK] = useState(String(cur?.keep ?? 7));
  return <div className="form"><Field label={t("Sauvegarde automatique")} help={cur ? t("Prochaine : {d}", { d: date(cur.next) }) : undefined}><select value={h} onChange={(e) => setH(e.target.value)}><option value="0">{t("Désactivée")}</option><option value="24">{t("Chaque jour")}</option><option value="72">{t("Tous les 3 jours")}</option><option value="168">{t("Chaque semaine")}</option><option value="720">{t("Tous les 30 jours")}</option></select></Field><Field label={t("Sauvegardes à conserver")} help={t("Les sauvegardes manuelles ne sont jamais supprimées.")}><input type="number" min={1} max={365} value={k} onChange={(e) => setK(e.target.value)} /></Field><div><Btn run={async () => { await api("PUT", `/schedules/${target}`, { every_hours: Number(h), keep: Number(k) }); toast(t("Planification enregistrée")); done(); }}>{t("Enregistrer")}</Btn></div></div>;
}

export function Backups() {
  const [p] = useSearchParams(), st = useStatus(), q = useApi("/backups"), can = useCan(), task = useTask(), [target, setTarget] = useState(p.get("target") ?? ""), [sim, setSim] = useState<Any>(null), [phrase, setPhrase] = useState(false), [del, setDel] = useState<Any>(null), [exp, setExp] = useState<Any>(null);
  return <Page title={t("Sauvegardes")} intro={t("Chaque fichier possède une empreinte SHA-256, contrôlée avant toute restauration.")} actions={can("operator") && <>{can("admin") && <button className="btn" onClick={() => setPhrase(true)}>{t("Phrase de récupération…")}</button>}<Btn run={() => task("POST", "/backups/all")}>{t("Tout sauvegarder")}</Btn><Btn kind="primary" run={() => task("POST", "/backups/nexus")}>{t("Sauvegarder NEXUS")}</Btn></>}><Load q={q}>{(d) => { const l = d.items.filter((b: Any) => !target || b.target === target), sch = d.schedules.find((s: Any) => s.target === (target || "nexus")); return <>
    {d.items.length > 0 && <div className="stats"><Stat label={t("Intègres")} value={d.items.filter((b: Any) => b.ok).length} /><Stat label={t("Altérées")} value={d.items.filter((b: Any) => b.ok === 0 || b.ok === false).length} /><Stat label={t("Non vérifiées")} value={d.items.filter((b: Any) => b.ok == null).length} /><Stat label={t("Espace occupé")} value={bytes(d.items.reduce((a: number, b: Any) => a + b.size, 0))} /></div>}
    {(st?.broken ?? []).map((b: Any) => <Note key={b.id} kind="error"><strong>{t("{n} : retour arrière échoué, sauvegarde intacte.", { n: b.id })}</strong> {b.error} {t("Restaurez cette sauvegarde depuis le tableau ci-dessous, après avoir corrigé la cause.")}{b.backup && <> <code>{b.backup}</code></>}</Note>)}
    <Destinations backups={d.items} />
    {!d.recovery_ready && <Note kind="warn">{t("Aucune phrase de récupération : si ce serveur est perdu, les mots de passe contenus dans les sauvegardes seront illisibles.")} {can("admin") && <button className="link" onClick={() => setPhrase(true)}>{t("La définir maintenant")}</button>}</Note>}
    <div className="filters"><select aria-label={t("Application")} value={target} onChange={(e) => setTarget(e.target.value)}><option value="">{t("Toutes")}</option>{d.targets.map((x: Any) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></div>
    <Card>{l.length ? <Table caption={t("Sauvegardes")} head={[t("Date"), t("Application"), t("Motif"), t("Taille"), t("Contrôle"), ""]}>{l.map((b: Any) => <tr key={b.id}><td>{date(b.created)}</td><td>{b.target}</td><td>{b.reason}</td><td>{bytes(b.size)}</td><td><Tag kind={b.ok == null ? "warn" : b.ok ? "ok" : "error"}>{b.ok == null ? t("Non vérifiée") : b.ok ? t("Intègre") : t("Altérée")}</Tag><br /><small>{date(b.verified)}</small></td><td><div className="row">{can("operator") && <Btn kind="small" run={async () => { await api("POST", `/backups/${b.id}/verify`).finally(q.reload); toast(t("Empreintes conformes")); }}>{t("Vérifier")}</Btn>}{can("operator") && <Btn kind="small" run={async () => { setSim({ ...(await get(`/backups/${b.id}/simulate`)), b }); }}>{t("Restaurer…")}</Btn>}{can("admin") && <button className="btn small" onClick={() => setExp(b)}>{t("Exporter…")}</button>}{can("admin") && <button className="btn small" onClick={() => setDel(b)}>{t("Supprimer…")}</button>}</div></td></tr>)}</Table> : <p className="empty">{t("Aucune sauvegarde.")}</p>}</Card>
    {can("operator") && <Card title={t("Planification : {n}", { n: d.targets.find((x: Any) => x.id === (target || "nexus"))?.name ?? target })}><ScheduleForm key={target + (sch?.next ?? "")} target={target || "nexus"} cur={sch} done={q.reload} /></Card>}</>; }}</Load>
    {sim && <RestoreDialog sim={sim} close={() => setSim(null)} />}
    {exp && <ExportDialog b={exp} close={() => setExp(null)} />}
    {phrase && <PhraseDialog close={() => { setPhrase(false); q.reload(); }} />}
    {del && <Confirm title={t("Supprimer une sauvegarde")} action={t("Supprimer définitivement")} onClose={() => setDel(null)} run={async () => { await api("DELETE", `/backups/${del.id}`); q.reload(); }}><p>{del.target} · {date(del.created)}</p></Confirm>}</Page>;
}

function PhraseDialog({ close }: { close: () => void }) {
  const [a, setA] = useState(""), [b, setB] = useState("");
  return <Dialog title={t("Phrase de récupération")} onClose={close}><div className="stack"><p>{t("Elle protège la clé qui chiffre vos mots de passe d'applications. NEXUS ne la conserve pas : notez-la hors du serveur. Elle sera demandée pour restaurer NEXUS sur une autre machine.")}</p>
    <Field label={t("Phrase")} help={t("12 caractères au minimum.")}><input autoFocus type="password" autoComplete="new-password" value={a} onChange={(e) => setA(e.target.value)} /></Field><Field label={t("Confirmer la phrase")} error={b && a !== b ? t("Les deux phrases sont différentes.") : undefined}><input type="password" autoComplete="new-password" value={b} onChange={(e) => setB(e.target.value)} /></Field></div>
    <footer><Btn kind="primary" disabled={a.length < 12 || a !== b} run={async () => { await api("PUT", "/backups/recovery", { passphrase: a }); toast(t("Phrase enregistrée. Faites une nouvelle sauvegarde de NEXUS.")); close(); }}>{t("Enregistrer")}</Btn></footer></Dialog>;
}

const MODES: Record<string, [string, string]> = { replace: ["Tout remettre comme avant", "Version, réglages et données de la sauvegarde. L'état actuel est sauvegardé d'abord."], config: ["Réglages seulement", "Version, ports et variables de la sauvegarde. Les données actuelles ne changent pas."], copy: ["Restaurer dans une copie", "Une seconde application, avec d'autres ports. L'originale n'est pas touchée."] };

function RestoreDialog({ sim, close }: { sim: Any; close: () => void }) {
  const can = useCan(), task = useTask(), [mode, setMode] = useState("replace"), [only, setOnly] = useState<string[]>([]), [name, setName] = useState(`${sim.b.target}-copie`.slice(0, 40)), [phrase, setPhrase] = useState(""), app = sim.kind === "app";
  if (!can("admin")) return <Dialog title={t("Restaurer {n}", { n: sim.b.target })} onClose={close}><Note>{t("Seul un administrateur peut restaurer.")}</Note><ul>{sim.effects.map((e: string) => <li key={e}>{e}</li>)}</ul></Dialog>;
  return <Confirm title={t("Restaurer {n}", { n: sim.b.target })} word={sim.b.target} action={t("Restaurer")} onClose={close} run={() => task("POST", `/backups/${sim.b.id}/restore`, { confirm: sim.b.target, mode, name: mode === "copy" ? name : "", passphrase: phrase, only: mode !== "config" && only.length ? only : null })}>
    <p>{t("Simulation, rien n'a encore été modifié. La restauration effectuera ceci :")}</p>
    {app && <fieldset><legend>{t("Mode de restauration")}</legend>{Object.entries(MODES).map(([k, [a, b]]) => <label key={k} className="check"><input type="radio" name="mode" checked={mode === k} onChange={() => setMode(k)} /><span>{t(a)}<br /><small>{t(b)}</small></span></label>)}</fieldset>}
    {mode === "copy" ? <Field label={t("Nom technique de la copie")}><input value={name} maxLength={40} spellCheck={false} onChange={(e) => setName(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-"))} /></Field> : mode === "replace" && <ul>{sim.effects.map((e: string) => <li key={e}>{e}</li>)}</ul>}
    {sim.excluded?.length > 0 && <Note kind="warn">{t("Non inclus dans la sauvegarde :")} {sim.excluded.join(", ")}</Note>}
    {mode === "replace" && sim.mounts?.length > 1 && <fieldset><legend>{t("Restaurer seulement certains éléments (facultatif)")}</legend>{sim.mounts.map((m: Any) => { const k = `${m.service}:${m.target}`; return <label key={k} className="check"><input type="checkbox" checked={only.includes(k)} onChange={(e) => setOnly(e.target.checked ? [...only, k] : only.filter((x) => x !== k))} /><code>{k}</code></label>; })}</fieldset>}
    {!app && <Field label={t("Phrase de récupération")} help={t("Nécessaire seulement si la sauvegarde vient d'une autre installation de NEXUS.")}><input type="password" autoComplete="off" value={phrase} onChange={(e) => setPhrase(e.target.value)} /></Field>}</Confirm>;
}
