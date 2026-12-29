import { useState } from "react";
import { api, ApiError, setCsrf } from "../api";
import { getLang, setLang, t } from "../prefs";
import { Field, Note } from "../ui";

export function Gate({ setup, done }: { setup: boolean; done: () => void }) {
  const [f, set] = useState({ setup_code: "", username: "", password: "", again: "", code: "" });
  const [error, setError] = useState(""), [totp, setTotp] = useState(false), [busy, setBusy] = useState(false);
  const on = (k: keyof typeof f) => ({ value: f[k], onChange: (e: { target: { value: string } }) => set({ ...f, [k]: e.target.value }) });
  async function submit() {
    if (setup && f.password !== f.again) return setError(t("Les deux mots de passe sont différents."));
    setBusy(true); setError("");
    try {
      const u = await api("POST", setup ? "/auth/setup" : "/auth/login", setup ? { setup_code: f.setup_code, username: f.username, password: f.password } : { username: f.username, password: f.password, code: f.code });
      setCsrf(u.csrf); done();
    } catch (e) {
      const x = e as ApiError;
      if (x.code === "totp_required" && !totp) setTotp(true); else setError(x.message);
    }
    setBusy(false);
  }
  return <main className="gate"><form className="card" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
    <div className="row between"><div className="brand"><img src="/icon.svg" alt="" /><span>NEXUS<small>Mega Store</small></span></div>
      <button type="button" className="link" lang={getLang() === "fr" ? "en" : "fr"} onClick={() => setLang(getLang() === "fr" ? "en" : "fr")}>{getLang() === "fr" ? "English" : "Français"}</button></div>
    <h1>{setup ? t("Créer l'administrateur") : t("Connexion")}</h1>
    {setup && <><p>{t("Ce compte aura tous les droits sur NEXUS. Le code d'installation prouve que vous avez accès au serveur.")}</p>
      <Field label={t("Code d'installation")} help={<>{t("Affichez-le sur le serveur avec :")} <code>docker exec nexus-backend cat /data/setup-code</code></>}><input required autoFocus autoComplete="off" spellCheck={false} {...on("setup_code")} /></Field></>}
    <Field label={t("Nom d'utilisateur")}><input required autoFocus={!setup} autoComplete="username" autoCapitalize="none" spellCheck={false} {...on("username")} /></Field>
    <Field label={t("Mot de passe")} help={setup ? t("12 caractères au minimum.") : undefined}><input required type="password" autoComplete={setup ? "new-password" : "current-password"} {...on("password")} /></Field>
    {setup && <Field label={t("Confirmer le mot de passe")}><input required type="password" autoComplete="new-password" {...on("again")} /></Field>}
    {totp && <Field label={t("Code de vérification")} help={t("Code à 6 chiffres de votre application d'authentification.")}><input required autoFocus inputMode="numeric" autoComplete="one-time-code" {...on("code")} /></Field>}
    {error && <Note kind="error">{error}</Note>}
    <button className="btn primary" disabled={busy}>{setup ? t("Créer le compte") : t("Se connecter")}</button>
  </form></main>;
}
