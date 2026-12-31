import { expect, type Page } from "@playwright/test";
export const USER = "chef", PASS = "Une-phrase-de-test-42";
export async function login(p: Page) {
  await p.goto("/");
  await expect(p.locator("h1")).toBeVisible();
  const setup = await p.getByRole("heading", { name: "Créer l'administrateur" }).isVisible();
  if (setup) { await p.getByLabel(/Code d'installation/).fill("code-de-test-e2e"); await p.getByLabel(/Confirmer/).fill(PASS); }
  await p.getByLabel(/Nom d'utilisateur/).fill(USER);
  await p.getByLabel(/^Mot de passe/).fill(PASS);
  await p.getByRole("button", { name: setup ? "Créer le compte" : "Se connecter" }).click();
  await expect(p.getByRole("heading", { name: "Accueil", level: 1 })).toBeVisible();
}
/** Relève les erreurs JavaScript et les violations de la politique de contenu. */
export function watch(p: Page) {
  const errors: string[] = [];
  p.on("pageerror", (e) => errors.push(String(e)));
  p.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  return errors;
}

/** Textes dont le contraste est inférieur au seuil WCAG AA. */
export function contrast() {
  const rgb = (c: string) => { const x = document.createElement("canvas").getContext("2d")!; x.fillStyle = c; x.fillRect(0, 0, 1, 1); return [...x.getImageData(0, 0, 1, 1).data]; };
  const lum = (c: number[]) => { const [r, g, b] = c.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const bg = (e: Element | null): number[] => { const layers: number[][] = []; for (; e; e = e.parentElement) { const c = rgb(getComputedStyle(e).backgroundColor); if (c[3]) layers.push(c); if (c[3] === 255) break; } let out = [255, 255, 255]; for (const l of layers.reverse()) out = out.map((v, i) => v + (l[i] - v) * (l[3] / 255)); return out; };
  const bad = new Set<string>();
  for (const e of document.querySelectorAll("body *")) {
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent!.trim()) || !(e as HTMLElement).offsetParent) continue;
    const s = getComputedStyle(e); if (s.visibility === "hidden" || e.closest(":disabled,.skip,.code textarea")) continue;
    const a = lum(rgb(s.color)), b = lum(bg(e)), r = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05), size = parseFloat(s.fontSize);
    if (r < (size >= 24 || (size >= 18.6 && Number(s.fontWeight) >= 700) ? 3 : 4.5)) bad.add(`${e.tagName}.${e.className} « ${e.textContent!.slice(0, 30)} » ${r.toFixed(2)}`);
  }
  return [...bad].slice(0, 8);
}
