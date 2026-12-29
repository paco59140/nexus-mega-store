import { Bot, Scale, X } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { get, useApi, type Any } from "../api";
import { bytes, getCompare, setCompare, t } from "../prefs";
import { Empty, Ext, Fact, FactKey, Field, levelName, Load, Logo, Note, Page, Risk, Trust, useStatus } from "../ui";
import { catName, GPU, MAINT } from "./Store";

const est = (v: ReactNode) => (v == null || v === "" ? <Fact k="none" /> : <Fact k="est">{v}</Fact>);
const list = (l: string[] | null, none: string) => (l == null ? <Fact k="none" /> : l.length ? <ul>{l.map((x) => <li key={x}>{x}</li>)}</ul> : none);

/** Une ligne : libellé, valeur affichée, et valeur brute qui sert à repérer les différences. */
function rows(cats: Any[]): [string, (a: Any) => ReactNode, (a: Any) => unknown][] {
  const cat = (a: Any) => { const c = cats.find((x) => x.id === a.category); return c ? catName(c) : a.category; };
  const hard = (a: Any) => (a.settings == null ? null : (a.containers ?? 1) + a.settings >= 6 ? t("élevée") : (a.containers ?? 1) + a.settings >= 3 ? t("moyenne") : t("simple"));
  return [
    [t("Fonction"), (a) => est(a.summary), (a) => a.id], [t("Catégorie"), cat, (a) => a.category], [t("Niveau de confiance"), (a) => <Trust a={{ ...a, badges: a.ugreen ? ["ugreen-verified"] : [] }} />, (a) => [a.state, a.lab]],
    [t("Licence"), (a) => est(a.license), (a) => a.license], [t("Architectures"), (a) => est(a.architectures?.join(", ")), (a) => a.architectures],
    [t("Mémoire mesurée"), (a) => (a.memory_measured ? <Fact k="ok">{bytes(a.memory_measured)}</Fact> : <Fact k="none">{t("jamais mesurée")}</Fact>), (a) => a.memory_measured], [t("Mémoire demandée"), (a) => est(a.memory_asked && bytes(a.memory_asked)), (a) => a.memory_asked], ["GPU", (a) => est(a.gpu && t(GPU[a.gpu])), (a) => a.gpu],
    [t("Compatibilité avec votre NAS"), (a) => (a.ugreen ? <Fact k="ok">{t("vérifiée sur un vrai NAS")}</Fact> : <Fact k="none">{t("jamais vérifiée sur un NAS UGREEN")}</Fact>), (a) => a.ugreen], [t("Conteneurs"), (a) => est(a.containers), (a) => a.containers], [t("Dépendances"), (a) => list(a.dependencies, t("aucune")), (a) => a.dependencies],
    [t("Complexité"), (a) => { const h = hard(a); return h ? <>{h}<br /><small>{t("{a} conteneur(s), {b} réglage(s) à fournir", { a: a.containers ?? 1, b: a.settings })}</small></> : <Fact k="none" />; }, hard],
    [t("Sécurité"), (a) => (a.risk ? <><Risk level={a.risk} />{a.findings.length > 0 && <ul>{a.findings.slice(0, 4).map((x: string) => <li key={x}>{x}</li>)}</ul>}</> : <Fact k="none" />), (a) => [a.risk, a.findings]],
    [t("Certification du laboratoire"), (a) => (a.lab ? <Fact k="ok">{levelName(a.lab)}</Fact> : <Fact k="none">{t("jamais essayée")}</Fact>), (a) => a.lab], [t("Maintenance"), (a) => (a.maintenance ? est(t(MAINT[a.maintenance])) : <Fact k="none" />), (a) => a.maintenance], [t("Dernière version"), (a) => est([a.version, a.released?.slice(0, 10)].filter(Boolean).join(" · ")), (a) => [a.version, a.released]],
    [t("Stockage"), (a) => (a.storage == null ? <Fact k="none" /> : a.storage ? t("{n} emplacement(s) persistant(s)", { n: a.storage }) : t("aucune donnée persistante déclarée")), (a) => a.storage], [t("Ports internes"), (a) => list(a.ports, t("aucun")), (a) => a.ports],
    [t("Sauvegarde par NEXUS"), (a) => (a.storage == null ? <Fact k="none" /> : a.storage ? t("données et réglages") : t("réglages seulement")), (a) => a.storage == null ? null : !!a.storage], [t("Mise à jour"), (a) => (a.pinned == null ? <Fact k="none" /> : a.pinned ? t("versions fixées, changement visible avant mise à jour") : t("image suivie sans numéro de version")), (a) => a.pinned],
    [t("Sources"), (a) => list(a.sources, "–"), (a) => a.sources], [t("Liens"), (a) => <>{([[t("Site officiel"), a.website], [t("Documentation"), a.documentation], [t("Dépôt"), a.repository]] as const).filter(([, u]) => u).map(([l, u]) => <div key={l}><Ext href={u}>{l}</Ext></div>)}{!a.website && !a.documentation && !a.repository && <Fact k="none" />}</>, () => 0],
  ];
}

export function Compare() {
  const [p, setP] = useSearchParams(), ids = getCompare(), asked = p.get("ids"), meta = useApi("/catalog/meta"), q = useApi(ids.length ? `/catalog/compare?ids=${ids.join(",")}` : null), [only, setOnly] = useState(false);
  useEffect(() => { if (asked) { setCompare(asked.split(",")); setP({}, { replace: true }); } }, [asked, setP]);
  const h = useStatus()?.host;
  return <Page title={t("Comparateur")} intro={t("Jusqu'à quatre applications côte à côte. Une information absente des sources est signalée, jamais devinée.")} actions={ids.length > 0 && <button className="btn" onClick={() => setCompare([])}>{t("Vider")}</button>}>
    {ids.length < 4 && <Add ids={ids} />}
    {!ids.length ? <Empty icon={<Scale size={26} />} title={t("Aucune application à comparer")} action={<Link className="btn primary" to="/store">{t("Parcourir le catalogue")}</Link>}>{t("Cherchez une application ci-dessus, ou touchez la balance sur une carte du catalogue.")}</Empty>
      : <Load q={q}>{(l) => { const same = (f: (a: Any) => unknown) => new Set(l.map((a: Any) => JSON.stringify(f(a) ?? null))).size <= 1; return <><div className="row between"><label className="check"><input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} disabled={l.length < 2} /><span>{t("Afficher seulement les différences")}</span></label>
        {l.length > 1 && <Link className="btn" to="/assistant" state={{ ask: t("Compare {l} : laquelle convient le mieux à mon serveur, et pourquoi ?", { l: l.map((a: Any) => a.name).join(", ") }) }}><Bot size={16} />{t("Demander l'avis de l'assistant")}</Link>}</div>
        {h?.memory_total && <Note>{t("Votre serveur a {a} de mémoire, dont {b} libres en ce moment.", { a: bytes(h.memory_total), b: bytes(h.memory_total - h.memory_used) })}</Note>}
        <div className="card"><div className="scroll" tabIndex={0} role="region" aria-label={t("Comparaison")}><table className="cmpt"><caption className="sr">{t("Comparaison")}</caption><thead><tr><th scope="col"><span className="sr">{t("Critère")}</span></th>{l.map((a: Any) => <th key={a.id} scope="col"><div className="stack" style={{ gap: 8 }}><div className="row between"><Logo id={a.id} name={a.name} has={a.has_logo} size={46} /><button className="icon" aria-label={t("Retirer {n} du comparateur", { n: a.name })} onClick={() => setCompare(ids.filter((x) => x !== a.id))}><X size={16} /></button></div><Link to={`/store/${a.id}`}>{a.name}</Link></div></th>)}</tr></thead>
          <tbody>{rows(meta.data?.categories ?? []).map(([n, show, raw], i) => { const eq = same(raw), diff = l.length > 1 && !eq && i > 0; return only && l.length > 1 && !diff ? null : <tr key={n} className={diff ? "diff" : ""}><th scope="row">{n}{diff && <span className="sr"> ({t("différent")})</span>}</th>{l.map((a: Any) => <td key={a.id}>{show(a)}</td>)}</tr>; })}</tbody></table></div><FactKey /></div></>; }}</Load>}</Page>;
}

function Add({ ids }: { ids: string[] }) {
  const [text, setText] = useState(""), [hits, set] = useState<Any[]>([]);
  useEffect(() => { if (text.trim().length < 2) { set([]); return; } let live = true; const i = setTimeout(() => void get(`/catalog/apps?size=6&q=${encodeURIComponent(text)}`).then((d) => { if (live) set(d.items); }).catch(() => {}), 180); return () => { live = false; clearTimeout(i); }; }, [text]);
  return <div className="stack"><div style={{ maxWidth: 460 }}><Field label={t("Ajouter une application au comparateur")}><input type="search" value={text} onChange={(e) => setText(e.target.value)} /></Field></div>
    {hits.length > 0 && <div className="chips">{hits.filter((a) => !ids.includes(a.id)).map((a) => <button key={a.id} className="chip" onClick={() => { setCompare([...ids, a.id]); setText(""); }}><Logo id={a.id} name={a.name} has={!!a.has_logo} size={20} />{a.name}</button>)}</div>}</div>;
}
