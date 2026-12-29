import { Archive, Bot, Brain, Briefcase, Captions, ChartLine, ChevronLeft, ChevronRight, Clapperboard, Cloud, CodeXml, Container, Cpu, Database, Gamepad2, GraduationCap, HousePlug, Image, LayoutGrid, List, MessagesSquare, Network, Package, Printer, Rows3, Search, ServerCog, ShieldCheck, SlidersHorizontal, Sparkles, Star, Upload, Video, Wallet, Workflow, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi, type Any } from "../api";
import { bytes, getLang, num, pref, setPref, t } from "../prefs";
import { Card, Cmp, Empty, Fav, Field, ladder, levelName, Load, Logo, Note, Page, Risk, riskName, Score, stateName, Tabs, Tag, Trust, useCan } from "../ui";

export const catName = (c: Any) => (getLang() === "en" ? c.en : c.fr);
export const GPU: Record<string, string> = { none: "Aucun besoin connu", optional: "GPU recommandé", required: "GPU obligatoire" };
export const MAINT: Record<string, string> = { active: "Maintenance active", abandoned: "Projet abandonné", unknown: "Maintenance inconnue" };
const WARN = ["high-risk", "abandoned", "gpu-required", "insufficient", "freemium"], GOOD = ["ugreen-verified", "tested"];
export const kindOf = (id: string) => (GOOD.includes(id) ? "ok" : WARN.includes(id) ? "warn" : "");

/** Libellés des badges, chargés une fois. */
export function useBadges() {
  const m = useApi("/catalog/meta");
  return (id: string) => { const b = m.data?.badges.find((x: Any) => x.id === id); return b ? (getLang() === "en" ? b.en : b.fr) : id; };
}

export function AppCard({ a }: { a: Any }) {
  const NAMES: Record<string, string> = { "gpu-required": "GPU obligatoire", abandoned: "Projet abandonné", freemium: "Freemium" };
  const show = Object.keys(NAMES).filter((b) => a.badges?.includes(b));
  return <div className="tile"><Link className="app" to={`/store/${a.id}`}><div className="head"><Logo id={a.id} name={a.name} has={!!a.has_logo} size={48} /><div><h3>{a.name}</h3><small>{a.publisher || a.version}</small></div></div>
    <p>{a.summary || t("Aucune description fournie par les sources.")}</p><div className="foot"><Score a={a} /><Trust a={a} />{a.risk !== "low" && ["high", "critical"].includes(a.risk) ? <Risk level={a.risk} /> : show.slice(0, 1).map((b) => <Tag key={b} kind={kindOf(b)}>{t(NAMES[b])}</Tag>)}</div></Link><div className="acts"><Cmp id={a.id} name={a.name} /><Fav id={a.id} name={a.name} on={!!a.favorite} /></div></div>;
}

/** Filtres du volet : tous combinables entre eux et conservés dans l'adresse de la page. */
const MORE = ["risk", "source", "license", "arch", "max_memory", "gpu", "containers", "lab_min", "maintenance", "installed", "min_sources", "since"];
/** Chaque barreau de l'échelle de confiance correspond à un filtre exact du serveur. */
const RUNGS: [number, Record<string, string>][] = [[3, { state: "installable" }], [4, { lab_min: "4" }], [5, { lab_min: "5" }], [6, { badge: "ugreen-verified" }]];

function Catalog({ fixed = {} }: { fixed?: Record<string, string> }) {
  const [p, setP] = useSearchParams(), meta = useApi("/catalog/meta"), label = useBadges(), view = pref("view", "grid");
  const [text, setText] = useState(p.get("q") ?? ""), used = MORE.filter((k) => p.get(k)), [open, setOpen] = useState(false);
  const edit = (ch: Record<string, string>, replace = false) => setP((o) => { const n = new URLSearchParams(o); for (const [k, v] of Object.entries(ch)) if (v) n.set(k, v); else n.delete(k); if (!("page" in ch)) n.delete("page"); return n; }, { replace });
  const set = (k: string, v: string) => edit({ [k]: v }, k === "q");
  const urlQ = p.get("q") ?? "", badges = (p.get("badge") ?? "").split(",").filter(Boolean);
  const flip = (b: string) => set("badge", (badges.includes(b) ? badges.filter((x) => x !== b) : [...badges, b]).join(","));
  useEffect(() => { setText(urlQ); }, [urlQ]);
  useEffect(() => { if (text === urlQ) return; const i = setTimeout(() => set("q", text), 220); return () => clearTimeout(i); });
  const qs = new URLSearchParams(p);
  for (const [k, v] of Object.entries(fixed)) qs.set(k, v);
  const q = useApi(`/catalog/apps?${qs}`), m = meta.data, page = Number(p.get("page") ?? 1);
  const Sel = ({ k, label: l, children }: { k: string; label: string; children: Any }) => <select aria-label={l} value={p.get(k) ?? ""} onChange={(e) => set(k, e.target.value)}>{children}</select>;
  const F = ({ k, label: l, children }: { k: string; label: string; children: Any }) => (k in fixed ? null : <Field label={l}><Sel k={k} label={l}>{children}</Sel></Field>);
  const Chip = ({ on, children, go }: { on: boolean; children: Any; go: () => void }) => <button type="button" className="chip" aria-pressed={on} onClick={go}>{children}{on && <X size={14} aria-hidden />}</button>;
  const names = ladder(), active = used.length > 0 || badges.length > 0 || ["q", "state", "category", "favorite", "french"].some((k) => p.get(k) && !(k in fixed));
  const cat = m?.categories.find((c: Any) => c.id === (p.get("category") ?? ""));
  return <><div className="filters">
    <input type="search" aria-label={t("Rechercher dans cette liste")} placeholder={t("Nom, usage, éditeur…")} value={text} onChange={(e) => setText(e.target.value)} />
    {!fixed.category && <Sel k="category" label={t("Catégorie")}><option value="">{t("Toutes les catégories")}</option>{m?.categories.map((c: Any) => <option key={c.id} value={c.id}>{catName(c)} ({c.count})</option>)}</Sel>}
    {!fixed.sort && <Sel k="sort" label={t("Tri")}><option value="">{t("Pertinence")}</option><option value="trust">{t("Indice de confiance")}</option><option value="name">{t("Nom")}</option><option value="category">{t("Catégorie")}</option><option value="added">{t("Date d'ajout au catalogue")}</option><option value="certified">{t("Niveau d'essai réel")}</option><option value="light">{t("Consommation estimée")}</option><option value="popular">{t("Présentes dans le plus de sources")}</option><option value="stars">{t("Étoiles GitHub")}</option><option value="released">{t("Version la plus récente")}</option><option value="recent">{t("Modifiées récemment")}</option></Sel>}
    <button type="button" className="btn" aria-expanded={open} aria-controls="more-filters" onClick={() => setOpen(!open)}><SlidersHorizontal size={16} />{t("Filtres")}{used.length > 0 && ` (${used.length})`}</button>
    <div className="seg" role="radiogroup" aria-label={t("Présentation")}>{([["grid", t("Grille"), LayoutGrid], ["list", t("Liste"), List], ["dense", t("Vue compacte"), Rows3]] as const).map(([k, l, I]) => <button key={k} type="button" role="radio" aria-checked={view === k} aria-label={l} title={l} onClick={() => setPref("view", k)}><I size={17} /></button>)}</div></div>
    <div className="chips" role="group" aria-label={t("Filtres rapides")}>
      {RUNGS.filter(([, f]) => !Object.keys(f).some((k) => k in fixed)).map(([n, f]) => { const [k, v] = Object.entries(f)[0], on = k === "badge" ? badges.includes(v) : p.get(k) === v; return <Chip key={n} on={on} go={() => (k === "badge" ? flip(v) : set(k, on ? "" : v))}>{names[n - 1].name}</Chip>; })}
      <Chip on={badges.includes("open-source")} go={() => flip("open-source")}>{label("open-source")}</Chip><Chip on={badges.includes("ugreen")} go={() => flip("ugreen")}>{label("ugreen")}</Chip><Chip on={badges.includes("light")} go={() => flip("light")}>{label("light")}</Chip><Chip on={p.get("french") === "true"} go={() => set("french", p.get("french") ? "" : "true")}>{t("Décrites en français")}</Chip>
      {!("favorite" in fixed) && <Chip on={p.get("favorite") === "true"} go={() => set("favorite", p.get("favorite") ? "" : "true")}>{t("Mes favoris")}</Chip>}
      {active && <button type="button" className="link" onClick={() => { setText(""); setP({}); }}>{t("Tout effacer")}</button>}</div>
    <div className={`catalog ${open ? "open" : ""}`}><aside id="more-filters" hidden={!open} className="card facets" aria-label={t("Filtres")}><div className="stack">
      <F k="state" label={t("État")}><option value="">{t("Tous les états")}</option><option value="installable">{t("Installables")}</option><option value="tested,verified">{t("Testées pour de vrai")}</option>{m?.states.map((s: Any) => <option key={s.id} value={s.id}>{stateName(s.id)}</option>)}</F>
      <F k="lab_min" label={t("Certification du laboratoire")}><option value="">{t("Peu importe")}</option>{[4, 5, 6, 7, 8].map((x) => <option key={x} value={x}>{levelName(x)}</option>)}</F>
      <F k="risk" label={t("Niveau de sécurité")}><option value="">{t("Tous les risques")}</option>{["low", "moderate", "high", "critical"].map((r) => <option key={r} value={r}>{t("Risque")} {riskName(r).toLowerCase()}</option>)}</F>
      <F k="installed" label={t("Sur ce serveur")}><option value="">{t("Peu importe")}</option><option value="yes">{t("Déjà installées")}</option><option value="no">{t("Pas encore installées")}</option></F>
      <F k="containers" label={t("Nombre de conteneurs")}><option value="">{t("Peu importe")}</option><option value="one">{t("Un seul")}</option><option value="multi">{t("Plusieurs")}</option></F>
      <F k="license" label={t("Licence")}><option value="">{t("Toutes les licences")}</option><option value="open">{t("Libre")}</option><option value="known">{t("Déclarée")}</option><option value="unknown">{t("Non précisée")}</option></F>
      <F k="arch" label={t("Architecture")}><option value="">{t("Toutes")}</option><option value="amd64">AMD64</option><option value="arm64">ARM64</option></F>
      <F k="max_memory" label={t("Mémoire minimale demandée")}><option value="">{t("Peu importe")}</option>{[256, 512, 1024, 2048, 4096].map((x) => <option key={x} value={x}>{t("{v} au plus", { v: bytes(x * 1048576) })}</option>)}</F>
      {p.get("max_memory") && <small>{t("Seules les applications dont la mémoire est publiée ou mesurée peuvent répondre à ce filtre.")}</small>}
      <F k="gpu" label={t("Besoin de GPU")}><option value="">{t("Peu importe")}</option>{Object.entries(GPU).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}</F>
      <F k="source" label={t("Source")}><option value="">{t("Toutes les sources")}</option>{m?.sources.map((s: Any) => <option key={s.id} value={s.id}>{s.name}</option>)}</F>
      <F k="min_sources" label={t("Nombre de sources")}><option value="">{t("Peu importe")}</option>{[2, 3, 5].map((x) => <option key={x} value={x}>{t("{n} au moins", { n: x })}</option>)}</F>
      <F k="maintenance" label={t("Maintenance")}><option value="">{t("Peu importe")}</option>{Object.entries(MAINT).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}</F></div></aside>
      <div className="stack"><Load q={q}>{(d) => <><p className="muted" role="status">{t("{n} application(s) unique(s)", { n: num(d.total) })}{cat && !fixed.category && ` · ${catName(cat)}`}</p>
        {d.items.length ? <div className={`apps ${view === "grid" ? "" : view}`}>{d.items.map((a: Any) => <AppCard key={a.id} a={a} />)}</div> : fixed.favorite && !active ? <Empty icon={<Star size={26} />} title={t("Aucun favori pour l'instant")} action={<Link className="btn primary" to="/store">{t("Parcourir le catalogue")}</Link>}>{t("Touchez l'étoile d'une application pour la retrouver ici.")}</Empty> : <Empty icon={<Search size={26} />} title={t("Aucun résultat")}>{t("Aucune application ne correspond. Élargissez la recherche ou retirez un filtre.")}</Empty>}
        {d.total > d.size && <nav className="row" aria-label={t("Pages")}><button className="btn" disabled={page <= 1} onClick={() => { set("page", String(page - 1)); scrollTo(0, 0); }}><ChevronLeft size={16} />{t("Précédent")}</button><span>{t("Page {a} sur {b}", { a: page, b: Math.ceil(d.total / d.size) })}</span><button className="btn" disabled={page * d.size >= d.total} onClick={() => { set("page", String(page + 1)); scrollTo(0, 0); }}>{t("Suivant")}<ChevronRight size={16} /></button></nav>}</>}</Load></div></div></>;
}

export function Catalogue() {
  const can = useCan();
  return <Page title={t("Catalogue")} intro={t("Une fiche par application, même lorsqu'elle provient de plusieurs catalogues.")} actions={can("operator") && <Link className="btn" to="/store/import"><Upload size={16} />{t("Importer")}</Link>}><Catalog /></Page>;
}
export const Favorites = () => <Page title={t("Favoris")} intro={t("Propres à votre compte.")}><Catalog fixed={{ favorite: "true" }} /></Page>;

export const Popular = () => <Page title={t("Populaires")} intro={t("Classées par étoiles GitHub, telles que les sources les publient. NEXUS n'invente ni note, ni nombre de téléchargements.")}><Catalog fixed={{ sort: "stars" }} /></Page>;
export const Fresh = () => <Page title={t("Nouveautés")} intro={t("Les dernières applications arrivées dans le catalogue de ce serveur.")}><Catalog fixed={{ sort: "added" }} /></Page>;
export const Updated = () => <Page title={t("Récemment mises à jour")} intro={t("D'après la date de version publiée par les sources.")}><Catalog fixed={{ sort: "released" }} /></Page>;

export function Certified() {
  const [p, setP] = useSearchParams(), lv = p.get("niveau") === "6" ? "6" : p.get("niveau") === "4" ? "4" : "5";
  return <Page title={t("Applications certifiées")} intro={t("Installées pour de vrai par NEXUS sur un Docker isolé. Le nombre est petit parce que chaque essai est réel.")} actions={<Link className="btn" to="/lab">{t("Voir les essais")}</Link>}>
    <Tabs label={t("Niveau d'essai")} value={lv} onChange={(v) => setP({ niveau: v })} items={[{ id: "4", label: ladder()[3].name }, { id: "5", label: ladder()[4].name }, { id: "6", label: ladder()[5].name }]} />
    <Note>{ladder()[Number(lv) - 1].why}</Note><Catalog key={lv} fixed={lv === "6" ? { badge: "ugreen-verified" } : { lab_min: lv }} /></Page>;
}

const ICON: Record<string, typeof Bot> = { ai: Brain, agents: Bot, image: Image, video: Video, audio: Captions, automation: Workflow, games: Gamepad2, print3d: Printer, smarthome: HousePlug, backup: Archive, security: ShieldCheck, network: Network, database: Database, monitoring: ChartLine, docker: Container, multimedia: Clapperboard, cloud: Cloud, communication: MessagesSquare, education: GraduationCap, finance: Wallet, search: Search, development: CodeXml, sysadmin: ServerCog, productivity: Briefcase, nexus: Sparkles };
export function CatIcon({ id, size = 22 }: { id: string; size?: number }) { const I = ICON[id] ?? Package; return <I size={size} aria-hidden />; }

export function Categories() {
  const q = useApi("/catalog/meta");
  return <Page title={t("Catégories")} intro={t("Chaque application appartient à une seule catégorie, déduite de sa description et modifiable dans sa fiche.")}><Load q={q}>{(d) => { const l = d.categories.filter((c: Any) => c.count > 0 || c.custom); return l.some((c: Any) => c.count) ? <div className="cats">{[...l].sort((a: Any, b: Any) => Number(a.id === "other") - Number(b.id === "other") || b.count - a.count).map((c: Any) => <Link key={c.id} to={c.id === "ai" ? "/ai" : `/store?category=${c.id}`}><span><CatIcon id={c.id} /></span><span><strong>{catName(c)}</strong><small>{t("{n} application(s)", { n: num(c.count) })}</small></span></Link>)}</div> : <Empty icon={<Package size={26} />} title={t("Le catalogue est vide.")} action={<Link className="btn primary" to="/sources">{t("Synchroniser les sources")}</Link>} />; }}</Load></Page>;
}

export function AiApps() {
  const ai = useApi("/ai/status");
  return <Page title={t("Intelligence artificielle")} intro={t("Applications d'IA du catalogue et modèles locaux.")}>
    <Card title={<><Cpu size={17} aria-hidden /> {t("Modèles Ollama")}</>} actions={<Link to="/settings">{t("Configurer")}</Link>}><Load q={ai}>{(d) => d.reachable ? d.models.length ? <ul className="plain">{d.models.map((m: Any) => <li key={m.name}><code>{m.name}</code><small>{m.parameters}</small>{m.name === d.model && <Tag kind="info">{t("Utilisé par l'assistant")}</Tag>}</li>)}</ul> : <p className="empty">{t("Ollama répond, mais aucun modèle n'est installé.")}</p>
      : <Note kind="warn">{d.enabled ? d.error : t("Aucune adresse Ollama n'est configurée.")}</Note>}</Load></Card>
    <Catalog fixed={{ category: "ai" }} /></Page>;
}
