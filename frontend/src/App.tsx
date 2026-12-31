import { Activity as Pulse, Archive, Award, Bell, BellRing, Bot, Boxes, CircleAlert, CircleCheck, FlaskConical, Gauge, HardDrive, House, LayoutGrid, Loader2, LogOut, Menu, Network, Palette, PanelLeftClose, PanelLeftOpen, Scale, Search, Settings as Cog, ShieldCheck, Shapes, Star, TriangleAlert, CircleQuestionMark, Container, History, Sparkles, TrendingUp } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useRef, useState, type ComponentType } from "react";
import { Link, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { api, forget, get, setCsrf, setOnLogout, useApi, type Any, type User } from "./api";
import { Gate } from "./pages/Gate";
import { ACCENTS, ago, bytes, getAccent, getCompare, getDensity, getLang, getTheme, num, onPrefs, pref, setAccent, setCompare, setDensity, setPref, setTheme, t, type Accent, type Density, type Theme } from "./prefs";
import { Logo, Meter, Note, Page, Pop, roleName, Session, Status, Tabs, Toasts, toast, Trust } from "./ui";

/** Chaque page est chargée à la première visite : l'accueil ne télécharge que son propre code. */
const page = (load: () => Promise<Any>, name: string) => lazy(() => load().then((m) => ({ default: m[name] as ComponentType<Any> })));
const Centre = () => import("./pages/Centre"), Store = () => import("./pages/Store"), Docker = () => import("./pages/Docker"), Ops = () => import("./pages/Operations"), Watch = () => import("./pages/Watch"), Admin = () => import("./pages/Admin"), Lab_ = () => import("./pages/Lab"), Inst = () => import("./pages/Installs");
const P = {
  Home: page(() => import("./pages/Home"), "Home"), Dashboard: page(() => import("./pages/Dashboard"), "Dashboard"), Catalogue: page(Store, "Catalogue"), Categories: page(Store, "Categories"), Certified: page(Store, "Certified"), Favorites: page(Store, "Favorites"), AiApps: page(Store, "AiApps"),
  AppPage: page(() => import("./pages/AppPage"), "AppPage"), Compare: page(() => import("./pages/Compare"), "Compare"), Install: page(() => import("./pages/Install"), "Install"), Import: page(() => import("./pages/Import"), "Import"), Installs: page(Inst, "Installs"), InstallDetail: page(Inst, "InstallDetail"),
  Containers: page(Docker, "Containers"), Images: page(Docker, "Images"), Networks: page(Docker, "Networks"), Volumes: page(Docker, "Volumes"), TasksPage: page(Ops, "TasksPage"), TaskPage: page(Ops, "TaskPage"), Updates: page(Ops, "Updates"), Backups: page(Ops, "Backups"), Security: page(Watch, "Security"), Monitoring: page(Watch, "Monitoring"),
  Configure: page(() => import("./pages/Configure"), "Configure"), ConfigureExternal: page(() => import("./pages/Configure"), "ConfigureExternal"),
  Assistant: page(() => import("./pages/Assistant"), "Assistant"), Centre: page(Centre, "Centre"), Compatibility: page(Centre, "Compatibility"), Help: page(() => import("./pages/Help"), "Help"), Popular: page(Store, "Popular"), Fresh: page(Store, "Fresh"), Updated: page(Store, "Updated"), Lab: page(Lab_, "Lab"), Integrations: page(Lab_, "Integrations"), Activity: page(() => import("./pages/Activity"), "Activity"), Settings: page(Admin, "Settings"), Sources: page(Admin, "Sources"),
};

export const MENU: [string, [string, string, typeof House][]][] = [
  ["", [["/", "Accueil", House]]],
  ["Magasin", [["/store", "Catalogue", LayoutGrid], ["/categories", "Catégories", Shapes], ["/popular", "Populaires", TrendingUp], ["/new", "Nouveautés", Sparkles], ["/updated", "Récemment mises à jour", History], ["/certified", "Applications certifiées", Award], ["/favorites", "Favoris", Star], ["/compare", "Comparateur", Scale]]],
  ["Mon serveur", [["/dashboard", "Tableau de bord", Gauge], ["/apps", "Applications installées", Boxes], ["/docker", "Centre Docker", Container], ["/updates", "Mises à jour", BellRing], ["/backups", "Sauvegardes", Archive]]],
  ["Outils", [["/assistant", "Assistant IA", Bot], ["/lab", "Laboratoire", FlaskConical]]],
  ["Contrôle", [["/security", "Sécurité", ShieldCheck], ["/networks", "Réseau", Network], ["/activity", "Activité", Pulse], ["/sources", "Sources", HardDrive], ["/settings", "Paramètres", Cog], ["/help", "Aide", CircleQuestionMark]]],
];
/** Pages rangées sous une entrée du menu, qui reste allumée quand on les ouvre. */
const UNDER: Record<string, string> = { "/monitoring": "/dashboard", "/compatibility": "/dashboard", "/containers": "/docker", "/volumes": "/docker", "/images": "/docker", "/integrations": "/networks", "/tasks": "/activity", "/ai": "/categories" };

export function App() {
  const [, redraw] = useState(0);
  useEffect(() => onPrefs(() => redraw((n) => n + 1)), []);
  const [st, set] = useState<{ setup_required: boolean; user: User | null } | null>(null), [error, setError] = useState("");
  const load = useCallback(() => {
    get("/auth/state").then((x) => { setCsrf(x.user?.csrf ?? ""); forget(); set(x); setError(""); }).catch((e) => setError(e.message));
  }, []);
  useEffect(() => { setOnLogout(load); load(); }, [load]);
  if (error && !st) return <div className="gate"><div className="card"><Note kind="error">{error}</Note><button className="btn" onClick={load}>{t("Réessayer")}</button></div></div>;
  if (!st) return null;
  return <div key={getLang()} style={{ display: "contents" }}>
    {st.user ? <Session.Provider value={st.user}><Shell user={st.user} reload={load} /></Session.Provider> : <Gate setup={st.setup_required} done={load} />}<Toasts /></div>;
}

function Shell({ user, reload }: { user: User; reload: () => void }) {
  const [open, setOpen] = useState(false), loc = useLocation(), mini = pref("menu") === "mini", st = useApi("/status", 8000), cmp = getCompare();
  useEffect(() => { setOpen(false); window.scrollTo(0, 0); }, [loc.pathname]);
  useEffect(() => { const f = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); }; addEventListener("keydown", f); return () => removeEventListener("keydown", f); }, []);
  // Une opération suivie qui vient de finir est annoncée une seule fois, sans interrompre la page.
  const seen = useRef<Set<string> | null>(null);
  useEffect(() => {
    const l = st.data?.recent; if (!l) return;
    if (seen.current && !loc.pathname.startsWith("/tasks/") && !loc.pathname.includes("/install/")) for (const x of l) if (!seen.current.has(x.id) && !["scan", "diagnostic"].includes(x.kind)) toast(`${x.title} : ${x.status === "done" ? t("terminée") : t("non aboutie")}`, x.status === "done" ? "ok" : "error");
    seen.current = new Set(l.map((x: Any) => x.id));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [st.data]);
  const base = "/" + (loc.pathname.split("/")[1] ?? ""), on = UNDER[base] ?? base, count: Record<string, number> = { "/updates": st.data?.updates ?? 0, "/backups": st.data?.broken?.length ?? 0 };
  return <Status.Provider value={st.data}><div className={`shell ${mini ? "mini" : ""}`}>
    <a className="skip" href="#main">{t("Aller au contenu")}</a>
    <aside className={`side ${open ? "open" : ""}`} id="menu">
      <Link to="/" className="brand" aria-label="NEXUS Mega Store"><img src="/icon.svg" alt="" /><span>NEXUS<small>Mega Store</small></span></Link>
      <nav aria-label={t("Menu principal")}>{MENU.map(([g, l]) => <div key={g} style={{ display: "contents" }}>{g && <h2><span>{t(g)}</span></h2>}{l.map(([to, name, I]) => <Link key={to} to={to} className={on === to ? "active" : ""} aria-current={on === to ? "page" : undefined} aria-label={mini ? t(name) : undefined} title={mini ? t(name) : undefined}><I size={19} aria-hidden /><span>{t(name)}</span>{count[to] > 0 && <b className="badge">{count[to]}</b>}</Link>)}</div>)}</nav>
      <footer><small><strong>NEXUS MEGA STORE V{st.data?.version ?? "1.2.3"}</strong>UNIVERSAL DOCKER EDITOR.</small><button className="icon fold" aria-label={mini ? t("Déplier le menu") : t("Replier le menu")} title={mini ? t("Déplier le menu") : t("Replier le menu")} onClick={() => setPref("menu", mini ? "" : "mini")}>{mini ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}</button></footer>
    </aside>
    <div onClick={() => open && setOpen(false)}>
      <div className="top">
        <button className="icon menu" aria-label={t("Ouvrir le menu")} aria-expanded={open} aria-controls="menu" onClick={(e) => { e.stopPropagation(); setOpen(!open); }}><Menu size={22} /></button>
        <Find keys />
        <div className="me"><Nas s={st.data} error={st.error} /><Running s={st.data} /><Bells s={st.data} /><Look />
          <Pop label={t("Mon profil")} face={<span className="avatar" aria-hidden>{user.username.slice(0, 1).toUpperCase()}</span>}><div><strong>{user.username}</strong><br /><small>{roleName(user.role)}</small></div><Link to="/settings">{t("Mon compte et les réglages")}</Link><button className="btn" onClick={() => api("POST", "/auth/logout").finally(reload)}><LogOut size={16} />{t("Se déconnecter")}</button></Pop></div>
      </div>
      <main id="main" tabIndex={-1} key={base}><Suspense fallback={<div className="skeleton" role="status" aria-label={t("Chargement")} />}><Routes>
        <Route path="/" element={<P.Home />} /><Route path="/dashboard" element={<P.Dashboard />} /><Route path="/store" element={<P.Catalogue />} /><Route path="/categories" element={<P.Categories />} /><Route path="/certified" element={<P.Certified />} /><Route path="/favorites" element={<P.Favorites />} /><Route path="/compare" element={<P.Compare />} />
        <Route path="/store/import" element={<P.Import />} /><Route path="/store/:id" element={<P.AppPage />} /><Route path="/store/:id/install/:tpl" element={<P.Install />} /><Route path="/ai" element={<P.AiApps />} />
        <Route path="/lab" element={<P.Lab />} /><Route path="/docker" element={<P.Centre />} /><Route path="/compatibility" element={<P.Compatibility />} /><Route path="/help" element={<P.Help />} /><Route path="/popular" element={<P.Popular />} /><Route path="/new" element={<P.Fresh />} /><Route path="/updated" element={<P.Updated />} /><Route path="/integrations" element={<P.Integrations />} /><Route path="/apps" element={<P.Installs />} /><Route path="/apps/:id" element={<P.InstallDetail />} /><Route path="/apps/:id/config" element={<P.Configure />} /><Route path="/containers/:id/config" element={<P.ConfigureExternal />} /><Route path="/containers" element={<P.Containers />} /><Route path="/networks" element={<P.Networks />} /><Route path="/volumes" element={<P.Volumes />} /><Route path="/images" element={<P.Images />} />
        <Route path="/tasks" element={<P.TasksPage />} /><Route path="/tasks/:id" element={<P.TaskPage />} /><Route path="/updates" element={<P.Updates />} /><Route path="/backups" element={<P.Backups />} /><Route path="/security" element={<P.Security />} /><Route path="/monitoring" element={<P.Monitoring />} />
        <Route path="/assistant" element={<P.Assistant />} /><Route path="/sources" element={<P.Sources />} /><Route path="/activity" element={<P.Activity />} /><Route path="/journal" element={<Navigate to="/activity" replace />} /><Route path="/settings" element={<P.Settings reload={reload} />} />
        <Route path="*" element={<Page title={t("Page introuvable")}><p>{t("Cette adresse n'existe pas.")}</p><p><Link to="/">{t("Revenir à l'accueil")}</Link></p></Page>} />
      </Routes></Suspense></main>
      {cmp.length > 0 && loc.pathname !== "/compare" && (loc.pathname.startsWith("/store") || ["/", "/favorites", "/certified", "/ai", "/popular", "/new", "/updated"].includes(loc.pathname)) && !loc.pathname.includes("/install/") && <div className="tray"><span>{t("{n} application(s) à comparer", { n: cmp.length })}</span><Link className="btn primary" to="/compare"><Scale size={16} />{t("Ouvrir le comparateur")}</Link><button className="link" onClick={() => setCompare([])}>{t("Vider")}</button></div>}
    </div>
  </div></Status.Provider>;
}

/** Recherche universelle : applications du catalogue pendant la frappe, Entrée pour la liste complète. */
export function Find({ keys, big }: { keys?: boolean; big?: boolean }) {
  const [q, setQ] = useState(""), [hits, set] = useState<Any>(null), nav = useNavigate(), box = useRef<HTMLFormElement>(null), inp = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (q.trim().length < 2) { set(null); return; }
    let live = true;
    const i = setTimeout(() => get(`/search?q=${encodeURIComponent(q)}`).then((d) => { if (live) set(d); }).catch(() => { if (live) set(null); }), 160);
    return () => { live = false; clearTimeout(i); };
  }, [q]);
  useEffect(() => {
    const out = (e: Event) => { if (!box.current?.contains(e.target as Node)) set(null); };
    const key = (e: KeyboardEvent) => { const el = e.target as HTMLElement; if (keys && ((e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(el.tagName)) || (e.key.toLowerCase() === "k" && (e.ctrlKey || e.metaKey))) && !document.querySelector("dialog[open]")) { e.preventDefault(); inp.current?.focus(); } if (e.key === "Escape") set(null); };
    addEventListener("pointerdown", out); addEventListener("keydown", key);
    return () => { removeEventListener("pointerdown", out); removeEventListener("keydown", key); };
  }, [keys]);
  const move = (e: { key: string; preventDefault: () => void }) => { const d = { ArrowDown: 1, ArrowUp: -1 }[e.key], l = [inp.current!, ...(box.current?.querySelectorAll<HTMLElement>(".hits a") ?? [])]; if (!d || l.length < 2) return; e.preventDefault(); l[(l.indexOf(document.activeElement as HTMLInputElement) + d + l.length) % l.length].focus(); };
  const label = big ? t("Trouver une application") : t("Rechercher partout"), close = () => { set(null); setQ(""); }, where: Record<string, string> = { container: `/containers?name=`, network: "/networks?name=", volume: "/volumes?name=" }, kinds: Record<string, string> = { container: t("Conteneur"), network: t("Réseau"), volume: t("Volume") };
  return <form className="find" role="search" aria-label={label} ref={box} onKeyDown={move} onSubmit={(e) => { e.preventDefault(); set(null); nav(`/store?q=${encodeURIComponent(q)}`); }}><Search size={big ? 20 : 17} aria-hidden /><input ref={inp} type="search" aria-label={label} placeholder={big ? t("Nom, usage ou besoin : photos, mots de passe, factures…") : label} value={q} onChange={(e) => setQ(e.target.value)} />{keys && !q && <kbd aria-hidden>/</kbd>}
    {hits && <div className="hits">{hits.apps?.map((a: Any) => <Link key={a.id} to={`/store/${a.id}`} onClick={close}><Logo id={a.id} name={a.name} has={!!a.has_logo} size={34} /><span><strong>{a.name}</strong><small>{a.summary}</small></span><Trust a={a} /></Link>)}
      {hits.installs?.length > 0 && <h3>{t("Applications installées")}</h3>}{hits.installs?.map((x: Any) => <Link key={x.id} to={`/apps/${x.id}`} onClick={close}><Boxes size={18} aria-hidden /><span><strong>{x.name}</strong><small>{x.id}</small></span></Link>)}
      {hits.docker?.length > 0 && <h3>{t("Sur ce serveur")}</h3>}{hits.docker?.map((x: Any) => <Link key={x.kind + x.id} to={where[x.kind] + encodeURIComponent(x.name)} onClick={close}><Container size={18} aria-hidden /><span><strong>{x.name}</strong><small>{kinds[x.kind]}{x.detail && ` · ${x.detail}`}</small></span></Link>)}
      {!hits.apps?.length && !hits.installs?.length && !hits.docker?.length && <p className="empty" style={{ padding: 10 }}>{t("Rien ne porte ce nom.")}</p>}</div>}</form>;
}

function Nas({ s, error }: { s: Any; error: string }) {
  const h = s?.host ?? {}, bad = !!error || s?.docker === false, warn = !bad && s && !s.guard?.active;
  return <Pop label={t("État du serveur")} className="nas" face={<><span className={`dot ${!s && !error ? "" : bad ? "error" : warn ? "warn" : "ok"}`} aria-hidden /><span>{!s && !error ? t("Lecture…") : bad ? t("Docker injoignable") : t("Serveur en ligne")}</span></>}>
    {bad && <Note kind="error">{error || s?.error}</Note>}
    {h.memory_total ? <><Meter label={t("Processeur")} value={h.cpu_percent} max={100} text={h.cpu_percent == null ? "–" : `${num(h.cpu_percent, 0)} %`} /><Meter label={t("Mémoire")} value={h.memory_used} max={h.memory_total} text={`${bytes(h.memory_used)} / ${bytes(h.memory_total)}`} /><Meter label={t("Disque des applications")} value={h.disk_total - h.disk_free} max={h.disk_total} text={t("{v} libres", { v: bytes(h.disk_free) })} /></> : !bad && <small>{t("Premier relevé en cours.")}</small>}
    {s && <div className="row"><span className={`dot ${s.guard?.active ? "ok" : "warn"}`} aria-hidden /><span>{s.guard?.active ? t("Gardien du pare-feu actif") : t("Gardien du pare-feu inactif")}</span></div>}
    <Link to="/dashboard">{t("Ouvrir le tableau de bord")}</Link></Pop>;
}

function Running({ s }: { s: Any }) {
  const l = s?.running ?? [];
  return <Pop label={t("Opérations en cours")} badge={l.length} face={l.length ? <Loader2 size={20} className="spin" /> : <Pulse size={20} />}><h2>{t("Opérations en cours")}</h2>
    {l.length ? <ul className="feed">{l.map((x: Any) => <li key={x.id}><Loader2 size={16} className="spin info" /><div><Link to={`/tasks/${x.id}`}>{x.title}</Link><small>{x.status === "queued" ? t("En attente") : x.steps ? `${t("Étape {a} sur {b}", { a: x.step, b: x.steps })} · ${x.message}` : x.message}</small></div></li>)}</ul> : <p className="empty">{t("Rien en cours. Le serveur est au repos.")}</p>}<Link to="/tasks">{t("Toutes les opérations")}</Link></Pop>;
}

function Bells({ s }: { s: Any }) {
  const seen = Number(pref("seen", "0")), recent = s?.recent ?? [];
  const fixed: [string, string, string][] = !s ? [] : [...s.broken.map((b: Any) => ["error", t("{n} : retour arrière échoué, sauvegarde intacte.", { n: b.id }), "/backups"]), ...(s.updates ? [["info", t("{n} mise(s) à jour disponible(s)", { n: s.updates }), "/updates"]] : []), ...(s.unread ? [["warn", t("{n} source(s) du catalogue jamais lue(s)", { n: s.unread }), "/sources"]] : []), ...(s.guard && !s.guard.active ? [["warn", t("Le gardien du pare-feu n'est pas actif."), "/networks"]] : [])] as [string, string, string][];
  const I = { error: CircleAlert, warn: TriangleAlert, info: BellRing, ok: CircleCheck } as Record<string, typeof Bell>;
  return <Pop wide label={t("Notifications")} badge={(s?.broken?.length ?? 0) + recent.filter((x: Any) => x.finished > seen).length} onOpen={() => setTimeout(() => setPref("seen", String(Date.now() / 1000)), 1500)} face={<Bell size={20} />}><h2>{t("Notifications")}</h2>
    {fixed.length + recent.length ? <ul className="feed">{fixed.map(([k, x, to]) => { const C = I[k]; return <li key={x}><C size={16} className={k} /><div><Link to={to}>{x}</Link></div></li>; })}{recent.map((x: Any) => { const k = x.status === "done" ? "ok" : "error", C = I[k]; return <li key={x.id}><C size={16} className={k} /><div><Link to={`/tasks/${x.id}`}>{x.title}</Link><small>{x.status === "done" ? t("Terminée") : x.error || t("Non aboutie")} · {ago(x.finished)}</small></div></li>; })}</ul> : <p className="empty">{t("Aucune notification.")}</p>}</Pop>;
}

const ACCENT: Record<Accent, string> = { petrole: "Pétrole", bleu: "Bleu", violet: "Violet", framboise: "Framboise", cuivre: "Cuivre", foret: "Forêt" };
/** Thème, couleur et densité, repris aussi dans les paramètres. */
export function LookForm() {
  return <><h3>{t("Thème")}</h3><Tabs label={t("Thème")} value={getTheme()} onChange={(v) => setTheme(v as Theme)} items={[{ id: "auto", label: t("Automatique") }, { id: "light", label: t("Clair") }, { id: "dark", label: t("Sombre") }]} />
    <h3>{t("Couleur d'accent")}</h3><div className="swatches" role="radiogroup" aria-label={t("Couleur d'accent")}>{ACCENTS.map((a) => <button key={a} type="button" role="radio" aria-checked={getAccent() === a} aria-label={t(ACCENT[a])} title={t(ACCENT[a])} data-accent={a} data-theme={document.documentElement.dataset.theme} onClick={() => setAccent(a)} />)}</div>
    <h3>{t("Densité")}</h3><Tabs label={t("Densité")} value={getDensity()} onChange={(v) => setDensity(v as Density)} items={[{ id: "comfortable", label: t("Confortable") }, { id: "compact", label: t("Compacte") }]} /></>;
}
const Look = () => <Pop label={t("Apparence")} face={<Palette size={20} />}><LookForm /></Pop>;
