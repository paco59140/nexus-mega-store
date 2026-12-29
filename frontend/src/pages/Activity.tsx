import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { get, type Any } from "../api";
import { date, t } from "../prefs";
import { ACT_TABS, Btn, Card, Note, Page, Table, Tag, useCan } from "../ui";

const GROUP: Record<string, string> = { install: "Installations", control: "Démarrages et arrêts", update: "Mises à jour", backup: "Sauvegardes", restore: "Restaurations", sync: "Synchronisations", security: "Sécurité", other: "Autres" };
const KIND: Record<string, string> = { install: "Installation", uninstall: "Désinstallation", update: "Mise à jour", "update-check": "Recherche de mises à jour", backup: "Sauvegarde", restore: "Restauration", sync: "Synchronisation", scan: "Analyse de sécurité", diagnostic: "Diagnostic", start: "Démarrage", stop: "Arrêt", restart: "Redémarrage", startup: "Vérification au démarrage", recover: "Nettoyage repris" };
const RESULT = (r: string) => (r === "ok" ? t("Réussi") : r === "failed" ? t("Échec") : r === "cancelled" ? t("Annulé") : r);

export function Activity() {
  const can = useCan(), [f, set] = useState({ group: "", q: "", since: "", until: "", failed: false }), [rows, setRows] = useState<Any[] | null>(null), [more, setMore] = useState(false), [error, setError] = useState("");
  const day = (s: string, add = 0) => (s ? new Date(`${s}T00:00:00`).getTime() / 1000 + add : 0);
  const load = async (before = 0) => { try { const l = await get(`/activity?${new URLSearchParams({ group: f.group, q: f.q, since: String(day(f.since)), until: String(day(f.until, 86400)), failed: String(f.failed), before: String(before) })}`); setRows((o) => (before && o ? [...o, ...l] : l)); setMore(l.length === 100); setError(""); } catch (e) { setError((e as Error).message); } };
  useEffect(() => { if (!can("operator")) return; const i = setTimeout(() => void load(), 250); return () => clearTimeout(i); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [f]);
  if (!can("operator")) return <Page title={t("Activité")} sub={ACT_TABS()}><Note>{t("Le journal est réservé aux opérateurs et aux administrateurs.")}</Note></Page>;
  return <Page title={t("Activité")} intro={t("Qui a fait quoi, et avec quel résultat. Les secrets n'y figurent pas.")} sub={ACT_TABS()}>
    <div className="filters"><input type="search" aria-label={t("Filtrer")} placeholder={t("Application, utilisateur, action")} value={f.q} onChange={(e) => set({ ...f, q: e.target.value })} />
      <select aria-label={t("Type d'événement")} value={f.group} onChange={(e) => set({ ...f, group: e.target.value })}><option value="">{t("Tous les événements")}</option>{Object.entries(GROUP).filter(([k]) => k !== "other").map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}</select>
      <input type="date" aria-label={t("Depuis le")} title={t("Depuis le")} value={f.since} max={f.until || undefined} onChange={(e) => set({ ...f, since: e.target.value })} /><input type="date" aria-label={t("Jusqu'au")} title={t("Jusqu'au")} value={f.until} min={f.since || undefined} onChange={(e) => set({ ...f, until: e.target.value })} />
      <label className="check"><input type="checkbox" checked={f.failed} onChange={(e) => set({ ...f, failed: e.target.checked })} /><span>{t("Échecs et refus seulement")}</span></label></div>
    {error && <Note kind="error">{error}</Note>}
    <Card>{rows?.length ? <><Table caption={t("Journal d'activité")} head={[t("Date"), t("Événement"), t("Cible"), t("Utilisateur"), t("Résultat")]}>{rows.map((r) => <tr key={r.id}><td>{date(r.at)}</td><td>{KIND[r.action] ? t(KIND[r.action]) : r.action}<br /><small>{t(GROUP[r.group] ?? GROUP.other)}</small></td><td className="wrap">{["install", "control", "update"].includes(r.group) && KIND[r.action] && r.result === "ok" && r.target && r.target !== "tout" ? <Link to={`/apps/${r.target}`}>{r.target}</Link> : r.target || "–"}</td><td>{r.user ?? t("NEXUS")}</td><td className="wrap"><Tag kind={r.result === "ok" ? "ok" : "warn"}>{RESULT(r.result)}</Tag> <small>{r.detail}</small></td></tr>)}</Table>{more && <Btn run={() => load(rows[rows.length - 1].id)}>{t("Afficher la suite")}</Btn>}</> : <p className="empty">{rows ? t("Aucune entrée.") : t("Chargement")}</p>}</Card></Page>;
}
