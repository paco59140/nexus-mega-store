// Captures réelles : node e2e/screenshots.mjs <adresse> <dossier> [page|tout] [application]
import { chromium } from "@playwright/test";
const [, , base, out] = process.argv;
const b = await chromium.launch({ channel: process.platform === "win32" ? "msedge" : undefined });
async function open(viewport, colorScheme, name) {
  const p = await (await b.newContext({ viewport, colorScheme, locale: "fr-FR", deviceScaleFactor: 2, baseURL: base })).newPage();
  await p.goto("/"); await p.locator("h1").waitFor();
  if (await p.getByRole("heading", { name: "Créer l'administrateur" }).isVisible()) {
    await p.screenshot({ path: `${out}/00-premier-demarrage.png` });
    await p.getByLabel(/Code d'installation/).fill("code-de-test-e2e"); await p.getByLabel(/Confirmer/).fill("Une-phrase-de-test-42");
  }
  await p.getByLabel(/Nom d'utilisateur/).fill("chef"); await p.getByLabel(/^Mot de passe/).fill("Une-phrase-de-test-42");
  await p.locator("form button.primary").click(); await p.getByRole("heading", { name: "Accueil", level: 1 }).waitFor();
  return { p, shot: async (url, n, prep) => { await p.goto(url); await p.locator("main h1").waitFor(); await p.waitForLoadState("networkidle"); if (prep) await prep(p); await p.screenshot({ path: `${out}/${n}.png` }); console.log(n); } };
}
const only = process.argv[4], app = process.argv[5] ?? "memos";
const d = await open({ width: 1440, height: 900 }, "light");
// Fenêtres du cahier V1.2.0 d'abord, puis les autres pages.
const install = async (p) => { await p.locator(".hero .btn.primary").first().click(); await p.getByText(/^(Prêt|Bloqué)$/).first().waitFor({ timeout: 20000 }); await p.waitForTimeout(400); };
const recap = async (p) => { await install(p); await p.getByRole("button", { name: /Récapitulatif/ }).click(); await p.waitForTimeout(300); };
const cmp = async (p) => { await p.evaluate(() => localStorage.setItem("nexus.compare", "memos,trilium,joplin-server,linkding")); await p.reload(); await p.waitForLoadState("networkidle"); };
const pages = [["/", "accueil"], ["/store", "catalogue"], ["/docker", "centre-docker"], [`/store/${app}`, "fiche"], [`/store/${app}`, "assistant-installation", install], [`/store/${app}`, "installation-recapitulatif", recap], ["/apps", "applications-installees"], ["/dashboard", "tableau-de-bord"], ["/assistant", "assistant-ia"], ["/security", "securite"], ["/compare", "comparateur", cmp],
  ["/categories", "categories"], ["/certified", "certifiees"], ["/networks", "reseau"], ["/backups", "sauvegardes"], ["/updates", "mises-a-jour"], ["/activity", "activite"], ["/sources", "sources"], ["/settings", "parametres"], ["/lab", "laboratoire"], ["/compatibility", "compatibilite"], ["/help", "aide"], ["/popular", "populaires"], ["/new", "nouveautes"], ["/monitoring", "surveillance"], ["/containers", "conteneurs"]];
let i = 1;
for (const [u, n, prep] of pages) { const id = `${String(i++).padStart(2, "0")}-${n}`; if (!only || only === "tout" || n.includes(only)) await d.shot(u, id, prep); }
if (!only || only === "tout") {
  await d.p.evaluate(() => localStorage.setItem("nexus.compare", ""));
  const n = await open({ width: 1440, height: 900 }, "dark"); await n.shot("/", "30-sombre-accueil"); await n.shot("/store?q=photo", "31-sombre-catalogue"); await n.shot(`/store/${app}`, "32-sombre-fiche"); await n.shot("/dashboard", "33-sombre-tableau-de-bord");
  const t = await open({ width: 390, height: 844 }, "light"); for (const [u, k] of [["/", "accueil"], ["/store", "catalogue"], [`/store/${app}`, "fiche"], ["/apps", "applications"], ["/dashboard", "tableau-de-bord"]]) await t.shot(u, `40-telephone-${k}`);
}
await b.close();
