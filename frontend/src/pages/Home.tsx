import { ChevronRight, Plus } from "lucide-react";
import { Link } from "react-router-dom";
import { useApi, type Any } from "../api";
import { Find } from "../App";
import { bytes, num, t } from "../prefs";
import { Card, Load, Logo, Meter, Note, Page, runName, useStatus } from "../ui";
import { AppCard, catName } from "./Store";

/** Titre, critère affiché, puis lien vers la liste complète avec les mêmes filtres. */
const SHELF: Record<string, [string, string, string]> = {
  recommended: ["Recommandées", "Installables, avec un indice de confiance d'au moins 70 sur 100.", "state=installable&trust_min=70&sort=trust"],
  certified: ["Certifiées par le laboratoire", "Installées pour de vrai, avec un service qui a répondu.", "lab_min=5&sort=popular"],
  favorites: ["Vos favoris", "Propres à votre compte.", "favorite=true"],
  popular: ["Applications populaires", "Classées par étoiles GitHub, quand les sources les publient.", "state=installable&sort=stars"],
  light: ["Légères pour votre serveur", "Mémoire annoncée ou mesurée faible.", "badge=light&state=installable"],
  added: ["Ajoutées récemment", "Arrivées dans le catalogue depuis la première synchronisation.", "sort=added"],
  updated: ["Mises à jour récemment", "D'après la date de version publiée par les sources.", "state=installable&sort=released"],
  ugreen: ["Compatibles avec un NAS UGREEN", "Critères techniques réunis ; seul le badge « vérifiée sur UGREEN » atteste un essai réel.", "badge=ugreen&state=installable&sort=popular"],
  ai: ["Intelligence artificielle", "Présentes dans le plus de sources.", "category=ai&state=installable&sort=popular"],
  media: ["Multimédia", "Présentes dans le plus de sources.", "category=multimedia&state=installable&sort=popular"],
  productivity: ["Productivité", "Présentes dans le plus de sources.", "category=productivity&state=installable&sort=popular"],
  security: ["Cybersécurité", "Présentes dans le plus de sources.", "category=security&state=installable&sort=popular"],
  smarthome: ["Domotique", "Présentes dans le plus de sources.", "category=smarthome&state=installable&sort=popular"],
  cloud: ["Cloud personnel", "Présentes dans le plus de sources.", "category=cloud&state=installable&sort=popular"],
  backup: ["Stockage et sauvegarde", "Présentes dans le plus de sources.", "category=backup&state=installable&sort=popular"],
  network: ["Réseau", "Présentes dans le plus de sources.", "category=network&state=installable&sort=popular"],
  communication: ["Communication", "Présentes dans le plus de sources.", "category=communication&state=installable&sort=popular"],
  documents: ["Gestion documentaire", "Applications de productivité qui parlent de documents.", "q=document&category=productivity&state=installable&sort=popular"],
  automation: ["Automatisation", "Présentes dans le plus de sources.", "category=automation&state=installable&sort=popular"],
  development: ["Développement", "Présentes dans le plus de sources.", "category=development&state=installable&sort=popular"],
  sysadmin: ["Administration système", "Présentes dans le plus de sources.", "category=sysadmin&state=installable&sort=popular"],
  monitoring: ["Supervision", "Présentes dans le plus de sources.", "category=monitoring&state=installable&sort=popular"],
  database: ["Bases de données", "Présentes dans le plus de sources.", "category=database&state=installable&sort=popular"],
};
const HIDE_EMPTY = ["added", "favorites", "light"];

function Shelf({ s }: { s: Any }) {
  const [title, why, link] = SHELF[s.id];
  return <section className="shelf" aria-label={t(title)}><header><div><h2>{t(title)}</h2><small>{t(why)}</small></div>{s.total > s.items.length && <Link to={`/store?${link}`}>{t("Tout voir")} ({num(s.total)})<ChevronRight size={16} aria-hidden /></Link>}</header>
    {s.items.length ? <div className="rail" tabIndex={0} role="group" aria-label={t(title)}>{s.items.map((a: Any) => <AppCard key={a.id} a={a} />)}</div> : <p className="empty">{s.id === "certified" ? t("Aucun essai réel n'est encore enregistré.") : t("Rien à afficher pour l'instant.")}</p>}</section>;
}

export function Home() {
  const st = useStatus(), h = st?.host ?? {}, inst = useApi("/installs", 20000), sh = useApi("/catalog/shelves"), meta = useApi("/catalog/meta"), c = meta.data?.counts;
  const top = [...(meta.data?.categories ?? [])].filter((x: Any) => x.count && x.id !== "other").sort((a: Any, b: Any) => b.count - a.count).slice(0, 7), l = (inst.data ?? []).filter((i: Any) => i.status !== "removed");
  return <Page bare title={t("Accueil")}>
    <section className="welcome"><div><h2>{t("Quelle application voulez-vous installer ?")}</h2><p>{c?.unique ? t("{a} applications réunies depuis {s} sources. {b} sont installables selon l'analyse, {n} ont été réellement testées.", { a: num(c.unique), s: meta.data.read, b: num(c.installable), n: num(c.tested) }) : t("Votre magasin d'applications et l'état réel de ce serveur.")}</p><Find big />
        <div className="chips">{top.map((x: Any) => <Link key={x.id} className="chip" to={`/store?category=${x.id}`}>{catName(x)}</Link>)}</div></div>
      <div className="state"><div className="row between"><h2>{t("Votre serveur")}</h2><Link to="/dashboard">{t("Tableau de bord")}</Link></div>
        {h.memory_total ? <><Meter label={t("Processeur")} value={h.cpu_percent} max={100} text={h.cpu_percent == null ? "–" : `${num(h.cpu_percent, 0)} %`} /><Meter label={t("Mémoire")} value={h.memory_used} max={h.memory_total} text={`${bytes(h.memory_used)} / ${bytes(h.memory_total)}`} /><Meter label={t("Disque des applications")} value={h.disk_total - h.disk_free} max={h.disk_total} text={t("{v} libres", { v: bytes(h.disk_free) })} /></> : <small>{st?.docker === false ? t("Docker injoignable") : t("Premier relevé en cours.")}</small>}</div></section>
    {st?.docker === false && <Note kind="error">{t("Docker n'est pas joignable :")} {st.error}</Note>}
    {c && c.unique === 0 && <Note kind="warn">{t("Le catalogue est vide.")} <Link to="/sources">{t("Synchroniser les sources")}</Link></Note>}
    {l.length > 0 && <Card title={t("Vos applications")} actions={<Link to="/apps">{t("Gérer")}</Link>}><div className="launch">{l.slice(0, 14).map((i: Any) => { const face = <><Logo id={i.app_id} name={i.name} has={i.has_logo} size={52} /><span className={`dot ${i.status === "running" ? "ok" : i.status === "stopped" ? "" : "error"}`} title={runName(i.status)} /><span>{i.name}<span className="sr"> ({runName(i.status)})</span></span></>; return i.url && i.status === "running" ? <a key={i.id} href={i.url} target="_blank" rel="noreferrer noopener">{face}</a> : <Link key={i.id} to={`/apps/${i.id}`}>{face}</Link>; })}<Link to="/store"><span className="logo" style={{ width: 52, height: 52 }}><Plus size={22} aria-hidden /></span><span>{t("Ajouter")}</span></Link></div></Card>}
    <Load q={sh}>{(r) => r.some((s: Any) => s.total) ? Object.keys(SHELF).map((id) => r.find((s: Any) => s.id === id)).filter((s: Any) => s && (s.items.length || !HIDE_EMPTY.includes(s.id))).filter((s: Any) => s.items.length || s.id === "certified").map((s: Any) => <Shelf key={s.id} s={s} />) : null}</Load></Page>;
}
