import { Bot, MessageSquarePlus, Send, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api, events, get, useApi, type Any } from "../api";
import { t } from "../prefs";
import { Load, Note, Page, Tag, toast, useCan } from "../ui";

interface Msg { role: "user" | "assistant"; content: string; apps?: Any[]; notice?: string; facts?: string; actions?: Any[]; model?: string }

/** Texte du modèle affiché sans interprétation HTML ; seuls les blocs de code et [identifiant] sont reconnus. */
export function Answer({ m }: { m: Msg }) {
  const nav = useNavigate(), ids = new Set((m.apps ?? []).map((a) => a.id));
  return <>{m.content.replace(/<think>[\s\S]*?(<\/think>|$)/g, "").split(/```/).map((part, i) => {
    if (i % 2) { const code = part.replace(/^\w*\n/, ""), yaml = /^ya?ml/i.test(part) || /^services:/m.test(code); return <div key={i} className="stack"><pre className="block">{code}</pre>{yaml && <div><button className="btn small" onClick={() => nav("/store/import", { state: { yaml: code } })}>{t("Contrôler ce fichier avant installation")}</button></div>}</div>; }
    return part.trim() ? <p key={i}>{part.trim().split(/(\[[a-z0-9-]+\])/).map((s, j) => { const id = /^\[([a-z0-9-]+)\]$/.exec(s)?.[1]; return id && ids.has(id) ? <Link key={j} to={`/store/${id}`}>{id}</Link> : s; })}</p> : null;
  })}</>;
}
const restore = (m: Any): Msg => ({ role: m.role, content: m.content, apps: m.extra.apps || undefined, facts: m.extra.facts?.answer, actions: m.extra.facts?.actions, notice: m.extra.fallback || m.extra.error, model: m.extra.model });

export function Assistant() {
  const st = useApi("/ai/status"), can = useCan(), cs = useApi(can("operator") ? "/docker/containers" : null), hist = useApi("/ai/conversations"), ask = useLocation().state?.ask as string | undefined;
  const [msgs, set] = useState<Msg[]>([]), [text, setText] = useState(ask ?? ""), [box, setBox] = useState(""), [model, setModel] = useState(""), [busy, setBusy] = useState(false), [cid, setCid] = useState("new"), end = useRef<HTMLDivElement>(null), nav = useNavigate();
  useEffect(() => { if (msgs.length) end.current?.scrollIntoView({ block: "end" }); }, [msgs]);
  const fresh = () => { set([]); setCid("new"); setText(""); };
  const open = async (id: string) => { try { const c = await get(`/ai/conversations/${id}`); set(c.messages.map(restore)); setCid(id); } catch (e) { toast((e as Error).message, "error"); } };
  async function send(q: string) {
    if (!q.trim() || busy) return;
    const l: Msg[] = [...msgs, { role: "user", content: q }]; setText(""); setBusy(true); set([...l, { role: "assistant", content: "" }]);
    const upd = (f: (m: Msg) => Msg) => set((o) => [...o.slice(0, -1), f(o[o.length - 1])]);
    try {
      for await (const e of events("/ai/chat", { messages: l.slice(-20).map((m) => ({ role: m.role, content: (m.content || m.facts || "…").slice(0, 8000) })), container: box, model, conversation: cid })) {
        if (e.type === "text") upd((m) => ({ ...m, content: m.content + e.text })); else if (e.type === "apps") upd((m) => ({ ...m, apps: e.apps })); else if (e.type === "facts") upd((m) => ({ ...m, facts: e.answer, actions: e.actions })); else if (e.type === "fallback" || e.type === "error") upd((m) => ({ ...m, notice: e.text })); else if (e.type === "model") upd((m) => ({ ...m, model: e.model })); else if (e.type === "conversation") setCid(e.id);
      }
    } catch (e) { toast((e as Error).message, "error"); upd((m) => ({ ...m, notice: (e as Error).message })); }
    setBusy(false); void hist.reload();
  }
  const ideas: [string, string][] = [["Trouver", "Je cherche un logiciel libre pour gérer mes photos de famille."], ["Mon NAS", "Quelles applications fonctionnent avec 4 Go de RAM ?"], ["Alternative", "Propose une alternative plus légère à Nextcloud."], ["Dépannage", "Pourquoi mon application ne démarre-t-elle pas ?"], ["Préparation", "Prépare Flowise avec mon Ollama existant."], ["Entretien", "Que dois-je faire pour l'entretien ?"]];
  return <Page title={t("Assistant IA")} intro={t("L'assistant propose, NEXUS vérifie, vous validez. Il ne peut rien exécuter ni installer.")}>
    <div className="talk"><aside className="card"><button className="btn" onClick={fresh} disabled={busy}><MessageSquarePlus size={16} />{t("Nouvelle conversation")}</button>
      <Load q={hist}>{(l) => l.length ? <ul className="hist" aria-label={t("Conversations")}>{l.map((c: Any) => <li key={c.id}><button aria-current={c.id === cid} disabled={busy} title={c.title} onClick={() => void open(c.id)}>{c.title}</button><button className="icon" aria-label={t("Supprimer la conversation {n}", { n: c.title })} disabled={busy} onClick={() => void api("DELETE", `/ai/conversations/${c.id}`).then(() => { if (c.id === cid) fresh(); void hist.reload(); }).catch((e) => toast(e.message, "error"))}><Trash2 size={15} /></button></li>)}</ul> : <p className="empty">{t("Vos conversations apparaîtront ici. Elles sont chiffrées et visibles de vous seul.")}</p>}</Load></aside>
      <div className="stack"><Load q={st}>{(d) => d.reachable && d.models.length ? <div className="row"><Tag kind="ok">Ollama {d.version}</Tag><label className="row"><span className="muted">{t("Modèle")}</span><select style={{ width: "auto", maxWidth: 320 }} value={model || d.model} onChange={(e) => setModel(e.target.value)}>{d.models.map((m: Any) => <option key={m.name} value={m.name}>{m.name}{m.parameters && ` (${m.parameters})`}</option>)}</select></label></div> : <Note kind="warn">{d.enabled ? d.error || t("Ollama répond, mais aucun modèle n'est installé.") : t("Aucune adresse Ollama n'est configurée.")} {t("La recherche d'applications reste disponible sans IA.")} <Link to="/settings">{t("Configurer")}</Link></Note>}</Load>
        <div className="chat" aria-live="polite">{msgs.length === 0 && <><div className="row"><span className="logo" style={{ width: 44, height: 44 }}><Bot size={24} aria-hidden /></span><h2>{t("Que voulez-vous faire avec votre serveur ?")}</h2></div><div className="ideas">{ideas.map(([k, x]) => <button key={x} onClick={() => void send(t(x))}><small>{t(k)}</small>{t(x)}</button>)}</div></>}
          {msgs.map((m, i) => <div key={i} className={`msg ${m.role}`}>{m.role === "user" ? <p>{m.content}</p> : <>{m.notice && <Note kind="warn">{m.notice}</Note>}{m.facts && <div className="facts"><Tag kind="ok">{t("Calculé par NEXUS")}</Tag><Answer m={{ ...m, content: m.facts }} />{m.actions?.map((a) => <button key={a.to + a.label} className="btn primary" onClick={() => nav(a.to, { state: { preset: a.preset } })}>{a.label}</button>)}</div>}{m.content && <Tag kind="info">{t("Suggestion de l'IA locale, à vérifier")}</Tag>}{m.content ? <Answer m={m} /> : busy && i === msgs.length - 1 && !m.notice && !m.facts && <p className="muted">{t("Réflexion en cours…")}</p>}{m.apps && m.apps.length > 0 && <div className="row"><small>{t("Applications du catalogue :")}</small>{m.apps.map((a) => <Link key={a.id} className="chip" to={`/store/${a.id}`}>{a.name}</Link>)}</div>}{m.model && m.content && <small>{m.model}</small>}</>}</div>)}</div>
        <form className="stack ask" onSubmit={(e) => { e.preventDefault(); void send(text); }}><div><input aria-label={t("Votre question")} placeholder={t("Décrivez votre besoin ou collez une erreur")} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)} /><button className="btn primary" disabled={busy || !text.trim()}><Send size={16} />{t("Envoyer")}</button></div>
          {cs.data && <label className="row"><span className="muted">{t("Joindre les journaux de")}</span><select style={{ width: "auto", maxWidth: 260 }} value={box} onChange={(e) => setBox(e.target.value)}><option value="">{t("aucun conteneur")}</option>{cs.data.map((c: Any) => <option key={c.id}>{c.name}</option>)}</select></label>}</form><div ref={end} /></div></div></Page>;
}
