import { expect, test } from "@playwright/test";
import { contrast, login, PASS, USER, watch } from "./login";

test.describe.configure({ mode: "serial" });

test("premier administrateur, déconnexion, connexion refusée puis acceptée", async ({ page }) => {
  const errors = watch(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Créer l'administrateur" })).toBeVisible();
  await page.getByLabel(/Code d'installation/).fill("mauvais");
  await page.getByLabel(/Nom d'utilisateur/).fill(USER);
  await page.getByLabel(/^Mot de passe/).fill(PASS);
  await page.getByLabel(/Confirmer/).fill(PASS);
  await page.getByRole("button", { name: "Créer le compte" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByLabel(/Code d'installation/).fill("code-de-test-e2e");
  await page.getByRole("button", { name: "Créer le compte" }).click();
  await expect(page.getByRole("heading", { name: "Accueil", level: 1 })).toBeVisible();
  await page.getByRole("button", { name: "Mon profil" }).click();
  await page.getByRole("button", { name: "Se déconnecter" }).click();
  await page.getByLabel(/Nom d'utilisateur/).fill(USER);
  await page.getByLabel(/^Mot de passe/).fill("faux-mot-de-passe");
  await page.getByRole("button", { name: "Se connecter" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await login(page);
  expect(errors).toEqual([]);
});

test("recherche, filtre et fiche d'une application", async ({ page }) => {
  await login(page);
  await page.getByRole("searchbox", { name: "Rechercher partout" }).fill("zzz-introuvable");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Aucune application ne correspond.", { exact: false })).toBeVisible();
  await page.getByRole("searchbox", { name: "Rechercher dans cette liste" }).fill("");
  await expect(page.locator("a.app").first()).toBeVisible();
  const total = await page.locator("a.app").count();
  await page.getByRole("button", { name: /^Filtres/ }).click();
  await page.getByRole("combobox", { name: "État" }).selectOption("valid");
  await expect.poll(() => page.locator("a.app").count()).toBeLessThan(total);
  await page.locator("a.app").first().click();
  await expect(page.getByRole("heading", { name: "Provenance" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Installer" })).toBeVisible();
});

const YAML = `services:
  web:
    image: demo/web:1.0
    ports: ["8091:80"]
    environment: {APP_PASSWORD: "\${APP_PASSWORD:?requis}"}
    volumes: ["./data:/data"]
  db:
    image: demo/db:1.0
    volumes: ["dbdata:/var/lib/data"]
volumes: {dbdata: {}}
`;
test("import Compose, port occupé détecté, installation suivie en direct", async ({ page }) => {
  const errors = watch(page);
  await login(page);
  await page.goto("/store/import");
  await page.getByLabel(/Nom de l'application/).fill("Appli de test");
  await page.getByLabel(/Fichier Compose/).fill(YAML);
  await page.getByRole("button", { name: "Analyser" }).click();
  await expect(page.getByText("Fichier lisible : 2 service(s)", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Importer et préparer l'installation" }).click();
  await expect(page.getByRole("heading", { name: "Installer Appli de test" })).toBeVisible();
  const step = (n: string) => page.getByRole("list", { name: "Étapes" }).getByRole("button", { name: n }), next = page.getByRole("button", { name: "Continuer" });
  await expect(step("Installation")).toBeDisabled();
  await expect(page.getByText("Bloqué", { exact: true })).toBeVisible(); // le mot de passe obligatoire manque
  await next.click();
  await expect(page.getByRole("heading", { name: "Stockage", exact: true })).toBeVisible(); // le mode simple va droit aux décisions attendues : les dossiers, puis le mot de passe
  const folder = page.getByRole("textbox").and(page.locator("main .pick input")).first();
  await folder.fill("/etc/x");
  await expect(page.getByText("dossier du système refusé", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: /^Parcourir/ }).first().click();
  const dlg = page.getByRole("dialog");
  await dlg.getByRole("button", { name: "/volume1" }).click();
  await dlg.getByRole("button", { name: "Projets" }).click();
  await dlg.getByLabel(/Nouveau sous-dossier/).fill("essai");
  await dlg.getByRole("button", { name: "Choisir ce dossier" }).click();
  await expect(folder).toHaveValue("/volume1/Projets/essai");
  await expect(page.getByText("lire, modifier et effacer", { exact: false })).toBeVisible();
  await next.click();
  await expect(page.getByRole("heading", { name: "Réglages", exact: true })).toBeVisible();
  await page.getByLabel(/APP_PASSWORD/).fill("mot-de-passe-app-123");
  await expect(page.getByText("Prêt", { exact: true })).toBeVisible();
  await step("Présentation").click();
  await page.getByRole("radio", { name: "Expert" }).click();
  await step("Ports et accès").click();
  await expect(page.getByText("8091", { exact: false }).first()).toBeVisible(); // port de Homepage, un autre est proposé
  await page.getByLabel(/web · 80\/tcp/).fill("8091");
  await expect(page.getByText("Bloqué", { exact: true })).toBeVisible();
  await step("Récapitulatif").click();
  await expect(next).toBeDisabled();
  await step("Ports et accès").click();
  await page.getByLabel(/web · 80\/tcp/).fill("");
  await expect(page.getByText("Prêt", { exact: true })).toBeVisible();
  await step("Récapitulatif").click();
  await next.click();
  const run = page.getByRole("button", { name: "Lancer l'installation" });
  await expect(run).toBeDisabled();
  await page.getByLabel(/J'ai relu/).check();
  await run.click();
  await expect(page.getByRole("heading", { name: "Vérification" })).toBeVisible({ timeout: 20_000 });
  await next.click();
  await expect(page.getByRole("link", { name: "Ouvrir l'application" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("application : arrêt, démarrage, sauvegarde, restauration simulée puis réelle", async ({ page }) => {
  await login(page);
  await page.goto("/apps");
  await page.getByRole("link", { name: "Appli de test" }).click();
  const done = () => expect(page.getByText("Terminée", { exact: true }).first()).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Arrêter" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Arrêter maintenant" }).click(); await done();
  await page.goto("/apps/appli-de-test");
  await expect(page.getByRole("button", { name: "Démarrer", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Arrêter" })).toHaveCount(0);
  await page.getByRole("button", { name: "Démarrer", exact: true }).click(); await done();
  await page.goto("/apps/appli-de-test");
  await page.getByRole("button", { name: "Sauvegarder maintenant" }).click(); await done();
  await page.goto("/apps/appli-de-test");
  await page.getByRole("button", { name: /^Changer de dossier/ }).first().click();
  const f = page.getByRole("dialog"), go = f.getByRole("button", { name: "Changer de dossier", exact: true });
  await expect(go).toBeDisabled();
  await f.getByLabel("Nouveau dossier", { exact: true }).fill("/volume1/Projets/ailleurs");
  await f.getByRole("button", { name: "Vérifier ce dossier" }).click();
  await expect(f.getByText("n'est jamais effacé", { exact: false })).toBeVisible();
  await go.click(); await done();
  await page.goto("/apps/appli-de-test");
  await expect(page.getByText("/volume1/Projets/ailleurs")).toBeVisible();
  await page.goto("/backups?target=appli-de-test");
  await page.getByRole("button", { name: "Vérifier" }).click();
  await expect(page.getByText("Empreintes conformes")).toBeVisible();
  await page.getByRole("button", { name: "Restaurer…" }).click();
  const d = page.getByRole("dialog");
  await expect(d.getByText("Simulation, rien n'a encore été modifié.", { exact: false })).toBeVisible();
  await expect(d.getByRole("button", { name: "Restaurer", exact: true })).toBeDisabled();
  await d.getByRole("radio", { name: /Restaurer dans une copie/ }).check();
  await expect(d.getByLabel(/Nom technique de la copie/)).toHaveValue("appli-de-test-copie");
  await d.getByRole("radio", { name: /Tout remettre comme avant/ }).check();
  await d.getByLabel(/Pour confirmer/).fill("appli-de-test");
  await d.getByRole("button", { name: "Restaurer", exact: true }).click(); await done();
});

test("modifier la configuration : port, conflit, variable, Compose, aperçu, application et retour", async ({ page }) => {
  test.setTimeout(90_000);
  const errors = watch(page);
  await login(page);
  await page.goto("/apps");
  await page.getByRole("link", { name: "Appli de test" }).first().click();
  await page.getByRole("link", { name: "Modifier la configuration" }).click();
  await expect(page.getByRole("heading", { name: "Modifier Appli de test", level: 1 })).toBeVisible();
  const tab = (n: string) => page.getByRole("radio", { name: n, exact: true }), dlg = page.getByRole("dialog"), save = page.getByRole("button", { name: "Enregistrer et appliquer" });
  await expect(save).toBeDisabled();
  await tab("Ports et accès web").click();
  await page.getByRole("button", { name: "Ajouter un port" }).click();
  const port = page.getByRole("group", { name: "Port 2" });
  await port.getByLabel("Port de l'application").fill("9000");
  await port.getByLabel("Port du serveur").fill("5678"); // déjà pris par n8n
  await page.getByRole("button", { name: "Prévisualiser les modifications" }).click();
  await expect(dlg.getByText("5678", { exact: false }).first()).toBeVisible();
  await dlg.getByRole("button", { name: /Utiliser le port/ }).click();
  await expect(port.getByLabel("Port du serveur")).not.toHaveValue("5678");
  await port.getByLabel("Port du serveur").fill("8765");
  await tab("Variables d'environnement").click();
  await expect(page.getByLabel("Valeur de APP_PASSWORD")).toHaveValue("••••••");
  await page.getByRole("button", { name: "Importer un .env" }).click();
  await dlg.getByLabel("Ou collez son contenu").fill("# essai\nEXTRA=\"bonjour le monde\"\nexport MODE=simple");
  await dlg.getByRole("button", { name: "Importer", exact: true }).click();
  await expect(page.getByLabel("Valeur de EXTRA")).toHaveValue("bonjour le monde");
  await tab("Docker Compose").click();
  const code = page.getByLabel("Fichier Docker Compose");
  await expect(code).toHaveValue(/8765:9000/);
  await expect(code).toHaveValue(/bonjour le monde/);
  expect(await code.inputValue()).not.toContain("••••");
  const text = await code.inputValue();
  await code.fill(text.replace("services:", "services:\n  web: ["));
  await expect(page.getByText(/^Ligne \d+/).first()).toBeVisible();
  await expect(save).toBeDisabled();
  await code.fill(text.replace("bonjour le monde", "depuis Compose"));
  await expect(page.getByText("Fichier valide.")).toBeVisible();
  await tab("Variables d'environnement").click();
  await expect(page.getByLabel("Valeur de EXTRA")).toHaveValue("depuis Compose"); // une seule configuration pour le simple et l'expert
  await save.click();
  await dlg.getByText("Avant et après, en Compose").click();
  await expect(dlg.locator(".diff .add").first()).toBeVisible();
  if (process.env.CAPTURES) await page.screenshot({ path: `${process.env.CAPTURES}/apercu.png` });
  for (const c of await dlg.locator("fieldset.ask input[type=checkbox]").all()) await c.check();
  await dlg.getByRole("button", { name: "Appliquer maintenant" }).click();
  await expect(page.getByText("Terminée", { exact: true }).first()).toBeVisible({ timeout: 40_000 });
  await page.goto("/apps");
  await page.getByRole("link", { name: "Appli de test" }).first().click();
  await page.getByRole("link", { name: "Modifier la configuration" }).click();
  await expect(page.getByText("Configuration personnalisée")).toBeVisible();
  await tab("Historique").click();
  await expect(page.getByText("Les conteneurs correspondent à ce que NEXUS affiche.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Restaurer la configuration précédente" })).toBeVisible();
  await page.getByRole("button", { name: "Réinitialiser aux paramètres d'origine" }).click();
  await expect(page.getByText("Paramètres d'origine chargés")).toBeVisible();
  await tab("Variables d'environnement").click();
  await expect(page.getByLabel("Valeur de EXTRA")).toHaveCount(0);
  await page.getByRole("button", { name: "Annuler", exact: true }).click();
  await expect(page.getByLabel("Valeur de EXTRA")).toHaveValue("depuis Compose");
  expect(errors).toEqual([]);
});

for (const [name, width, height] of [["ordinateur", 1440, 900], ["tablette", 820, 1180], ["telephone", 390, 844]] as const) test(`modifier la configuration : toutes les rubriques, ${name}, clair et sombre`, async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watch(page);
  await login(page);
  await page.goto("/apps");
  await page.getByRole("link", { name: "Appli de test" }).first().click();
  await expect(page.getByRole("link", { name: "Modifier la configuration" })).toBeVisible();
  const base = `${new URL(page.url()).pathname}/config`;
  for (const theme of ["light", "dark"] as const) {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ colorScheme: theme });
    for (const u of ["", "?tab=ports&scan=1", "?tab=networks", "?tab=volumes", "?tab=env", "?tab=startup", "?tab=resources", "?tab=security", "?tab=compose", "?tab=history"]) {
      await page.goto(base + u);
      await expect(page.locator("main h1")).toBeVisible();
      await page.waitForLoadState("networkidle");
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), `débordement ${name} ${u}`).toBeLessThanOrEqual(0);
      expect(await page.evaluate(contrast), `contraste ${name} ${theme} ${u}`).toEqual([]);
      if (process.env.CAPTURES) await page.screenshot({ path: `${process.env.CAPTURES}/${name}-${theme}-${u.replace(/\W+/g, "") || "general"}.png`, fullPage: true });
    }
  }
  expect(errors).toEqual([]);
});

test("les conteneurs externes sont en lecture seule et l'adoption demande confirmation", async ({ page }) => {
  await login(page);
  await page.goto("/containers");
  const row = page.getByRole("row", { name: /n8n/ });
  await expect(row.getByText("Non identifié")).toBeVisible();
  await expect(row.getByRole("button", { name: "Arrêter" })).toHaveCount(0);
  await row.getByRole("button", { name: "Adopter…" }).click();
  await expect(page.getByRole("dialog").getByRole("button", { name: "Adopter ce conteneur" })).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await row.getByRole("button", { name: "Journaux" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  // Adoption avec le droit de modifier, puis page de configuration du conteneur
  await row.getByRole("button", { name: "Adopter…" }).click();
  await page.getByRole("checkbox", { name: /Me laisser aussi modifier/ }).check();
  await page.getByRole("dialog").getByRole("textbox").fill("n8n");
  await page.getByRole("button", { name: "Adopter ce conteneur" }).click();
  await row.getByRole("link", { name: "Modifier" }).click();
  await expect(page.getByRole("heading", { name: "Modifier n8n", level: 1 })).toBeVisible();
  for (const n of ["Ports et accès web", "Réseaux", "Volumes et stockage", "Variables d'environnement", "Démarrage", "Ressources matérielles", "Docker Compose", "Historique"]) {
    await page.getByRole("radio", { name: n, exact: true }).click();
    await expect(page.locator("main [role=alert]"), n).toHaveCount(0);
  }
  await page.getByRole("radio", { name: "Démarrage", exact: true }).click();
  await page.getByLabel("Dossier de travail").fill("/essai");
  await page.getByRole("button", { name: "Enregistrer et appliquer" }).click();
  await expect(page.getByRole("dialog").getByText("Le conteneur est recréé").first()).toBeVisible();
  await page.keyboard.press("Escape");
});

test("utilisateurs, assistant sans IA, journal", async ({ page }) => {
  await login(page);
  await page.goto("/settings");
  await page.getByRole("button", { name: "Ajouter un utilisateur" }).click();
  const d = page.getByRole("dialog");
  await d.getByLabel(/Nom d'utilisateur/).fill("lecture");
  await d.getByLabel(/Mot de passe/).fill("court");
  await d.getByRole("button", { name: "Créer" }).click();
  await expect(page.locator(".toast, [role=status], [role=alert]").filter({ hasText: /12/ }).first()).toBeVisible();
  await d.getByLabel(/Mot de passe/).fill("Une-autre-phrase-42");
  await d.getByRole("button", { name: "Créer" }).click();
  await expect(page.getByRole("cell", { name: "lecture" })).toBeVisible();
  await page.goto("/assistant");
  await page.getByLabel("Votre question").fill("photos");
  await page.getByRole("button", { name: "Envoyer" }).click();
  await expect(page.locator(".msg.assistant")).toContainText(/IA/);
  await page.goto("/activity");
  await expect(page.getByRole("row").nth(3)).toBeVisible();
  await expect(page.locator("main")).not.toContainText("Une-autre-phrase-42");
  await page.goto("/assistant"); // la conversation est gardée, se relit et se supprime
  await page.getByRole("button", { name: "photos", exact: true }).click();
  await expect(page.locator(".msg.user")).toHaveText("photos");
  await page.getByRole("button", { name: "Supprimer la conversation photos" }).click();
  await expect(page.getByRole("button", { name: "photos", exact: true })).toHaveCount(0);
});

test("un lecteur ne voit aucune action d'installation", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel(/Nom d'utilisateur/).fill("lecture");
  await page.getByLabel(/^Mot de passe/).fill("Une-autre-phrase-42");
  await page.getByRole("button", { name: "Se connecter" }).click();
  await expect(page.getByRole("heading", { name: "Accueil", level: 1 })).toBeVisible();
  await page.goto("/apps/appli-de-test");
  await expect(page.getByRole("heading", { name: "Appli de test" })).toBeVisible();
  for (const n of ["Arrêter", "Sauvegarder maintenant", "Désinstaller et effacer les données", "Afficher les mots de passe"]) await expect(page.getByRole("button", { name: n })).toHaveCount(0);
});

test("désinstallation avec confirmation exacte", async ({ page }) => {
  await login(page);
  await page.goto("/apps/appli-de-test");
  await page.getByRole("button", { name: "Désinstaller et effacer les données" }).click();
  const d = page.getByRole("dialog"), b = d.getByRole("button", { name: "Effacer définitivement" });
  await expect(b).toBeDisabled();
  await d.getByLabel(/Pour confirmer/).fill("appli-de-test");
  await b.click();
  await expect(page.getByText("Terminée", { exact: true }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/containers");
  await expect(page.getByRole("row", { name: /homepage/ })).toBeVisible();
  await expect(page.getByRole("row", { name: /appli-de-test/ })).toHaveCount(0);
});

test("filtres combinés, favori conservé et accueil", async ({ page }) => {
  await login(page);
  await page.goto("/store");
  await expect(page.locator("a.app").first()).toBeVisible();
  const name = await page.locator("a.app h3").first().textContent();
  await page.getByRole("button", { name: `Ajouter ${name} aux favoris` }).click();
  await page.getByRole("button", { name: "Mes favoris" }).click();
  await expect(page.locator("a.app")).toHaveCount(1);
  await page.getByRole("button", { name: /^Filtres/ }).click();
  await page.getByRole("combobox", { name: "Nombre de conteneurs" }).selectOption("multi");
  await page.getByRole("combobox", { name: "Nombre de conteneurs" }).selectOption("one");
  await page.getByRole("button", { name: "Tout effacer" }).click();
  await expect.poll(() => page.locator("a.app").count()).toBeGreaterThan(1);
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Vos favoris" }).getByRole("heading", { name: name! })).toBeVisible();
});

test("simulation depuis la fiche, sans bouton d'installation", async ({ page }) => {
  await login(page);
  await page.goto("/store?state=installable");
  await page.locator("a.app").first().click();
  await page.getByRole("link", { name: "Simuler" }).click();
  await expect(page.getByRole("heading", { name: "Récapitulatif" })).toBeVisible();
  await expect(page.getByText("Simulation : NEXUS calcule", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Lancer l'installation" })).toHaveCount(0);
});

test("intégration préparée et phrase de récupération", async ({ page }) => {
  await login(page);
  await page.goto("/integrations");
  await page.getByRole("button", { name: "Homepage" }).click();
  await expect(page.getByRole("dialog").getByRole("link", { name: "Télécharger" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("img", { name: /Conteneurs groupés/ })).toBeVisible();
  await page.goto("/backups");
  await page.getByRole("button", { name: "Phrase de récupération…" }).click();
  const d = page.getByRole("dialog");
  await d.getByLabel(/^Phrase/).fill("Une-phrase-de-secours");
  await d.getByLabel(/Confirmer la phrase/).fill("Une-autre-phrase-xx");
  await expect(d.getByRole("button", { name: "Enregistrer" })).toBeDisabled();
  await d.getByLabel(/Confirmer la phrase/).fill("Une-phrase-de-secours");
  await d.getByRole("button", { name: "Enregistrer" }).click();
  await expect(page.getByText("Aucune phrase de récupération", { exact: false })).toHaveCount(0);
});

test("comparateur : ajout depuis le catalogue, différences et recherche universelle", async ({ page }) => {
  await login(page);
  await page.goto("/store?state=installable");
  for (let i = 0; i < 2; i++) await page.getByRole("button", { name: /^Comparer / }).first().click();
  await page.getByRole("link", { name: "Ouvrir le comparateur" }).click();
  await expect(page.getByRole("columnheader")).toHaveCount(3);
  const rows = await page.locator("table.cmpt tbody tr").count();
  await page.getByLabel("Afficher seulement les différences").check();
  await expect.poll(() => page.locator("table.cmpt tbody tr").count()).toBeLessThan(rows);
  await page.getByRole("button", { name: "Vider" }).click();
  await expect(page.getByText("Aucune application à comparer")).toBeVisible();
  await page.goto("/store");
  const name = await page.locator("a.app h3").first().textContent();
  await page.keyboard.press("Control+k");
  await page.keyboard.type(name!.slice(0, 4));
  await expect(page.locator(".hits a").first()).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Niveau de confiance" })).toBeVisible();
});
