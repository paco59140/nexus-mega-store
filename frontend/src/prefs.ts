import en from "./en.json";

/** Langues livrées. Pour en ajouter une (de, es, it, pt, nl, ja, zh) : un fichier comme en.json, puis une ligne ici. Une langue incomplète n'est pas proposée. */
export const LANGS = { fr: { name: "Français", locale: "fr-FR", texts: null }, en: { name: "English", locale: "en-GB", texts: en as Record<string, string> } } as const;
export type Lang = keyof typeof LANGS;
export type Theme = "auto" | "light" | "dark";
export type Density = "comfortable" | "compact";
export const ACCENTS = ["petrole", "bleu", "violet", "framboise", "cuivre", "foret"] as const;
export type Accent = (typeof ACCENTS)[number];

const read = (k: string, d: string) => { try { return localStorage.getItem(k) ?? d; } catch { return d; } };
const write = (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* stockage indisponible : réglage limité à cette page */ } };

const wanted = read("nexus.lang", "fr");
let lang: Lang = wanted in LANGS ? (wanted as Lang) : "fr";
let theme = read("nexus.theme", "auto") as Theme;
let accent = read("nexus.accent", "petrole") as Accent;
let density = read("nexus.density", "comfortable") as Density;
const listeners = new Set<() => void>();
export const onPrefs = (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; };
export const getLang = () => lang;
export const getTheme = () => theme;
export const getAccent = () => accent;
export const getDensity = () => density;
/** Réglage d'affichage gardé dans ce navigateur (vue du catalogue, menu replié…). */
export const pref = (k: string, d = "") => read(`nexus.${k}`, d);
export const setPref = (k: string, v: string) => { write(`nexus.${k}`, v); listeners.forEach((f) => f()); };

const media = typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: dark)") : null;
export function applyTheme() {
  const dark = theme === "dark" || (theme === "auto" && !!media?.matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.documentElement.dataset.accent = accent;
  document.documentElement.dataset.density = density;
  document.documentElement.lang = lang;
}
media?.addEventListener("change", applyTheme);
export function setTheme(v: Theme) { theme = v; write("nexus.theme", v); applyTheme(); listeners.forEach((f) => f()); }
export function setLang(v: Lang) { lang = v; write("nexus.lang", v); applyTheme(); listeners.forEach((f) => f()); }

export function setAccent(v: Accent) { accent = v; write("nexus.accent", v); applyTheme(); listeners.forEach((f) => f()); }
export function setDensity(v: Density) { density = v; write("nexus.density", v); applyTheme(); listeners.forEach((f) => f()); }

/** Applications choisies pour le comparateur, quatre au plus. */
export const getCompare = () => read("nexus.compare", "").split(",").filter((x) => /^[a-z0-9-]+$/.test(x)).slice(0, 4);
export function setCompare(ids: string[]) { setPref("compare", [...new Set(ids)].slice(0, 4).join(",")); }

/** Le texte français sert de clé ; tests/i18n.test.ts vérifie que chaque texte a sa traduction. */
export function t(fr: string, vars?: Record<string, string | number>): string {
  let s: string = LANGS[lang].texts?.[fr] ?? fr;
  for (const [k, v] of Object.entries(vars ?? {})) s = s.replaceAll(`{${k}}`, String(v));
  return s;
}

const loc = () => LANGS[lang].locale;
export const num = (n: number | null | undefined, d = 0) => (n == null ? "–" : n.toLocaleString(loc(), { maximumFractionDigits: d }));
export const date = (s: number | null | undefined) => (s ? new Date(s * 1000).toLocaleString(loc(), { dateStyle: "medium", timeStyle: "short" }) : "–");
/** « il y a 3 h » : repère rapide, la date exacte reste dans l'infobulle ou la fiche. */
export function ago(s: number | null | undefined): string {
  if (!s) return "–";
  const d = s - Date.now() / 1000, f = new Intl.RelativeTimeFormat(loc(), { numeric: "auto" });
  for (const [n, u] of [[86400, "day"], [3600, "hour"], [60, "minute"]] as const) if (Math.abs(d) >= n) return f.format(Math.round(d / n), u);
  return f.format(0, "minute");
}
export function duration(s: number | null | undefined): string {
  if (s == null) return "–";
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? t("{d} j {h} h", { d, h }) : h ? t("{h} h {m} min", { h, m }) : t("{m} min", { m });
}
export function bytes(n: number | null | undefined): string {
  if (n == null) return "–";
  const u = lang === "en" ? ["B", "KB", "MB", "GB", "TB"] : ["o", "Ko", "Mo", "Go", "To"];
  let i = 0;
  while (n >= 1024 && i < 4) { n /= 1024; i++; }
  return `${num(n, i > 2 ? 1 : 0)} ${u[i]}`;
}
