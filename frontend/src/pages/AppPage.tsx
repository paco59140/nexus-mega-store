import { ArrowUpRight, BookOpen, FlaskConical, GitFork, Languages } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, useApi, type Any } from "../api";
import { bytes, date, getLang, num, t } from "../prefs";
import { Btn, Card, Cmp, Dialog, Ext, Fact, FactKey, Fav, Field, Level, Load, Logo, Note, Page, Panel, Risk, Run, safeUrl, Score, State, stateName, Tag, Trust, useCan } from "../ui";
import { catName, GPU, kindOf, MAINT, useBadges } from "./Store";

const INSTALLABLE = ["valid", "compatible", "tested", "verified"];
const GRANT: Record<string, string> = { host_network: "Réseau du serveur (Host)", devices: "Accès aux périphériques", capabilities: "Capacités Linux sensibles", docker_socket: "Socket Docker", privileged: "Mode privilégié", security_opt: "Protections modifiées", registry: "Registre d'images inhabituel" };

const ROWS: Record<string, string> = { sources: "Sources", maintenance: "Maintenance", risk: "Sécurité du modèle", model: "Qualité du modèle", license: "Licence", lab: "Essais réels", trace: "Traçabilité" };
export function AppPage() {
  const { id = "" } = useParams(), q = useApi(`/catalog/apps/${id}`), meta = useApi("/catalog/meta"), can = useCan(), label = useBadges(), [n, setN] = useState(0), [group, setGroup] = useState("");
  useEffect(() => { setN(0); setGroup(""); }, [id]);
  return <Load q={q}>{(a) => {
    const tp = a.templates[Math.min(n, a.templates.length - 1)], m = tp?.manifest, ok = tp && INSTALLABLE.includes(tp.state), cat = meta.data?.categories.find((c: Any) => c.id === a.category);
    const fr = getLang() === "fr" && a.description_fr, best = a.lab.reduce((x: number, r: Any) => (r.status === "réussi" ? Math.max(x, r.level) : x), 0), text = fr || a.description;
    const sv = m?.services ?? [], main = m?.web?.service, deps = sv.length > 1 ? sv.filter((s: Any, i: number) => (main ? s.name !== main : i > 0)) : [], grants = (tp?.risk.grants ?? []).filter((g: string) => GRANT[g]), never = tp?.risk.grants.includes("forbidden"), measured = a.templates.map((x: Any) => x.test?.memory).find((x: number) => x > 0);
    const ports = sv.flatMap((s: Any) => s.ports.map((x: Any) => `${s.name} · ${x.container}/${x.protocol}`)), dirs = sv.flatMap((s: Any) => s.mounts.filter((x: Any) => x.kind !== "tmpfs").map((x: Any) => `${s.name} · ${x.target}`)), arch = (m?.architectures.length ? m.architectures : a.architectures).join(", "), ugreen = a.badges.some((b: Any) => b.id === "ugreen-verified");
    return <Page title={a.name} intro={<>{cat && <Link to={`/store?category=${a.category}`}>{catName(cat)}</Link>}{a.publisher && ` · ${a.publisher}`}{a.version && ` · ${t("version")} ${a.version}`}</>} actions={<Trust a={a} />}>
      <Card><div className="hero"><Logo id={a.id} name={a.name} has={!!a.logo} size={104} /><div>
          <p style={{ whiteSpace: "pre-line", fontSize: "1.06em" }}>{text ? (text.length > 420 ? `${text.slice(0, 400).trimEnd()}…` : text) : t("Aucune description fournie par les sources.")}</p>
          <div className="actions">{can("operator") && tp && <Link className={`btn big ${ok ? "primary" : ""}`} to={`/store/${id}/install/${tp.id}`}>{ok ? t("Installer") : t("Voir ce qui bloque")}</Link>}
            {can("operator") && ok && <Link className="btn big" to={`/store/${id}/install/${tp.id}?mode=simulate`}><FlaskConical size={17} />{t("Simuler")}</Link>}<Fav big id={a.id} name={a.name} on={a.favorite} /><Cmp big id={a.id} name={a.name} />
            {safeUrl(a.documentation) && <a className="btn" href={a.documentation} target="_blank" rel="noreferrer noopener"><BookOpen size={16} />{t("Documentation")}</a>}{safeUrl(a.website) && <a className="btn" href={a.website} target="_blank" rel="noreferrer noopener"><ArrowUpRight size={16} />{t("Site officiel")}</a>}{safeUrl(a.repository) && <a className="btn" href={a.repository} target="_blank" rel="noreferrer noopener"><GitFork size={16} />{t("Dépôt")}</a>}</div>
          {a.installs.length > 0 && <div className="row">{t("Déjà installée :")} {a.installs.map((i: Any) => <span key={i.id} className="row"><Link to={`/apps/${i.id}`}>{i.name}</Link><Run s={i.status} /></span>)}</div>}</div></div></Card>
      <div className="fiche"><div className="stack">
        {text.length > 420 && <Panel title={t("Description complète")}><p style={{ whiteSpace: "pre-line" }}>{text}</p></Panel>}
        {fr && a.description_fr_by === "ia" && <small>{t("Traduction automatique par l'IA locale.")}</small>}
        {getLang() === "fr" && !a.description_fr && a.description && can("operator") && <div><Btn kind="small" icon={<Languages size={15} />} run={async () => { await api("POST", `/catalog/apps/${id}/translate`); q.reload(); }}>{t("Traduire avec l'IA locale")}</Btn></div>}
        <Card title={t("Configuration requise")}><dl>
          <dt>{t("Mémoire")}</dt><dd>{measured ? <Fact k="ok">{t("{v} mesurés au laboratoire, au repos", { v: bytes(measured) })}</Fact> : null}{measured && a.min_memory ? <br /> : null}{a.min_memory ? <Fact k="est">{t("{v} demandés par la source", { v: bytes(a.min_memory) })}</Fact> : !measured && <Fact k="none" />}</dd>
          <dt>GPU</dt><dd><Fact k={a.gpu === "none" ? "none" : "est"}>{t(GPU[a.gpu] ?? GPU.none)}</Fact></dd><dt>{t("Architectures")}</dt><dd>{arch ? <Fact k="est">{arch}</Fact> : <Fact k="none" />}</dd>
          <dt>{t("Ports internes")}</dt><dd>{ports.length ? ports.map((x: string) => <div key={x}>{x}</div>) : t("aucun")}</dd>
          <dt>{t("Dossiers persistants")}</dt><dd>{dirs.length ? dirs.map((x: string) => <div key={x}><code>{x}</code></div>) : t("aucune donnée persistante déclarée")}</dd>
          <dt>{t("Services joints")}</dt><dd>{deps.length ? deps.map((s: Any) => <div key={s.name}>{s.name} <code>{s.image}</code></div>) : t("aucun, l'application est autonome")}</dd></dl></Card>
        {tp && <Card title={t("Sécurité")} actions={<Risk level={tp.risk.level} />}>
          {never && <Note kind="error">{t("Cette application demande un accès que NEXUS n'accorde jamais. Elle ne peut pas être installée ici.")}</Note>}
          {tp.risk.findings.length ? <ul className="plain">{tp.risk.findings.map((f: Any, i: number) => <li key={i}><Risk level={f.level} /><span>{f.text} <small>{f.service}</small></span></li>)}</ul> : <p className="muted">{t("Aucun signal d'alerte dans ce modèle. Cela ne garantit pas l'absence de vulnérabilité.")}</p>}
          <dl><dt>{t("Autorisations sensibles")}</dt><dd>{grants.length ? <span className="row">{grants.map((g: string) => <Tag key={g} kind="warn">{t(GRANT[g])}</Tag>)}</span> : t("aucune")}</dd></dl></Card>}
        {tp && <Panel title={t("Modèle Docker")} hint={t("{n} modèle(s) disponible(s)", { n: a.templates.length })} open={m.missing.length > 0}>
          <div className="row">{a.templates.length > 1 && <select style={{ width: "auto", maxWidth: "100%" }} aria-label={t("Variante")} value={n} onChange={(e) => setN(Number(e.target.value))}>{a.templates.map((x: Any, i: number) => <option key={x.id} value={i}>{x.source_name} · {stateName(x.state)}{i === 0 ? ` (${t("recommandé")})` : ""}</option>)}</select>}<State s={tp.state} /></div>
          {m.missing.length > 0 && <Note kind="warn"><strong>{t("Il manque :")}</strong><ul>{m.missing.map((x: string) => <li key={x}>{x}</li>)}</ul></Note>}
          <dl><dt>{t("Services")}</dt><dd>{sv.map((s: Any) => <div key={s.name}><strong>{s.name}</strong> <code>{s.image}</code></div>)}</dd><dt>{t("Variables")}</dt><dd>{m.variables.length ? m.variables.map((v: Any) => <div key={v.name}><code>{v.name}</code>{v.label && v.label !== v.name && ` ${v.label}`}{v.required && ` · ${t("obligatoire")}`}</div>) : t("aucune")}</dd></dl></Panel>}
        <Panel title={t("Provenance")} hint={t("{n} source(s)", { n: a.templates.length })} open>
          <ul className="plain">{a.templates.map((x: Any) => <li key={x.id}><span><strong>{x.source_name}</strong> {x.manifest.template_url ? <Ext href={x.manifest.template_url}>{x.entry}</Ext> : <code>{x.entry}</code>}<br /><small>{t("Vérifiée le {d}", { d: date(x.last_sync) })}{x.evidence && ` · ${t("regroupée car :")} ${x.evidence}`}</small></span></li>)}</ul>
          {a.homonyms?.length > 0 && <Note>{t("D'autres logiciels portent le même nom :")} {a.homonyms.map((x: Any) => <span key={x.id}><Link to={`/store/${x.id}`}>{x.publisher || x.id}</Link> </span>)}</Note>}
          {can("operator") && <div className="row"><button className="btn small" onClick={() => setGroup("merge")}>{t("Fusionner avec une autre fiche…")}</button>{a.templates.length > 1 && <button className="btn small" onClick={() => setGroup("split")}>{t("Séparer des modèles…")}</button>}</div>}
          {can("operator") && meta.data && <label className="field"><span>{t("Catégorie")}</span><select value={a.category} onChange={(e) => void api("PATCH", `/catalog/apps/${id}`, { category: e.target.value }).then(q.reload)}>{meta.data.categories.map((c: Any) => <option key={c.id} value={c.id}>{catName(c)}</option>)}</select></label>}</Panel>
        <Panel title={t("Historique des tests")} hint={a.lab.length ? t("{n} essai(s)", { n: a.lab.length }) : t("aucun essai")}>{a.lab.length ? <ul className="plain">{a.lab.map((r: Any, i: number) => { const d = typeof r.detail === "string" ? JSON.parse(r.detail) : r.detail; return <li key={i}><Tag kind={r.status === "réussi" ? "ok" : "warn"}>{r.status}</Tag><span><Level n={r.level} /> {date(r.at)} · {r.host}{d.source && ` · ${d.source}`}{d.error && <><br /><small>{d.error}</small></>}</span></li>; })}</ul> : <p className="empty">{t("Pas encore essayée au laboratoire. Son état vient de l'analyse du modèle, pas d'une installation réelle.")}</p>}</Panel>
        <Panel title={t("Versions du modèle")} hint={t("{n} changement(s)", { n: a.history.length })}>{a.history.length ? <ul className="plain">{a.history.map((h: Any, i: number) => <li key={i}><span>{date(h.at)} · {h.source} · {h.change} <small>{h.detail}</small></span></li>)}</ul> : <p className="empty">{t("Aucun changement depuis le premier import.")}</p>}</Panel>
      </div><div className="stack">
        {a.trust && <Card title={t("Indice de confiance")} actions={<Score a={a} />}>
          <ul className="crit">{a.trust.details.map((d: Any) => <li key={d.id}><div className="between"><span>{t(ROWS[d.id] ?? d.label)}</span><strong>{d.points}/{d.max}</strong></div><span className="bar" aria-hidden><i style={{ width: `${(d.points / d.max) * 100}%` }} /></span><small>{d.why}</small></li>)}</ul>
          {a.trust.cap && <Note kind="warn">{t("Indice plafonné à cause de l'état ou du risque de cette application.")}</Note>}
          <small>{t("Données connues : {c} %. Calculé par NEXUS à partir de faits, pas d'avis d'utilisateurs.", { c: a.trust.coverage })}</small></Card>}
        <Card title={t("Niveau de confiance")}><Trust a={a} big />{best > 5 && <Level n={best} />}</Card>
        <Card title={t("En bref")}><dl>
          <dt>{t("Licence")}</dt><dd>{a.license ? <Fact k="est">{a.license}</Fact> : <Fact k="none" />}</dd><dt>{t("Version")}</dt><dd>{a.version ? <Fact k="est">{a.version}</Fact> : <Fact k="none" />}</dd><dt>{t("Publiée le")}</dt><dd>{a.released ? <Fact k="est">{a.released.slice(0, 10)}</Fact> : <Fact k="none" />}</dd>
          <dt>{t("Maintenance")}</dt><dd><Fact k={a.maintenance === "unknown" ? "none" : "est"}>{t(MAINT[a.maintenance] ?? MAINT.unknown)}</Fact></dd><dt>UGOS</dt><dd><Fact k={ugreen ? "ok" : "none"}>{ugreen ? t("vérifiée sur un vrai NAS") : t("non vérifiée")}</Fact></dd>
          {a.stars > 0 && <><dt>{t("Étoiles GitHub")}</dt><dd><Fact k="est">{num(a.stars)}</Fact></dd></>}<dt>{t("Captures d'écran")}</dt><dd><Fact k="none">{t("aucune publiée par les sources")}</Fact></dd></dl><FactKey />
          {a.badges.length > 0 && <><div className="row">{a.badges.map((b: Any) => <Tag key={b.id} kind={kindOf(b.id)}>{label(b.id)}</Tag>)}</div><details><summary>{t("Pourquoi ces badges ?")}</summary><ul>{a.badges.map((b: Any) => <li key={b.id}><strong>{label(b.id)}</strong> : {b.why}</li>)}</ul></details></>}</Card>
        <Card title={t("Alternatives")}>{a.alternatives.length ? <ul className="plain">{a.alternatives.map((x: Any) => <li key={x.id} className="between"><span className="row"><Logo id={x.id} name={x.name} has={!!x.has_logo} size={28} /><Link to={`/store/${x.id}`}>{x.name}</Link></span></li>)}</ul> : <p className="empty">{t("Aucune application proche trouvée d'après les étiquettes des sources.")}</p>}</Card>
      </div></div>
      {group === "merge" && <Merge a={a} close={() => setGroup("")} />}{group === "split" && <Split a={a} close={() => setGroup("")} />}</Page>;
  }}</Load>;
}

function Merge({ a, close }: { a: Any; close: () => void }) {
  const [text, setText] = useState(a.name), [other, setOther] = useState(""), q = useApi(`/catalog/apps?size=12&q=${encodeURIComponent(text)}`), nav = useNavigate();
  return <Dialog title={t("Fusionner avec une autre fiche")} onClose={close}><div className="stack"><p>{t("À utiliser quand deux fiches décrivent le même logiciel. La décision est gardée aux prochaines synchronisations et peut être annulée dans Sources du catalogue.")}</p>
    <Field label={t("Rechercher la fiche en double")}><input autoFocus value={text} onChange={(e) => setText(e.target.value)} /></Field>
    <Load q={q}>{(d) => { const l = d.items.filter((x: Any) => x.id !== a.id); return l.length ? <fieldset><legend>{t("Fiche à réunir avec {n}", { n: a.name })}</legend>{l.map((x: Any) => <label key={x.id} className="check"><input type="radio" name="other" checked={other === x.id} onChange={() => setOther(x.id)} /><span>{x.name} <small>{x.publisher || x.id} · {t("{n} source(s)", { n: x.sources })}</small></span></label>)}</fieldset> : <p className="empty">{t("Aucune autre fiche ne correspond.")}</p>; }}</Load></div>
    <footer><button className="btn" onClick={close}>{t("Annuler")}</button><Btn kind="primary" disabled={!other} run={async () => { const r = await api("POST", "/catalog/merge", { app: a.id, other }); close(); nav(`/store/${r.app}`); }}>{t("Fusionner")}</Btn></footer></Dialog>;
}

function Split({ a, close }: { a: Any; close: () => void }) {
  const [sel, setSel] = useState<number[]>([]), [name, setName] = useState(""), nav = useNavigate();
  return <Dialog title={t("Séparer des modèles")} onClose={close}><div className="stack"><p>{t("Choisissez les modèles qui décrivent un autre logiciel. Ils formeront une nouvelle fiche.")}</p>
    <fieldset><legend>{t("Modèles à séparer")}</legend>{a.templates.map((x: Any) => <label key={x.id} className="check"><input type="checkbox" checked={sel.includes(x.id)} onChange={(e) => setSel(e.target.checked ? [...sel, x.id] : sel.filter((i) => i !== x.id))} /><span>{x.source_name} <code>{x.entry}</code></span></label>)}</fieldset>
    <Field label={t("Nom de la nouvelle fiche")}><input value={name} maxLength={80} onChange={(e) => setName(e.target.value)} /></Field></div>
    <footer><button className="btn" onClick={close}>{t("Annuler")}</button><Btn kind="primary" disabled={!sel.length || sel.length === a.templates.length || !name.trim()} run={async () => { const r = await api("POST", "/catalog/split", { templates: sel, name: name.trim() }); close(); nav(`/store/${r.app}`); }}>{t("Séparer")}</Btn></footer></Dialog>;
}
