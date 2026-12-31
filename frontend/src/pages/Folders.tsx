import { ArrowUp, Folder, FolderOpen } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { api, type Any } from "../api";
import { bytes, num, t } from "../prefs";
import { Btn, Dialog, Field, Note, useTask } from "../ui";

/** Parcourt les dossiers du serveur. Seuls leurs noms sont lus, et les dossiers protégés n'apparaissent pas. */
function Browse({ start, onClose, pick }: { start: string; onClose: () => void; pick: (p: string) => void }) {
  const [at, go] = useState(start), [l, setL] = useState<string[] | null>(null), [err, setErr] = useState(""), [sub, setSub] = useState("");
  useEffect(() => {
    let live = true; setL(null); setErr("");
    api("POST", "/folders", { path: at }).then((r) => live && setL(r.folders)).catch((e) => { if (!live) return; setErr(e.message); setL([]); });
    return () => { live = false; };
  }, [at]);
  const full = (at + (sub.trim() ? `/${sub.trim().replace(/^\/+|\/+$/g, "")}` : "")), deep = full.split("/").length > 2;
  return <Dialog title={t("Choisir un dossier du serveur")} onClose={onClose}><div className="stack">
    <div className="row"><button className="btn small" disabled={!at} onClick={() => { go(at.slice(0, at.lastIndexOf("/"))); setSub(""); }}><ArrowUp size={15} />{t("Dossier parent")}</button><code>{at || t("Volumes du serveur")}</code></div>
    {err && <Note kind="warn">{err}</Note>}
    <div className="folders" aria-busy={!l}>{!l ? <p className="muted">{t("Lecture…")}</p> : l.length ? l.map((x) => <button key={x} type="button" onClick={() => { go(x); setSub(""); }}><Folder size={17} aria-hidden />{at ? x.slice(at.length + 1) : x}</button>) : !err && <p className="empty">{t("Aucun sous-dossier.")}</p>}</div>
    <Field label={t("Nouveau sous-dossier (facultatif)")} help={t("NEXUS le créera ici, avec les bons droits.")}><input value={sub} maxLength={120} spellCheck={false} onChange={(e) => setSub(e.target.value)} /></Field></div>
    <footer><button className="btn" onClick={onClose}>{t("Annuler")}</button><button className="btn primary" disabled={!deep} onClick={() => { pick(full); onClose(); }}>{t("Choisir ce dossier")}</button></footer></Dialog>;
}

export function FolderField({ label, value, placeholder, help, set }: { label: string; value: string; placeholder?: string; help?: ReactNode; set: (v: string) => void }) {
  const [open, setOpen] = useState(false);
  return <div className="pick"><Field label={label} help={help}><input className="mono" value={value} placeholder={placeholder} spellCheck={false} onChange={(e) => set(e.target.value)} /></Field>
    <button type="button" className="btn small" aria-label={`${t("Parcourir")} : ${label}`} onClick={() => setOpen(true)}><FolderOpen size={15} />{t("Parcourir")}</button>
    {open && <Browse start="" onClose={() => setOpen(false)} pick={set} />}</div>;
}

/** Étape « Stockage » : chaque dossier de données peut être placé où l'on veut. */
export function Paths({ plan, o, put }: { plan: Any; o: Any; put: (k: string, key: string, v: string) => void }) {
  return <><h3>{t("Changer l'emplacement")}</h3><p className="muted">{t("Laissez vide pour garder l'emplacement proposé. Un dossier absent sera créé. Les dossiers du système, de Docker et de NEXUS restent protégés.")}</p>
    <div className="stack">{plan.mounts.filter((x: Any) => x.customizable).map((x: Any) => <FolderField key={x.key} label={x.key} value={o.paths[x.key] ?? ""} placeholder={x.source} help={x.user_path ? t("Le modèle prévoit ici vos fichiers personnels ({p}).", { p: x.user_path }) : undefined} set={(v) => put("paths", x.key, v)} />)}</div></>;
}

/** Carte « Données » : change le dossier d'une application installée. L'ancien est toujours gardé. */
export function ChangeFolder({ i, m, onClose }: { i: Any; m: Any; onClose: () => void }) {
  const task = useTask(), [path, setPath] = useState(""), [mode, setMode] = useState("copy"), [c, setC] = useState<Any>(null), moved = !!i.plan.options.paths[m.key];
  const edit = (p: string, k = mode) => { setPath(p); setMode(k); setC(null); };
  const check = async (p = path, k = mode) => setC(await api("POST", `/installs/${i.id}/folder/check`, { key: m.key, path: p, mode: k }));
  return <Dialog title={t("Changer de dossier")} onClose={onClose}><div className="stack">
    <p>{t("Dossier actuel de {k} :", { k: m.key })}<br /><code>{m.source}</code></p>
    <FolderField label={t("Nouveau dossier")} value={path} set={(v) => edit(v)} />
    <div role="radiogroup" aria-label={t("Que faire des données ?")} className="stack" style={{ gap: 6 }}>
      <label className="check"><input type="radio" name="mode" checked={mode === "copy"} onChange={() => edit(path, "copy")} /><span>{t("Copier les données actuelles dans ce dossier, nouveau ou vide")}</span></label>
      <label className="check"><input type="radio" name="mode" checked={mode === "use"} onChange={() => edit(path, "use")} /><span>{t("Utiliser le contenu de ce dossier tel quel, sans rien y copier")}</span></label></div>
    <div className="row"><Btn disabled={!path.trim()} run={() => check()}>{t("Vérifier ce dossier")}</Btn>{moved && <Btn run={async () => { edit("", "copy"); await check("", "copy"); }}>{t("Revenir à l'emplacement d'origine")}</Btn>}</div>
    {c && !c.ok && <Note kind="error">{c.error}</Note>}
    {c?.ok && <><Note kind="ok">{c.mode === "copy" ? t("{n} fichier(s), {s} à copier dans {p}. Place libre : {f}.", { n: num(c.files), s: bytes(c.bytes), p: c.new, f: bytes(c.free) }) : t("{p} est utilisable. Il contient {n} élément(s).", { p: c.new, n: num(c.entries) })}</Note>
      {c.used_by.length > 0 && <Note kind="warn">{t("Ce dossier est aussi utilisé par : {l}.", { l: c.used_by.join(", ") })}</Note>}
      {!m.read_only && !c.back && <Note kind="warn">{t("L'application pourra lire, modifier et effacer tout ce que contient ce dossier, et en changer les droits. Un sous-dossier réservé à l'application est plus sûr.")}</Note>}
      {c.mode === "use" && <Note kind="warn">{t("Ce dossier ne fera pas partie des sauvegardes de NEXUS. Les données actuelles ne seront plus visibles dans l'application.")}</Note>}
      <p className="muted">{t("L'application sera arrêtée pendant l'opération. Si elle ne redémarre pas, NEXUS remet l'ancien dossier. L'ancien dossier n'est jamais effacé.")}</p></>}</div>
    <footer><button className="btn" onClick={onClose}>{t("Annuler")}</button><Btn kind="primary" disabled={!c?.ok} run={() => task("POST", `/installs/${i.id}/folder`, { key: m.key, path, mode })}>{t("Changer de dossier")}</Btn></footer></Dialog>;
}
