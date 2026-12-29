import { Download, HardDrive } from "lucide-react";
import { useState } from "react";
import { api, get, useApi, type Any } from "../api";
import { bytes, date, t } from "../prefs";
import { Btn, Card, Confirm, Dialog, Field, Load, Note, Table, Tag, TaskView, toast, useCan, useTask } from "../ui";

const KIND: Record<string, string> = { folder: "Dossier du serveur (autre disque ou partage monté)", sftp: "Serveur SFTP", s3: "Stockage compatible S3" };
const ROWS: Record<string, [string, string, string][]> = {
  folder: [["path", "Sous-dossier", "Dans le dossier des copies, défini par NEXUS_COPIES_DIR. Vide : le dossier lui-même."]],
  sftp: [["host", "Adresse du serveur", ""], ["port", "Port", "22 en général."], ["user", "Utilisateur", ""], ["path", "Dossier distant", ""]],
  s3: [["endpoint", "Adresse du service", "Exemple : https://s3.exemple.fr"], ["bucket", "Compartiment", ""], ["prefix", "Dossier dans le compartiment", ""], ["region", "Région", "us-east-1 si votre service n'en demande pas."]],
};
const GRANT: Record<string, [string, string][]> = { folder: [], sftp: [["password", "Mot de passe (facultatif avec la clé de NEXUS)"]], s3: [["access_key", "Identifiant de clé"], ["secret_key", "Clé secrète"]] };

/** Destinations : copies chiffrées, relues en entier après l'envoi. */
export function Destinations({ backups }: { backups: Any[] }) {
  const q = useApi("/destinations"), can = useCan(), task = useTask(), [edit, setEdit] = useState<Any>(null), [del, setDel] = useState<Any>(null), [files, setFiles] = useState<Any>(null);
  const last = backups.find((b) => b.ok);
  return <Card title={t("Destinations")} actions={can("admin") && <button className="btn small" onClick={() => setEdit({ kind: "folder", name: "", config: {}, secret: {}, keep: 5 })}>{t("Ajouter une destination")}</button>}>
    <p className="muted">{t("Une copie est chiffrée avant de quitter le serveur, puis relue en entier. Les sauvegardes planifiées y sont envoyées automatiquement.")}</p>
    <Load q={q}>{(d) => <>{!d.recovery_ready && <Note kind="warn">{t("Définissez d'abord la phrase de récupération : sans elle, une copie serait illisible après la perte de ce serveur.")}</Note>}
      {d.items.length ? <Table caption={t("Destinations")} head={[t("Nom"), t("Type"), t("Dernière copie"), t("État"), ""]}>{d.items.map((x: Any) => <tr key={x.id}><td><strong>{x.name}</strong><br /><small>{t("{n} copie(s) gardée(s) au plus par application", { n: x.keep })}</small></td><td>{t(KIND[x.kind])}</td><td>{date(x.last)}<br /><small>{t("{n} copie(s) relue(s)", { n: x.copies })}</small></td><td>{!x.enabled ? <Tag>{t("Suspendue")}</Tag> : x.error ? <><Tag kind="error">{t("Échec")}</Tag><br /><small>{x.error}</small></> : x.checked ? <Tag kind="ok">{t("Joignable")}</Tag> : <Tag kind="warn">{t("Jamais testée")}</Tag>}</td>
        <td><div className="row">{can("operator") && !!x.enabled && last && <Btn kind="small" run={() => task("POST", `/backups/${last.id}/copy/${x.id}`)}>{t("Copier la dernière sauvegarde")}</Btn>}<Btn kind="small" run={async () => setFiles({ d: x, l: await get(`/destinations/${x.id}/files`) })}>{t("Contenu")}</Btn>{can("admin") && <><Btn kind="small" run={async () => { try { const r = await api("POST", `/destinations/${x.id}/test`); toast(r.warning || t("Écriture, relecture et effacement réussis")); } finally { q.reload(); } }}>{t("Tester")}</Btn><button className="btn small" onClick={() => setEdit({ ...x, secret: {} })}>{t("Modifier…")}</button><Btn kind="small" run={async () => { await api("PATCH", `/destinations/${x.id}`, { enabled: !x.enabled }); q.reload(); }}>{x.enabled ? t("Suspendre") : t("Reprendre")}</Btn><button className="btn small" onClick={() => setDel(x)}>{t("Retirer…")}</button></>}</div></td></tr>)}</Table> : <p className="empty"><HardDrive size={18} aria-hidden /> {t("Aucune destination : vos sauvegardes restent sur ce serveur.")}</p>}</>}</Load>
    {edit && <Edit x={edit} close={() => { setEdit(null); q.reload(); }} />}
    {files && <Files x={files} close={() => setFiles(null)} />}
    {del && <Confirm title={t("Retirer {n}", { n: del.name })} action={t("Retirer")} onClose={() => setDel(null)} run={async () => { await api("DELETE", `/destinations/${del.id}`); q.reload(); }}><p>{t("NEXUS oublie cette destination. Les copies déjà envoyées y restent.")}</p></Confirm>}</Card>;
}

function Edit({ x, close }: { x: Any; close: () => void }) {
  const [f, set] = useState<Any>(x), conf = (k: string, v: string) => set({ ...f, config: { ...f.config, [k]: v } }), sec = (k: string, v: string) => set({ ...f, secret: { ...f.secret, [k]: v } });
  return <Dialog title={x.id ? t("Modifier {n}", { n: x.name }) : t("Ajouter une destination")} onClose={close}><div className="stack">
    <Field label={t("Type")}><select disabled={!!x.id} value={f.kind} onChange={(e) => set({ ...f, kind: e.target.value, config: {}, secret: {} })}>{Object.entries(KIND).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}</select></Field>
    <Field label={t("Nom")}><input autoFocus maxLength={80} value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Field>
    {ROWS[f.kind].map(([k, l, h]) => <Field key={k} label={t(l)} help={h ? t(h) : undefined}><input spellCheck={false} value={f.config[k] ?? ""} onChange={(e) => conf(k, e.target.value)} /></Field>)}
    {GRANT[f.kind].map(([k, l]) => <Field key={k} label={t(l)} help={x.id ? t("Vide : la valeur enregistrée est gardée.") : undefined}><input type="password" autoComplete="off" value={f.secret[k] ?? ""} onChange={(e) => sec(k, e.target.value)} /></Field>)}
    {f.kind === "sftp" && <Note>{x.config.public_key ? <>{t("Clé publique de NEXUS, à autoriser sur le serveur SFTP :")} <code>{x.config.public_key}</code></> : t("NEXUS crée sa propre clé à l'enregistrement. Rouvrez cette fenêtre pour la copier sur votre serveur.")}{x.config.fingerprint && <><br />{t("Empreinte du serveur :")} <code>{x.config.fingerprint}</code></>}</Note>}
    {f.kind === "folder" && <Note>{t("Pour un partage SMB ou NFS, montez-le d'abord avec votre système : NEXUS n'a pas le droit de monter un disque.")}</Note>}
    <Field label={t("Copies à garder par application")}><input type="number" min={1} max={365} value={f.keep} onChange={(e) => set({ ...f, keep: Number(e.target.value) })} /></Field></div>
    <footer><Btn kind="primary" disabled={!f.name.trim()} run={async () => { const c = Object.fromEntries(ROWS[f.kind].map(([k]) => [k, f.config[k] ?? ""]).filter(([, v]) => v !== "")), s = Object.fromEntries(Object.entries(f.secret).filter(([, v]) => v)); const b = { kind: f.kind, name: f.name.trim(), config: c, secret: s, keep: f.keep }, r = await api(x.id ? "PUT" : "POST", x.id ? `/destinations/${x.id}` : "/destinations", b); toast(t("Destination enregistrée. Testez-la avant de compter dessus.")); if (r.id) close(); }}>{t("Enregistrer")}</Btn></footer></Dialog>;
}

function Files({ x, close }: { x: Any; close: () => void }) {
  const task = useTask(), can = useCan(), [phrase, setPhrase] = useState("");
  return <Dialog wide title={t("Copies présentes dans {n}", { n: x.d.name })} onClose={close}>{x.l.length ? <><Field label={t("Phrase de récupération")} help={t("Nécessaire seulement pour une copie faite par une autre installation ou avec une phrase d'export.")}><input type="password" autoComplete="off" value={phrase} onChange={(e) => setPhrase(e.target.value)} /></Field><Table caption={t("Copies")} head={[t("Fichier"), ""]}>{x.l.map((f: Any) => { const n = typeof f === "string" ? f : f.name; return <tr key={n}><td className="wrap"><code>{n}</code>{f.size && <> <small>{bytes(f.size)}</small></>}</td><td>{can("admin") && <Btn kind="small" run={() => task("POST", `/destinations/${x.d.id}/fetch`, { name: n, passphrase: phrase })}>{t("Ramener sur ce serveur")}</Btn>}</td></tr>; })}</Table></> : <p className="empty">{t("Aucune copie NEXUS dans cette destination.")}</p>}</Dialog>;
}

/** Export portable : un seul fichier chiffré, lisible par toute installation de NEXUS qui connaît la phrase. */
export function ExportDialog({ b, close }: { b: Any; close: () => void }) {
  const [p, setP] = useState(""), [again, setAgain] = useState(""), [id, setId] = useState(""), [url, setUrl] = useState("");
  return <Dialog title={t("Exporter {n}", { n: b.target })} onClose={close}>{id ? <><TaskView id={id} onEnd={(x: Any) => { if (x.status === "done") setUrl(x.result?.download ?? `/api/exports/${b.id}.nexus`); }} />{url && <a className="btn primary" href={url} download><Download size={16} />{t("Télécharger le fichier chiffré")}</a>}</> : <><div className="stack"><p>{t("Choisissez une phrase pour ce fichier. Elle n'est pas enregistrée : sans elle, l'export est illisible.")}</p>
    <Field label={t("Phrase")} help={t("12 caractères au minimum.")}><input autoFocus type="password" autoComplete="new-password" value={p} onChange={(e) => setP(e.target.value)} /></Field><Field label={t("Confirmer la phrase")} error={again && p !== again ? t("Les deux phrases sont différentes.") : undefined}><input type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} /></Field></div>
    <footer><Btn kind="primary" disabled={p.length < 12 || p !== again} run={async () => setId((await api("POST", `/backups/${b.id}/export`, { passphrase: p })).task)}>{t("Préparer l'export")}</Btn></footer></>}</Dialog>;
}
