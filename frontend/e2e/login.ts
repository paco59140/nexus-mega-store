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
