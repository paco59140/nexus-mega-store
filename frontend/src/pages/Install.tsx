import { Check, ChevronLeft, ChevronRight, CircleAlert, ExternalLink, KeyRound, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import { api, get, useApi, type Any } from "../api";
import { bytes, date, t } from "../prefs";
import { Btn, Card, Field, Load, Logo, Meter, Note, Page, Risk, Tabs, TaskView, Tag, Trust, useCan, useStatus } from "../ui";

const GRANT: Record<string, string> = { host_network: "Autoriser le réseau du serveur (Host)", devices: "Autoriser l'accès aux périphériques", capabilities: "Autoriser les capacités Linux sensibles", docker_socket: "Autoriser l'accès au socket Docker", privileged: "Autoriser le mode privilégié", security_opt: "Autoriser la modification des protections", registry: "Autoriser un registre d'images inhabituel" };
const INTERNET: Record<string, string> = { none: "Aucun accès", https: "HTTPS seulement (443)", web: "HTTP et HTTPS (80 et 443)" };
const STEPS: string[] = ["Présentation", "Compatibilité", "Ressources", "Conflits", "Ports et accès", "Stockage", "Réglages", "Risques", "Récapitulatif", "Confirmation", "Installation", "Vérification", "Accès"];
const RECAP = 8, CONFIRM = 9, RUN_ = 10, CHECK = 11, ACCESS = 12;
/** Étape où se corrige chaque contrôle du serveur. */
const WHERE: Record<string, number> = { incomplete: 1, arch: 1, gpu: 1, firewall: 1, memory: 2, disk: 2, name: 3, network: 3, ports: 4, data: 5, path: 5, variable: 6, risk: 7, grant: 7 };
const ORDER = ["ok", "info", "warn", "error"];

function Checks({ l }: { l: Any[] }) {
  return l.length ? <ul className="plain">{l.map((c, i) => <li key={i}><Tag kind={c.level}>{{ ok: t("Vérifié"), info: t("Info"), warn: t("Attention"), error: t("Bloquant") }[c.level as string]}</Tag><span>{c.text}</span></li>)}</ul> : <p className="muted">{t("Aucun point à signaler.")}</p>;
}

export function Install() {
  const { id = "", tpl = "" } = useParams(), app = useApi(`/catalog/apps/${id}`), can = useCan(), [sp] = useSearchParams(), preset = useLocation().state?.preset, h = useStatus()?.host ?? {}, sim = sp.get("mode") === "simulate";
  const [mode, setMode] = useState(preset ? "expert" : "simple"), [step, go] = useState(sim ? RECAP : 0), [o, set] = useState<Any>({ values: preset?.values ?? {}, ports: {}, paths: {}, memory: {}, grants: [], reuse_data: false, instance: "", name: "", internet: "https", internet_ports: preset?.internet_ports ?? [] });
  const [plan, setPlan] = useState<Any>(null), [error, setError] = useState(""), [busy, setBusy] = useState(true), [agree, setAgree] = useState(false), [task, setTask] = useState(""), [end, setEnd] = useState<Any>(null), [inst, setInst] = useState<Any>(null);
  const seq = useRef(0), body = useMemo(() => ({ ...o, template_id: Number(tpl), instance: o.instance || null, name: o.name || null }), [o, tpl]), title = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (task) return;
    const n = ++seq.current; setBusy(true); setAgree(false);
    const i = setTimeout(() => api("POST", "/installs/plan", body).then((p) => { if (n === seq.current) { setPlan(p); setError(""); } }).catch((e) => { if (n === seq.current) { setError(e.message); setPlan(null); } }).finally(() => { if (n === seq.current) setBusy(false); }), plan ? 450 : 0);
    return () => clearTimeout(i);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [body, task]);
  const move = (n: number) => { go(n); scrollTo(0, 0); setTimeout(() => title.current?.focus(), 0); };
  const put = (k: string, key: string, v: Any) => set((x: Any) => ({ ...x, [k]: { ...x[k], [key]: v } }));
  async function finished(x: Any) {
    setEnd(x);
    if (x.status !== "done") return;
    try { setInst(await get(`/installs/${plan.instance}`)); } catch { setInst(null); }
    move(CHECK);
  }
  return <Load q={app}>{(a) => {
    const tp = a.templates.find((x: Any) => x.id === Number(tpl)), m = tp?.manifest;
    if (!m) return <Page title={a.name}><Note kind="error">{t("Ce modèle n'existe plus.")}</Note></Page>;
    const expert = mode === "expert", checks: Any[] = plan?.checks ?? [], at = (n: number) => checks.filter((c) => (WHERE[c.code] ?? 1) === n), grants = (plan?.risk.grants ?? []).filter((g: string) => GRANT[g]);
    const must = m.variables.filter((v: Any) => v.required && v.type !== "secret" && !v.default), vars = expert ? m.variables : must;
    const level = (n: number): string => { if (n >= RUN_) return !task ? "" : n === RUN_ ? (end ? (end.status === "done" ? "ok" : "error") : "") : n === CHECK ? (inst ? (inst.verified ? "ok" : "warn") : "") : inst ? "ok" : ""; if (!plan) return ""; if (n === RECAP) return plan.ok ? "ok" : "error"; if (n === CONFIRM) return task ? "ok" : ""; return at(n).reduce((w, c) => (ORDER.indexOf(c.level) > ORDER.indexOf(w) ? c.level : w), "ok"); };
    // En mode simple, seules les étapes qui demandent une décision sont présentées ; les autres sont contrôlées et restent consultables.
    const asks = (n: number) => expert || n === 0 || n >= RECAP || ["warn", "error"].includes(level(n)) || (n === 6 && must.length > 0) || (n === 7 && grants.length > 0);
    const next = () => { let n = step + 1; while (n < RECAP && !asks(n)) n++; return n; }, prev = () => { let n = step - 1; while (n > 0 && !asks(n)) n--; return Math.max(0, n); };
    const bad = checks.filter((c) => c.level === "error"), open = (n: number) => (task ? n === step || (n === RUN_) || (!!inst && n > RUN_) : n < CONFIRM || (n === CONFIRM && !sim && plan?.ok && !busy));
    const panes: Record<number, () => Any> = {
      0: () => <><div className="hero"><Logo id={a.id} name={a.name} has={!!a.logo} size={76} /><div><p>{((d: string) => (d.length > 340 ? `${d.slice(0, 320).trimEnd()}…` : d))(a.description_fr || a.description || t("Aucune description fournie par les sources."))}</p><Trust a={a} /></div></div>
        <Tabs label={t("Mode d'installation")} value={mode} onChange={setMode} items={[{ id: "simple", label: t("Simple") }, { id: "expert", label: t("Expert") }]} /><p className="muted">{expert ? t("Toutes les étapes sont présentées, avec les ports, les dossiers, le réseau et les limites.") : t("NEXUS choisit et contrôle tout ce qui peut l'être. Vous ne voyez que ce qui demande une décision.")}</p>
        {expert && <div className="form"><Field label={t("Nom affiché")}><input value={o.name} placeholder={m.name} maxLength={120} onChange={(e) => set({ ...o, name: e.target.value })} /></Field><Field label={t("Nom technique")} help={t("Minuscules, chiffres et tirets. Sert aux conteneurs et aux dossiers.")}><input value={o.instance} placeholder={plan?.instance} maxLength={40} spellCheck={false} onChange={(e) => set({ ...o, instance: e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-") })} /></Field></div>}</>,
      1: () => <Checks l={at(1)} />,
      2: () => <>{h.memory_total && plan && <Meter label={t("Mémoire après installation, estimation")} value={h.memory_used + plan.estimate_memory} max={h.memory_total} text={t("{a} utilisés et {b} estimés, sur {c}", { a: bytes(h.memory_used), b: bytes(plan.estimate_memory), c: bytes(h.memory_total) })} />}<Checks l={at(2)} />{expert && plan && <><h3>{t("Limites de mémoire")}</h3><div className="form">{plan.services.map((s: Any) => <Field key={s.service} label={`${s.service} (Mio)`} help={t("Vide : pas de limite supplémentaire.")}><input type="number" min={0} step={64} value={o.memory[s.service] ?? ""} onChange={(e) => put("memory", s.service, Number(e.target.value))} /></Field>)}</div></>}</>,
      3: () => <Checks l={at(3)} />,
      4: () => <><Checks l={at(4)} />{plan && (plan.ports.length ? <div className="form">{plan.ports.map((p: Any) => <Field key={p.key} label={`${p.service} · ${p.container}/${p.protocol}`} help={p.note || t("Vide : port choisi automatiquement. 0 : non publié.")}><input type="number" min={0} max={65535} value={o.ports[p.key] ?? ""} placeholder={String(p.host ?? 0)} onChange={(e) => put("ports", p.key, e.target.value === "" ? "auto" : Number(e.target.value))} /></Field>)}</div> : <p className="empty">{t("Cette application ne publie aucun port.")}</p>)}
        {plan?.network.name && <><h3>{t("Accès à Internet")}</h3><div className="form"><Field label={t("Sorties autorisées")} help={t("Les bases de données et les caches ne sortent jamais. Appliqué par le gardien du pare-feu, s'il est actif.")}><select value={o.internet} onChange={(e) => set({ ...o, internet: e.target.value })}>{Object.entries(INTERNET).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}</select></Field>
          <Field label={t("Autres ports nécessaires")} help={t("Séparés par des virgules. Exemple : 11434 pour Ollama sur votre réseau.")}><input disabled={o.internet === "none"} defaultValue={o.internet_ports.join(", ")} inputMode="numeric" onBlur={(e) => set({ ...o, internet_ports: e.target.value.split(/[ ,;]+/).map(Number).filter((x) => x > 0 && x < 65536) })} /></Field></div></>}</>,
      5: () => <><Checks l={at(5)} />{plan?.checks.some((c: Any) => c.code === "data") && <label className="check"><input type="checkbox" checked={o.reuse_data} onChange={(e) => set({ ...o, reuse_data: e.target.checked })} /><span>{t("Réutiliser les données existantes de cette application")}</span></label>}
        {plan?.mounts.length > 0 && <dl><dt>{t("Dossiers utilisés")}</dt><dd>{[...new Set<string>(plan.mounts.map((x: Any) => x.source))].map((x) => <div key={x}><code>{x}</code></div>)}</dd></dl>}
        {plan?.mounts.some((x: Any) => x.customizable) && expert && (can("admin") ? <Paths plan={plan} o={o} put={put} /> : <p className="muted">{t("Seul un administrateur peut choisir un dossier du serveur.")}</p>)}</>,
      6: () => <><Checks l={at(6)} />{vars.length ? <div className="form">{vars.map((v: Any) => <Var key={v.name} v={v} value={o.values[v.name]} set={(x) => put("values", v.name, x)} />)}</div> : <p className="muted">{t("Rien à fournir. Les mots de passe sont générés et gardés chiffrés.")}</p>}</>,
      7: () => <><Checks l={at(7)} />{plan && <Risk level={plan.risk.level} />}{tp.risk.findings.length > 0 && <ul className="plain">{tp.risk.findings.map((f: Any, i: number) => <li key={i}><Risk level={f.level} /><span>{f.text} <small>{f.service}</small></span></li>)}</ul>}
        {grants.length > 0 && <><p>{t("Cette application demande des droits étendus sur le serveur. N'acceptez que si vous faites confiance à son éditeur.")}</p>{can("admin") ? grants.map((g: string) => <label key={g} className="check"><input type="checkbox" checked={o.grants.includes(g)} onChange={(e) => set({ ...o, grants: e.target.checked ? [...o.grants, g] : o.grants.filter((x: string) => x !== g) })} /><span>{t(GRANT[g])}</span></label>) : <p className="muted">{t("Un administrateur doit donner ces autorisations.")}</p>}</>}</>,
      8: () => <>{sim && <Note>{t("Simulation : NEXUS calcule le plan complet sans rien télécharger ni créer.")}</Note>}{bad.length > 0 && <Note kind="error">{t("Corrigez les points bloquants pour continuer.")} {[...new Set(bad.map((c) => WHERE[c.code] ?? 1))].map((n) => <button key={n} className="link" style={{ marginRight: 12 }} onClick={() => move(n)}>{t(STEPS[n])}</button>)}</Note>}<Checks l={checks} />
        {plan && <><dl><dt>{t("Risque")}</dt><dd><Risk level={plan.risk.level} /></dd><dt>{t("Adresse")}</dt><dd>{plan.url ? <code>{plan.url}</code> : t("aucune interface web")}</dd><dt>{t("Images")}</dt><dd>{plan.images.map((i: Any) => <div key={i.image}><code>{i.image}</code> {i.present && <small>{t("déjà présente")}</small>}</div>)}</dd>
          <dt>{t("Réseau")}</dt><dd>{plan.network.name ? `${plan.network.name} (${plan.network.subnet})` : t("réseau du serveur")}</dd><dt>{t("Ports")}</dt><dd>{plan.ports.filter((p: Any) => p.host).map((p: Any) => <div key={p.key}>{p.host} → {p.service}:{p.container}/{p.protocol}</div>)}{!plan.ports.some((p: Any) => p.host) && t("aucun")}</dd>
          {plan.net?.flows.length > 0 && <><dt>{t("Échanges internes")}</dt><dd>{plan.net.flows.map((f: Any) => <div key={f.source + f.target + f.port}>{f.source} → {f.target} : {f.port}/{f.protocol} <small>{f.why}</small></div>)}</dd></>}
          {plan.network.name && <><dt>{t("Sorties Internet")}</dt><dd>{plan.net?.egress.length ? plan.net.egress.map((f: Any) => <div key={f.service + f.port}>{f.service} : {f.port}/{f.protocol}</div>) : t("aucune")}</dd></>}
          <dt>{t("Données")}</dt><dd>{plan.mounts.length ? [...new Set<string>(plan.mounts.map((x: Any) => x.source))].map((x) => <div key={x}><code>{x}</code></div>) : t("aucune")}</dd><dt>{t("Mémoire estimée")}</dt><dd>{bytes(plan.estimate_memory)}</dd></dl>
          {plan.notes.map((n: string) => <Note key={n} kind="warn">{n}</Note>)}{(expert || sim) && <details><summary>{t("Plan technique complet")}</summary><pre className="block">{JSON.stringify(plan, null, 2)}</pre></details>}</>}</>,
      9: () => plan && <><p>{t("NEXUS va créer {c} conteneur(s), {v} volume(s) et un réseau dédié. En cas d'échec, seules ces nouvelles ressources seront retirées.", { c: plan.services.length, v: plan.volumes.length })}</p><Risk level={plan.risk.level} />{checks.filter((c) => c.level === "warn").map((c) => <Note key={c.text} kind="warn">{c.text}</Note>)}
        <label className="check"><input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} /><span>{t("J'ai relu le récapitulatif et j'autorise cette installation.")}</span></label>
        <div><Btn kind="primary big" disabled={!agree || !plan.ok || busy} run={async () => { const r = await api("POST", "/installs", { ...body, instance: plan.instance, fingerprint: plan.fingerprint }); setTask(r.task); move(RUN_); }}>{t("Lancer l'installation")}</Btn></div></>,
      10: () => <><TaskView id={task} onEnd={(x) => void finished(x)} />{end && end.status !== "done" && <div className="row"><button className="btn" onClick={() => { setTask(""); setEnd(null); move(RECAP); }}>{t("Revenir aux réglages")}</button><Link to="/assistant" state={{ ask: t("L'installation de {n} a échoué : {e}", { n: plan?.name ?? a.name, e: (end.error ?? "").slice(0, 600) }) }}>{t("Demander de l'aide à l'assistant")}</Link></div>}{!end && <p className="muted">{t("Vous pouvez quitter cette page, l'installation continue.")}</p>}</>,
      11: () => inst ? <><Note kind={inst.verified ? "ok" : "warn"}>{inst.verified ? t("L'application répond : NEXUS a reçu une réponse de son interface web.") : t("Les conteneurs sont démarrés, mais l'interface web n'a pas pu être vérifiée.")}</Note><ul className="plain">{inst.containers.map((c: Any) => <li key={c.name}><Tag kind={c.state === "running" ? "ok" : "error"}>{c.state === "running" ? t("Démarré") : c.state}</Tag><span>{c.service || c.name} <code>{c.image}</code></span></li>)}</ul></> : <Note kind="warn">{t("L'état de l'application n'a pas pu être relu.")}</Note>,
      12: () => inst && <>{inst.url ? <p style={{ fontSize: "1.1em" }}>{t("Votre application est à cette adresse :")} <a href={inst.url} target="_blank" rel="noreferrer noopener">{inst.url}</a></p> : <p>{t("Cette application n'a pas d'interface web.")}</p>}<div className="row">{inst.url && <a className="btn primary big" href={inst.url} target="_blank" rel="noreferrer noopener"><ExternalLink size={17} />{t("Ouvrir l'application")}</a>}<Link className="btn big" to={`/apps/${inst.id}`}>{t("Gérer l'application")}</Link></div>
        {m.variables.some((v: Any) => ["secret", "password"].includes(v.type)) && <Note><KeyRound size={15} aria-hidden /> {t("Les mots de passe générés sont dans la fiche de l'application, bouton « Afficher les mots de passe ».")}</Note>}<p className="muted">{t("Installée le {d}", { d: date(inst.created) })}</p></>,
    };
    return <Page title={task ? t("Installation de {n}", { n: plan?.name ?? a.name }) : sim ? t("Simuler {n}", { n: a.name }) : t("Installer {n}", { n: a.name })} intro={task ? undefined : t("Rien n'est modifié sur le serveur avant votre confirmation.")} actions={busy && !task ? <Tag>{t("Vérification…")}</Tag> : plan && !task && <Tag kind={plan.ok ? "ok" : "error"}>{plan.ok ? t("Prêt") : t("Bloqué")}</Tag>}>
      {preset && !task && <Note>{t("Réglages préparés par l'assistant. Relisez-les : rien n'est installé sans votre confirmation.")}</Note>}
      {error && <Note kind="error">{error}</Note>}
      <div className="wizard"><ol className="wsteps" aria-label={t("Étapes")}>{STEPS.map((s, n) => { const l = level(n); return <li key={s} className={l === "info" ? "ok" : l}><button type="button" aria-current={n === step ? "step" : undefined} disabled={!open(n)} onClick={() => move(n)}><span className="n" aria-hidden>{l === "error" ? <CircleAlert size={14} /> : l === "warn" ? <TriangleAlert size={13} /> : l && n !== step ? <Check size={14} /> : n + 1}</span><span className="t">{t(s)}</span></button></li>; })}</ol>
        <Card className="wbody"><h2 ref={title} tabIndex={-1}>{t(STEPS[step])}</h2>{panes[step]()}
          {!task && <footer>{step > 0 ? <button className="btn" onClick={() => move(prev())}><ChevronLeft size={16} />{t("Précédent")}</button> : <Link className="btn" to={`/store/${id}`}>{t("Annuler")}</Link>}
            {step < CONFIRM && !(sim && step === RECAP) && <button className="btn primary" disabled={!plan || busy || (step === RECAP && !plan.ok)} onClick={() => move(next())}>{t("Continuer")}<ChevronRight size={16} /></button>}{sim && step === RECAP && plan?.ok && <Link className="btn primary" to={`/store/${id}/install/${tpl}`} reloadDocument>{t("Passer à l'installation")}</Link>}</footer>}
          {step === CHECK && <footer><span /><button className="btn primary" disabled={!inst} onClick={() => move(ACCESS)}>{t("Continuer")}<ChevronRight size={16} /></button></footer>}</Card></div></Page>;
  }}</Load>;
}

function Var({ v, value, set }: { v: Any; value: string | undefined; set: (x: string) => void }) {
  const label = v.label || v.name, sec = v.type === "secret" || v.type === "password";
  if (v.type === "boolean") return <label className="check"><input type="checkbox" checked={(value ?? v.default) === "true"} onChange={(e) => set(String(e.target.checked))} /><span>{label}</span></label>;
  return <Field label={label + (v.required ? " *" : "")} help={v.type === "secret" ? t("Vide : généré automatiquement.") : v.description || (label !== v.name ? v.name : undefined)}>
    {v.options?.length ? <select value={value ?? v.default} onChange={(e) => set(e.target.value)}>{!v.options.includes(value ?? v.default) && <option value={value ?? v.default}>{value ?? v.default}</option>}{v.options.map((x: string) => <option key={x}>{x}</option>)}</select>
      : <input type={sec ? "password" : v.type === "number" ? "number" : "text"} autoComplete={sec ? "new-password" : "off"} value={value ?? (sec ? "" : v.default)} onChange={(e) => set(e.target.value)} />}</Field>;
}

function Paths({ plan, o, put }: { plan: Any; o: Any; put: (k: string, key: string, v: string) => void }) {
  const s = useApi("/settings"), roots = s.data?.agent?.bind_roots ?? [];
  return <><p className="muted">{roots.length ? t("Dossiers autorisés : {r}", { r: roots.join(", ") }) : t("Aucun dossier du serveur n'est autorisé pour l'instant. Ajoutez-le dans NEXUS_AGENT_BIND_ROOTS.")}</p><div className="form">{plan.mounts.filter((x: Any) => x.customizable).map((x: Any) => <Field key={x.key} label={x.key} help={x.user_path ? t("Le modèle prévoit ici vos fichiers personnels ({p}).", { p: x.user_path }) : undefined}><input disabled={!roots.length} value={o.paths[x.key] ?? ""} placeholder={x.source} spellCheck={false} onChange={(e) => put("paths", x.key, e.target.value)} /></Field>)}</div></>;
}
