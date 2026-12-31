import { Check, ChevronDown, CircleAlert, CircleCheck, CircleDashed, Info, Loader2, Scale, Star, TriangleAlert, X } from "lucide-react";
import { createContext, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";
import { api, get, type Any, type User } from "./api";
import { date, getCompare, num, setCompare, t } from "./prefs";

// --- session et droits ----------------------------------------------------------
export const Session = createContext<User | null>(null);
const ORDER = ["viewer", "operator", "admin"];
export const useCan = () => { const u = useContext(Session); return (r: User["role"]) => ORDER.indexOf(u?.role ?? "viewer") >= ORDER.indexOf(r); };
export const roleName = (r: string) => ({ viewer: t("Lecteur"), operator: t("Opérateur"), admin: t("Administrateur") })[r] ?? r;

/** État court du serveur, relu par la barre supérieure et partagé avec les pages. */
export const Status = createContext<Any>(null);
export const useStatus = () => useContext(Status);

// --- notifications --------------------------------------------------------------
type Toast = { id: number; kind: "ok" | "error"; text: string };
let push: (kind: Toast["kind"], text: string) => void = () => {};
export const toast = (text: string, kind: Toast["kind"] = "ok") => push(kind, text);
export function Toasts() {
  const [list, set] = useState<Toast[]>([]);
  useEffect(() => {
    let n = 0;
    push = (kind, text) => {
      const id = ++n;
      set((l) => [...l.slice(-3), { id, kind, text }]);
      setTimeout(() => set((l) => l.filter((x) => x.id !== id)), kind === "error" ? 9000 : 4500);
    };
  }, []);
  return <div className="toasts" role="status" aria-live="polite">{list.map((x) => (
    <div key={x.id} className={`toast ${x.kind}`}>{x.kind === "ok" ? <CircleCheck size={18} /> : <CircleAlert size={18} />}<span>{x.text}</span>
      <button className="icon" aria-label={t("Fermer")} onClick={() => set((l) => l.filter((y) => y.id !== x.id))}><X size={16} /></button></div>))}</div>;
}

// --- actions --------------------------------------------------------------------
export function Btn({ run, children, kind = "", icon, disabled, title, ...rest }: { run: () => unknown; children?: ReactNode; kind?: string; icon?: ReactNode; disabled?: boolean; title?: string; "aria-label"?: string }) {
  const [busy, set] = useState(false);
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  return <button type="button" className={`btn ${kind}`} disabled={disabled || busy} title={title} aria-busy={busy} {...rest} onClick={async () => {
    set(true);
    try { await run(); } catch (e) { toast((e as Error).message, "error"); }
    if (live.current) set(false);
  }}>{busy ? <Loader2 size={16} className="spin" /> : icon}{children && <span>{children}</span>}</button>;
}

/** Lance une opération en file et ouvre son suivi. */
export function useTask() {
  const nav = useNavigate();
  return async (method: string, path: string, body?: unknown) => { const r = await api(method, path, body); nav(`/tasks/${r.task}`); };
}

export function Dialog({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null), id = useId();
  useEffect(() => { const d = ref.current; if (d && !d.open) d.showModal?.(); return () => d?.close?.(); }, []);
  return <dialog ref={ref} className={wide ? "wide" : ""} aria-labelledby={id} onCancel={(e) => { e.preventDefault(); onClose(); }} onMouseDown={(e) => { if (e.target === ref.current) onClose(); }}>
    <div className="dlg"><header><h2 id={id}>{title}</h2><button className="icon" aria-label={t("Fermer")} onClick={onClose}><X size={20} /></button></header>{children}</div></dialog>;
}

export function Confirm({ title, children, word, action, danger = true, onClose, run }: { title: string; children: ReactNode; word?: string; action: string; danger?: boolean; onClose: () => void; run: () => Promise<unknown> }) {
  const [v, set] = useState("");
  return <Dialog title={title} onClose={onClose}>
    <div className="stack">{children}
      {word && <Field label={t("Pour confirmer, saisissez « {w} »", { w: word })}><input autoFocus value={v} onChange={(e) => set(e.target.value)} autoComplete="off" spellCheck={false} /></Field>}</div>
    <footer><button className="btn" onClick={onClose}>{t("Annuler")}</button><Btn kind={danger ? "danger" : "primary"} disabled={!!word && v !== word} run={async () => { await run(); onClose(); }}>{action}</Btn></footer>
  </Dialog>;
}

export function Field({ label, help, children, error }: { label: string; help?: ReactNode; children: ReactNode; error?: string }) {
  return <label className="field"><span>{label}</span>{children}{help && <small>{help}</small>}{error && <small className="err">{error}</small>}</label>;
}

export function Tabs({ items, value, onChange, label }: { items: { id: string; label: string }[]; value: string; onChange: (v: string) => void; label: string }) {
  const move = (e: { key: string; currentTarget: HTMLElement; preventDefault: () => void }) => {
    const d = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (!d) return;
    e.preventDefault();
    const i = (items.findIndex((x) => x.id === value) + d + items.length) % items.length;
    (e.currentTarget.children[i] as HTMLElement).focus(); onChange(items[i].id);
  };
  return <div className="seg" role="radiogroup" aria-label={label} onKeyDown={move}>{items.map((x) => <button key={x.id} type="button" role="radio" tabIndex={x.id === value ? 0 : -1} aria-checked={x.id === value} onClick={() => onChange(x.id)}>{x.label}</button>)}</div>;
}

// --- affichage ------------------------------------------------------------------
export function Page({ title, intro, actions, children, sub, bare }: { title: string; bare?: boolean; intro?: ReactNode; actions?: ReactNode; children: ReactNode; sub?: [string, string][] }) {
  useEffect(() => { document.title = `${title} · NEXUS MEGA STORE`; }, [title]);
  return <><header className={bare ? "sr" : "page"}><div><h1>{title}</h1>{intro && <p>{intro}</p>}</div>{actions && <div className="row">{actions}</div>}</header>
    {sub && <nav className="sub" aria-label={t("Rubriques")}>{sub.map(([to, l]) => <NavLink key={to} to={to} end>{l}</NavLink>)}</nav>}{children}</>;
}
/** Rubriques regroupées sous une seule entrée du menu. */
export const NAS_TABS = (): [string, string][] => [["/dashboard", t("Vue d'ensemble")], ["/monitoring", t("Surveillance")], ["/compatibility", t("Compatibilité")]];
export const DOCKER_TABS = (): [string, string][] => [["/docker", t("Vue d'ensemble")], ["/containers", t("Conteneurs")], ["/volumes", t("Volumes")], ["/images", t("Images Docker")]];
export const NET_TABS = (): [string, string][] => [["/networks", t("Réseaux et pare-feu")], ["/integrations", t("Intégrations et inventaire")]];
export const ACT_TABS = (): [string, string][] => [["/activity", t("Journal d'activité")], ["/tasks", t("Opérations")]];

/** Panneau dépliable pour les informations avancées. */
/** « À jour » seulement si le registre a répondu pour toutes les images. */
export function UpdateTag({ u, images }: { u: Any; images: Any[] }) {
  return u.available ? <Tag kind="info">{t("Disponible")}</Tag> : images.some((i) => i.error) ? <Tag kind="warn">{t("Vérification impossible")}</Tag> : <Tag kind="ok">{t("À jour")}</Tag>;
}
export function Panel({ title, hint, open, children }: { title: string; hint?: ReactNode; open?: boolean; children: ReactNode }) {
  return <details className="panel" open={open}><summary><h2>{title}</h2>{hint && <small>{hint}</small>}<ChevronDown size={18} aria-hidden /></summary><div className="stack">{children}</div></details>;
}
export function Empty({ icon, title, children, action }: { icon: ReactNode; title: string; children?: ReactNode; action?: ReactNode }) {
  return <div className="blank"><span aria-hidden>{icon}</span><h2>{title}</h2>{children && <p>{children}</p>}{action}</div>;
}
/** Origine d'une information : mesurée par NEXUS, annoncée par une source, ou absente. */
export function Fact({ k, children }: { k: "ok" | "est" | "none"; children?: ReactNode }) {
  const label = { ok: t("Vérifié par NEXUS"), est: t("Annoncé par les sources, non vérifié"), none: t("Information non disponible") }[k];
  return <span className={`fact ${k}`} title={label}>{k === "ok" ? <CircleCheck size={15} aria-hidden /> : k === "est" ? <Info size={15} aria-hidden /> : <CircleDashed size={15} aria-hidden />}<span>{children ?? t("non publié")}<span className="sr"> ({label})</span></span></span>;
}
export const FactKey = () => <p className="factkey"><Fact k="ok">{t("vérifié par NEXUS")}</Fact><Fact k="est">{t("annoncé par les sources")}</Fact><Fact k="none">{t("non publié")}</Fact></p>;

/** Bouton qui ouvre un volet, fermé par Échap, par un clic ailleurs ou par un lien suivi. */
export function Pop({ label, face, badge = 0, wide, onOpen, children, className = "icon" }: { label: string; face: ReactNode; badge?: number; wide?: boolean; onOpen?: () => void; children: ReactNode; className?: string }) {
  const [open, set] = useState(false), ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const out = (e: Event) => { if (!ref.current?.contains(e.target as Node)) set(false); }, esc = (e: KeyboardEvent) => { if (e.key === "Escape") { set(false); ref.current?.querySelector("button")?.focus(); } };
    addEventListener("pointerdown", out); addEventListener("keydown", esc);
    return () => { removeEventListener("pointerdown", out); removeEventListener("keydown", esc); };
  }, [open]);
  return <div className="pop" ref={ref}><button type="button" className={className} aria-label={badge ? `${label} (${badge})` : label} title={label} aria-expanded={open} onClick={() => { if (!open) onOpen?.(); set(!open); }}>{face}{badge > 0 && <b className="badge" aria-hidden>{badge > 9 ? "9+" : badge}</b>}</button>
    {open && <div className={`sheet ${wide ? "wide" : ""}`} role="group" aria-label={label} onClick={(e) => { if ((e.target as HTMLElement).closest("a")) set(false); }}>{children}</div>}</div>;
}
export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return <section className={`card ${className}`}>{(title || actions) && <header><h2>{title}</h2>{actions}</header>}{children}</section>;
}
export function Load({ q, children, empty }: { q: { data: Any; error: string; loading: boolean; reload: () => void }; children: (d: Any) => ReactNode; empty?: string }) {
  if (q.data == null) return q.error ? <Note kind="error">{q.error} <button className="link" onClick={q.reload}>{t("Réessayer")}</button></Note> : <div className="skeleton" role="status" aria-label={t("Chargement")} />;
  return <>{q.error && <Note kind="warn">{t("Données peut-être anciennes :")} {q.error}</Note>}{empty && Array.isArray(q.data) && !q.data.length ? <p className="empty">{empty}</p> : children(q.data)}</>;
}
export function Note({ kind = "info", children }: { kind?: "info" | "ok" | "warn" | "error"; children: ReactNode }) {
  const I = { info: Info, ok: CircleCheck, warn: TriangleAlert, error: CircleAlert }[kind];
  return <div className={`note ${kind}`} role={kind === "error" ? "alert" : undefined}><I size={18} aria-hidden /><div>{children}</div></div>;
}
export function Tag({ kind = "", children }: { kind?: string; children: ReactNode }) { return <span className={`tag ${kind}`}>{children}</span>; }

const RISK: Record<string, [string, string]> = { low: ["ok", "Faible"], moderate: ["info", "Modéré"], high: ["warn", "Élevé"], critical: ["error", "Critique"], unknown: ["", "Inconnu"] };
export const riskName = (r: string) => t(RISK[r]?.[1] ?? "Inconnu");
export const Risk = ({ level }: { level: string }) => <Tag kind={RISK[level]?.[0]}>{t("Risque")} {riskName(level).toLowerCase()}</Tag>;
const STATE: Record<string, [string, string]> = { discovered: ["", "Découverte"], metadata: ["", "Métadonnées disponibles"], incomplete: ["warn", "Modèle incomplet"], valid: ["info", "Modèle valide"], compatible: ["info", "Compatible théoriquement"], tested: ["ok", "Installation testée"], verified: ["ok", "Vérifiée"], incompatible: ["error", "Incompatible"], deprecated: ["warn", "Dépréciée"], blocked: ["error", "Bloquée pour raison de sécurité"] };
export const stateName = (s: string) => t(STATE[s]?.[1] ?? s);
export const State = ({ s }: { s: string }) => <Tag kind={STATE[s]?.[0]}>{stateName(s)}</Tag>;
const RUN: Record<string, [string, string]> = { running: ["ok", "Active"], stopped: ["", "Arrêtée"], partial: ["warn", "Partiellement démarrée"], missing: ["error", "En erreur : conteneurs absents"], removed: ["", "Désinstallée, données conservées"], installing: ["info", "Installation en cours"], exited: ["", "Arrêté"], created: ["", "Créé"], restarting: ["warn", "Redémarre en boucle"], paused: ["warn", "En pause"], dead: ["error", "En erreur"], updating: ["info", "Mise à jour en cours"], backing: ["info", "Sauvegarde en cours"], restoring: ["info", "Restauration en cours"], moving: ["info", "Changement de dossier en cours"], broken: ["error", "À réparer"], unknown: ["", "État inconnu"],
  queued: ["", "En attente"], done: ["ok", "Terminée"], failed: ["error", "Échec"], cancelled: ["warn", "Annulée"], interrupted: ["warn", "Interrompue"], "never": ["", "Jamais synchronisée"], ok: ["ok", "Synchronisée"], error: ["error", "En erreur"], syncing: ["info", "Synchronisation"] };
export const runName = (s: string) => t(RUN[s]?.[1] ?? s);
export const Run = ({ s, task }: { s: string; task?: boolean }) => <Tag kind={task && s === "running" ? "info" : RUN[s]?.[0]}>{task && s === "running" ? t("En cours") : runName(s)}</Tag>;

export function Logo({ id, name, has, size = 44 }: { id: string | null; name: string; has: boolean; size?: number }) {
  const [bad, set] = useState(false);
  return <span className="logo" style={{ width: size, height: size }} aria-hidden>{has && id && !bad ? <img src={`/api/catalog/apps/${encodeURIComponent(id)}/logo`} alt="" loading="lazy" width={size} height={size} onError={() => set(true)} /> : <b style={{ fontSize: size * 0.42 }}>{name.slice(0, 1).toUpperCase()}</b>}</span>;
}

/** Échelle de confiance : ce que NEXUS sait vraiment d'une application, du simple nom relevé à l'essai sur un vrai NAS. */
const LADDER: [string, string][] = [["Référencée", "Son nom figure dans au moins une source."], ["Modèle disponible", "Une source fournit une partie de sa configuration."], ["Installable selon l'analyse", "Modèle complet et conforme aux règles, jamais installé pour de vrai."], ["Réellement testée", "Installée par NEXUS sur un vrai Docker."], ["Certifiée", "Installée, et son service a répondu à une vraie requête."], ["Vérifiée sur UGOS", "Essayée avec succès sur un vrai NAS UGREEN."]];
export const ladder = () => LADDER.map(([a, b]) => ({ name: t(a), why: t(b) }));
export function trust(a: Any): number {
  const ids = (a.badges ?? []).map((b: Any) => b.id ?? b), lab = Array.isArray(a.lab) ? Math.max(0, ...a.lab.filter((r: Any) => r.status === "réussi").map((r: Any) => r.level)) : a.lab ?? 0;
  if (ids.includes("ugreen-verified")) return 6;
  if (lab >= 5) return 5;
  if (lab >= 4 || ["tested", "verified"].includes(a.state)) return 4;
  return ["valid", "compatible"].includes(a.state) ? 3 : ["incomplete", "blocked", "incompatible", "deprecated"].includes(a.state) ? 2 : 1;
}
export function Trust({ a, big }: { a: Any; big?: boolean }) {
  const n = trust(a), l = ladder(), stop = ["blocked", "incompatible", "deprecated"].includes(a.state);
  if (big) return <ol className="ladder">{l.map((x, i) => <li key={x.name} className={i < n ? "on" : ""}><span aria-hidden>{i < n ? <Check size={14} /> : i + 1}</span><div><strong>{x.name}{i + 1 === n && <span className="sr"> ({t("niveau atteint")})</span>}</strong><small>{x.why}</small></div></li>)}</ol>;
  return <span className={`trust ${stop ? "stop" : n >= 4 ? "real" : ""}`} title={l[n - 1].why}><span className="rungs" aria-hidden>{l.map((x, i) => <i key={x.name} className={i < n ? "on" : ""} />)}</span><span>{stop ? stateName(a.state) : l[n - 1].name}</span></span>;
}

/** Indice de confiance sur 100, calculé par NEXUS. Peu de données : aucun chiffre affiché. */
export function Score({ a }: { a: Any }) {
  const v = typeof a.trust === "object" ? a.trust?.score : a.trust, c = typeof a.trust === "object" ? a.trust?.coverage : a.coverage;
  if (v == null) return null;
  if (c < 40) return <span className="score none" title={t("Trop peu de données publiées pour donner un indice.")}>–</span>;
  return <span className={`score ${v >= 70 ? "ok" : v >= 45 ? "" : "low"}`} title={t("Indice de confiance NEXUS : {n} sur 100, avec {c} % des données connues.", { n: v, c })}>{v}<small>/100</small></span>;
}

const LEVEL: Record<number, string> = { 0: "L0 Découverte", 1: "L1 Métadonnées vérifiées", 2: "L2 Modèle valide", 3: "L3 Images disponibles", 4: "L4 Installation réussie", 5: "L5 Service vérifié", 6: "L6 Restauration vérifiée", 7: "L7 Mise à jour et retour vérifiés", 8: "L8 Vérifiée sur UGREEN" };
export const levelName = (n: number) => t(LEVEL[n] ?? String(n));
export const Level = ({ n }: { n: number }) => <Tag kind={n >= 5 ? "ok" : n >= 4 ? "info" : ""}>{levelName(n)}</Tag>;

/** Favori personnel : enregistré sur le serveur, propre à chaque compte. */
export function Fav({ id, on, name, big }: { id: string; on: boolean; name: string; big?: boolean }) {
  const [v, set] = useState(on);
  useEffect(() => set(on), [on]);
  const label = v ? t("Retirer {n} des favoris", { n: name }) : t("Ajouter {n} aux favoris", { n: name });
  const flip = async () => { set(!v); try { await api(v ? "DELETE" : "PUT", `/catalog/apps/${id}/favorite`); } catch (e) { set(v); toast((e as Error).message, "error"); } };
  return <button type="button" className={big ? "btn fav" : "icon fav"} aria-pressed={v} aria-label={label} title={label} onClick={() => void flip()}><Star size={18} fill={v ? "currentColor" : "none"} />{big && <span>{v ? t("Favori") : t("Ajouter aux favoris")}</span>}</button>;
}

/** Ajoute ou retire l'application du comparateur. */
export function Cmp({ id, name, big }: { id: string; name: string; big?: boolean }) {
  const l = getCompare(), on = l.includes(id), label = on ? t("Retirer {n} du comparateur", { n: name }) : t("Comparer {n}", { n: name });
  return <button type="button" className={big ? "btn cmp" : "icon cmp"} aria-pressed={on} aria-label={label} title={label} onClick={() => { if (!on && l.length >= 4) return toast(t("Quatre applications au plus dans le comparateur."), "error"); setCompare(on ? l.filter((x) => x !== id) : [...l, id]); }}><Scale size={17} />{big && <span>{on ? t("Dans le comparateur") : t("Comparer")}</span>}</button>;
}

/** Explication d'un échec : cause probable et corrections, jamais appliquées sans l'utilisateur. */
export function Diagnosis({ d }: { d: Any }) {
  if (!d) return null;
  return <div className="diag"><h3>{d.title}</h3><p>{d.why}</p>{d.fixes?.length > 0 && <><strong>{t("Que faire")}</strong><ul>{d.fixes.map((x: string) => <li key={x}>{x}</li>)}</ul></>}{d.proof && <details><summary>{t("Indice relevé dans les journaux")}</summary><pre className="block">{d.proof}</pre></details>}</div>;
}

export function Table({ head, children, caption }: { head: string[]; children: ReactNode; caption: string }) {
  const ref = useRef<HTMLTableSectionElement>(null);
  // Sur téléphone, chaque ligne devient une fiche : l'intitulé de colonne est repris devant la valeur.
  useEffect(() => { for (const r of ref.current?.rows ?? []) [...r.cells].forEach((c, i) => { c.dataset.h = head[i] ?? ""; }); });
  return <div className="scroll" tabIndex={0} role="region" aria-label={caption}><table><caption className="sr">{caption}</caption><thead><tr>{head.map((h, i) => <th key={i} scope="col">{h || <span className="sr">{t("Actions")}</span>}</th>)}</tr></thead><tbody ref={ref}>{children}</tbody></table></div>;
}

export function Meter({ label, value, max, text }: { label: string; value: number | null; max: number; text: string }) {
  const p = value == null || !max ? 0 : Math.min(100, (value / max) * 100);
  return <div className="meter"><div><span>{label}</span><strong>{text}</strong></div><div className="bar" role="meter" aria-label={label} aria-valuenow={Math.round(p)} aria-valuemin={0} aria-valuemax={100} aria-valuetext={text}><i className={p > 90 ? "crit" : p > 75 ? "warn" : ""} style={{ width: `${p}%` }} /></div></div>;
}

/** Courbe à une seule série, avec repère au survol et tableau équivalent. */
export function Line({ points, label, format }: { points: { at: number; v: number | null }[]; label: string; format: (v: number) => string }) {
  const [hot, set] = useState<number | null>(null);
  const p = points.filter((x): x is { at: number; v: number } => x.v != null);
  if (p.length < 2) return <p className="empty">{t("Pas encore assez de mesures pour tracer une courbe.")}</p>;
  const W = 640, H = 150, L = 4, top = Math.max(...p.map((x) => x.v)) * 1.1 || 1, a = p[0].at, b = p[p.length - 1].at;
  const X = (x: number) => L + ((x - a) / (b - a || 1)) * (W - 2 * L), Y = (v: number) => H - 6 - (v / top) * (H - 18);
  const h = hot == null ? null : p[hot];
  const step = Math.max(1, Math.ceil(p.length / 24));
  return <figure className="line"><figcaption><span>{label}</span><strong>{h ? `${format(h.v)} · ${date(h.at)}` : `${format(p[p.length - 1].v)} · ${t("max. {v}", { v: format(Math.max(...p.map((x) => x.v))) })}`}</strong></figcaption>
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${label} : ${format(p[p.length - 1].v)}`} onPointerLeave={() => set(null)}
      onPointerMove={(e) => { const r = e.currentTarget.getBoundingClientRect(), at = a + ((e.clientX - r.left) / r.width) * (b - a); let k = 0; p.forEach((x, i) => { if (Math.abs(x.at - at) < Math.abs(p[k].at - at)) k = i; }); set(k); }}>
      {[0, 0.5, 1].map((g) => <line key={g} className="grid" x1={0} x2={W} y1={Y((top / 1.1) * g)} y2={Y((top / 1.1) * g)} />)}
      <polyline points={p.map((x) => `${X(x.at)},${Y(x.v)}`).join(" ")} />
      {h && <><line className="cross" x1={X(h.at)} x2={X(h.at)} y1={0} y2={H} /><ellipse cx={X(h.at)} cy={Y(h.v)} rx={4} ry={4} /></>}
    </svg>
    <details><summary>{t("Voir le tableau")}</summary><Table caption={label} head={[t("Date"), label]}>{p.filter((_, i) => i % step === 0).map((x) => <tr key={x.at}><td>{date(x.at)}</td><td>{format(x.v)}</td></tr>)}</Table></details></figure>;
}

/** Étapes affichées d'une installation, d'après l'étape réelle du moteur (8 au total). Aucun pourcentage n'est inventé. */
const STAGES: [string, number][] = [["Préparation", 1], ["Téléchargement", 3], ["Création des ressources", 4], ["Démarrage", 6], ["Vérification", 7]];
export function Stages({ task }: { task: Any }) {
  const cur = STAGES.reduce((k, [, from], i) => (task.step >= from ? i : k), 0), ok = task.status === "done", ko = ["failed", "cancelled", "interrupted"].includes(task.status);
  return <ol className="stages" aria-label={t("Étapes de l'installation")}>{[...STAGES.map(([n], i) => ({ n: t(n), s: ok || i < cur ? "done" : i > cur ? "" : ko ? "bad" : "live" })), { n: ko ? t("Installation échouée") : t("Installation terminée"), s: ok ? "done" : ko ? "bad" : "" }].map((x) => <li key={x.n} className={x.s} aria-current={x.s === "live" ? "step" : undefined}><span aria-hidden>{x.s === "done" ? <Check size={15} /> : x.s === "bad" ? <X size={15} /> : x.s === "live" ? <Loader2 size={15} className="spin" /> : null}</span>{x.n}</li>)}</ol>;
}

/** Suivi en direct d'une opération : étapes, journal, annulation. */
export function TaskView({ id, onEnd }: { id: string; onEnd?: (t: Any) => void }) {
  const can = useCan();
  const [task, setTask] = useState<Any>(null), [logs, setLogs] = useState<Any[]>([]), [error, setError] = useState("");
  const box = useRef<HTMLDivElement>(null), end = useRef(onEnd);
  end.current = onEnd;
  useEffect(() => {
    setTask(null); setLogs([]); setError("");
    let es: EventSource | null = null, stop = false;
    get(`/tasks/${id}`).then((x) => {
      if (stop) return;
      setTask(x); setLogs(x.logs);
      if (!["queued", "running"].includes(x.status)) return;
      es = new EventSource(`/api/tasks/${id}/stream`);
      es.onopen = () => setLogs([]);
      es.addEventListener("log", (e) => { const l = JSON.parse((e as MessageEvent).data); setLogs((o) => (o.some((k) => k.id === l.id) ? o : [...o, l])); });
      es.addEventListener("task", (e) => { const c = JSON.parse((e as MessageEvent).data); setTask((o: Any) => { const n = { ...o, ...c }; if (!["queued", "running"].includes(n.status)) end.current?.(n); return n; }); if (c.status === "failed") void get(`/tasks/${id}`).then((x) => { if (!stop) setTask(x); }).catch(() => {}); });
      es.addEventListener("end", () => es?.close());
    }).catch((e) => setError(e.message));
    return () => { stop = true; es?.close(); };
  }, [id]);
  useEffect(() => { const b = box.current; if (b) b.scrollTop = b.scrollHeight; }, [logs]);
  if (error) return <Note kind="error">{error}</Note>;
  if (!task) return <div className="skeleton" />;
  const live = ["queued", "running"].includes(task.status);
  return <div className="stack">
    <div className="row between"><div className="row"><Run s={task.status} task /><span>{task.message}</span></div>
      {live && can("operator") && <Btn run={async () => { await api("POST", `/tasks/${id}/cancel`); toast(t("Annulation demandée")); }}>{t("Annuler l'opération")}</Btn>}</div>
    {task.kind === "install" ? <Stages task={task} /> : task.steps > 0 && <div className="bar big" role="progressbar" aria-label={t("Progression")} aria-valuenow={task.step} aria-valuemin={0} aria-valuemax={task.steps} aria-valuetext={t("Étape {a} sur {b}", { a: task.step, b: task.steps })}><i style={{ width: `${((task.status === "done" ? task.steps : Math.max(0, task.step - 1)) / task.steps) * 100}%` }} /></div>}
    {task.steps > 0 && <small>{t("Étape {a} sur {b}", { a: task.step, b: task.steps })}</small>}
    {task.error && <Note kind="error">{task.error}</Note>}
    <Diagnosis d={task.diagnosis} />
    {task.status === "done" && task.result?.url && <Note kind="ok">{t("L'application est disponible :")} <a href={task.result.url} target="_blank" rel="noreferrer noopener">{task.result.url}</a></Note>}
    {task.status === "done" && task.result?.restart_required && <Note kind="warn">{t("Redémarrez les conteneurs NEXUS pour appliquer la restauration.")}</Note>}
    {task.status === "done" && task.result?.install && <p><Link to={`/apps/${task.result.install}`}>{t("Ouvrir la fiche de l'installation")}</Link></p>}
    <details className="panel" open={task.kind !== "install" || task.status === "failed"}><summary><h2>{t("Journal technique")}</h2><small>{t("{n} ligne(s)", { n: logs.length })}</small><ChevronDown size={18} aria-hidden /></summary><div className="logs" ref={box} tabIndex={0} role="log" aria-label={t("Journal de l'opération")}>{logs.map((l) => <div key={l.id} className={l.level}><time>{new Date(l.at * 1000).toLocaleTimeString()}</time><pre>{l.text}</pre></div>)}</div></details>
  </div>;
}

export function Stat({ label, value, to, hint }: { label: string; value: ReactNode; to?: string; hint?: string }) {
  const c = <><strong>{typeof value === "number" ? num(value) : value}</strong><span>{label}</span>{hint && <small>{hint}</small>}</>;
  return to ? <Link className="stat" to={to}>{c}</Link> : <div className="stat">{c}</div>;
}
/** Copie qui fonctionne aussi en HTTP sur le réseau local, où l'API du presse-papiers est refusée par le navigateur. */
export async function copy(text: string) {
  if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
  else {
    const a = document.createElement("textarea"); a.value = text; (document.querySelector("dialog[open]") ?? document.body).append(a); a.select();
    const ok = document.execCommand("copy"); a.remove();
    if (!ok) throw new Error(t("Copie refusée par le navigateur. Sélectionnez le texte à la main."));
  }
  toast(t("Copié"));
}
export const safeUrl = (u: string) => (/^https?:\/\//i.test(u) ? u : undefined);
export const Ext = ({ href, children }: { href: string; children: ReactNode }) => (safeUrl(href) ? <a href={href} target="_blank" rel="noreferrer noopener">{children}</a> : <>{children}</>);
