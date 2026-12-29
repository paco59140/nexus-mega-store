import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../src/App";
import { events, setCsrf } from "../src/api";
import { Answer } from "../src/pages/Assistant";
import { bytes, getCompare, setAccent, setCompare, setDensity, setLang, setTheme } from "../src/prefs";
import { Cmp, Confirm, Diagnosis, Ext, Fav, Stages, trust } from "../src/ui";

type H = (url: string, init: RequestInit) => unknown;
const calls: { url: string; init: RequestInit }[] = [];
function server(h: H) {
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    const r = h(url, init);
    return r instanceof Response ? r : new Response(JSON.stringify(r ?? {}), { headers: { "content-type": "application/json" } });
  });
}
beforeEach(() => { calls.length = 0; vi.stubGlobal("scrollTo", () => {}); HTMLDialogElement.prototype.showModal ??= function () { this.open = true; }; HTMLDialogElement.prototype.close ??= function () { this.open = false; }; setLang("fr"); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const down = () => new Response('{"detail":"hors sujet"}', { status: 503 });
const user = { id: 1, username: "chef", role: "admin", csrf: "jeton", totp: false };
const show = (path = "/") => render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);

test("premier démarrage : le code d'installation est demandé et les mots de passe comparés", async () => {
  server((u) => (u.endsWith("/auth/state") ? { setup_required: true, user: null } : {}));
  show();
  await screen.findByRole("heading", { name: "Créer l'administrateur" });
  for (const [l, v] of [[/Code d'installation/, "abc"], [/Nom d'utilisateur/, "chef"], [/^Mot de passe/, "motdepasse-un"], [/Confirmer/, "motdepasse-deux"]] as const) fireEvent.change(screen.getByLabelText(l), { target: { value: v } });
  fireEvent.click(screen.getByRole("button", { name: "Créer le compte" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", expect.stringContaining("différents"));
  expect(calls.filter((c) => c.init.method === "POST")).toHaveLength(0);
});

test("connexion refusée : le message du serveur est affiché", async () => {
  server((u) => (u.endsWith("/auth/state") ? { setup_required: false, user: null } : new Response('{"detail":"identifiants incorrects"}', { status: 401 })));
  show();
  fireEvent.change(await screen.findByLabelText(/Nom d'utilisateur/), { target: { value: "x" } });
  fireEvent.change(screen.getByLabelText(/Mot de passe/), { target: { value: "y" } });
  fireEvent.click(screen.getByRole("button", { name: "Se connecter" }));
  expect((await screen.findByRole("alert")).textContent).toContain("identifiants incorrects");
});

test("les 22 entrées du menu existent, en français et en anglais", async () => {
  server((u) => (u.endsWith("/auth/state") ? { setup_required: false, user } : new Response('{"detail":"hors sujet"}', { status: 503 })));
  show("/adresse-inconnue");
  const nav = await screen.findByRole("navigation", { name: "Menu principal" });
  const names = () => [...nav.ownerDocument.querySelectorAll("aside nav a")].map((a) => a.textContent);
expect(names()).toEqual(["Accueil", "Catalogue", "Catégories", "Populaires", "Nouveautés", "Récemment mises à jour", "Applications certifiées", "Favoris", "Comparateur", "Tableau de bord", "Applications installées", "Centre Docker", "Mises à jour", "Sauvegardes", "Assistant IA", "Laboratoire", "Sécurité", "Réseau", "Activité", "Sources", "Paramètres", "Aide"]);
  expect(screen.getByText("Page introuvable")).toBeTruthy();
  expect(nav.ownerDocument.querySelector("aside footer")!.textContent).toContain("NEXUS MEGA STORE V1.2.0UNIVERSAL EXPRESS EDITION.");
  setLang("en");
  await waitFor(() => expect(names()[10]).toBe("Installed apps"));
});

test("panne de l'API : une erreur visible et un bouton pour réessayer", async () => {
  server((u) => (u.endsWith("/auth/state") ? { setup_required: false, user } : new Response('{"detail":"docker-agent injoignable"}', { status: 503 })));
  show("/containers");
  expect((await screen.findByRole("alert")).textContent).toContain("docker-agent injoignable");
  expect(screen.getByRole("button", { name: "Réessayer" })).toBeTruthy();
});

test("une action destructrice exige la saisie exacte", async () => {
  const run = vi.fn(async () => {});
  render(<Confirm title="Effacer" word="web" action="Effacer définitivement" onClose={() => {}} run={run}>x</Confirm>);
  const b = screen.getByRole("button", { name: "Effacer définitivement", hidden: true }) as HTMLButtonElement;
  expect(b.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText(/Pour confirmer/), { target: { value: "web" } });
  expect(b.disabled).toBe(false);
  fireEvent.click(b);
  await waitFor(() => expect(run).toHaveBeenCalled());
});

test("la réponse de l'IA n'est jamais interprétée comme du HTML", () => {
  const { container } = render(<MemoryRouter><Answer m={{ role: "assistant", content: "<img src=x onerror=alert(1)> [n8n] [inconnu]\n```yaml\nservices:\n  a: {}\n```", apps: [{ id: "n8n", name: "n8n" }] }} /></MemoryRouter>);
  expect(container.querySelector("img")).toBeNull();
  expect([...container.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual(["/store/n8n"]);
  expect(screen.getByRole("button", { name: "Contrôler ce fichier avant installation" })).toBeTruthy();
});

test("un lien javascript: d'un catalogue n'est pas cliquable", () => {
  const { container } = render(<><Ext href="javascript:alert(1)">a</Ext><Ext href="https://exemple.fr">b</Ext></>);
  expect(container.querySelectorAll("a")).toHaveLength(1);
});

test("le jeton CSRF accompagne les écritures et le flux est découpé correctement", async () => {
  setCsrf("jeton");
  server(() => new Response('event: text\ndata: {"a":1}\n\nevent: text\ndata: {"a":2}\n\n'));
  const got = [];
  for await (const e of events("/ai/chat", {})) got.push(e.a);
  expect(got).toEqual([1, 2]);
  expect((calls[0].init.headers as Record<string, string>)["X-CSRF-Token"]).toBe("jeton");
});

test("thème et formats", () => {
  setTheme("dark"); expect(document.documentElement.dataset.theme).toBe("dark");
  setTheme("light"); expect(document.documentElement.dataset.theme).toBe("light");
  expect(bytes(1536).replace(/\s/g, " ")).toBe("2 Ko"); expect(bytes(null)).toBe("–");
});

test("un échec est expliqué avec des corrections, sans bouton qui les applique", () => {
  render(<Diagnosis d={{ code: "port", title: "Port déjà occupé", why: "Un autre programme l'utilise.", fixes: ["Choisissez un autre port."], proof: "address already in use" }} />);
  expect(screen.getByText("Choisissez un autre port.")).toBeTruthy();
  expect(screen.queryAllByRole("button")).toHaveLength(0);
});

test("favori refusé par le serveur : l'étoile revient à son état réel", async () => {
  server(() => new Response('{"detail":"non"}', { status: 500 }));
  render(<Fav id="memos" name="Memos" on={false} />);
  const b = screen.getByRole("button", { name: "Ajouter Memos aux favoris" });
  fireEvent.click(b);
  await waitFor(() => expect(calls).toHaveLength(1));
  await waitFor(() => expect(b.getAttribute("aria-pressed")).toBe("false"));
});

test("sécurité : une analyse sans paquet lu n'est jamais présentée comme sans vulnérabilité", async () => {
  const d = { alerts: [], scanner: true, images: ["a:1", "b:1", "c:1"], grants: [], bind_roots: [], external: [], cookie_secure: false, vault: { ok: true, recovery: false }, broken: [], scans: [{ image: "a:1", at: 1, counts: {}, confidence: "none", db_updated: "" }, { image: "b:1", at: 1, counts: {}, confidence: "good", db_updated: "2026-12-28T00:00:00Z", fixable: 0 }] };
  server((u) => (u.endsWith("/auth/state") ? { setup_required: false, user } : u.endsWith("/security") ? d : down()));
  show("/security");
  expect((await screen.findByText(/aucun paquet reconnu/)).closest("tr")!.textContent).toContain("a:1");
  expect(screen.getByText(/aucune connue de cette base/).closest("tr")!.textContent).toContain("b:1");
  expect(screen.getByText(/Pas encore analysée/).closest("tr")!.textContent).toContain("c:1");
});

test("inventaire : ports et origine tels que le serveur les donne", async () => {
  const inv = { missing: [], containers: [{ name: "nexus-web-web", image: "a:1", origin: "managed", networks: { r: "10.0.0.2" }, ports: ["8080:80/tcp"] }, { name: "autre", image: "b:1", origin: "external", networks: {}, ports: [] }] };
  server((u) => (u.endsWith("/auth/state") ? { setup_required: false, user } : u.endsWith("/inventory") ? inv : u.endsWith("/integrations") ? [] : down()));
  show("/integrations");
  const tr = (await screen.findByText("nexus-web-web")).closest("tr")!;
  expect(tr.textContent).toContain("8080:80/tcp");
  expect(tr.textContent).toContain("Géré par NEXUS");
  expect(screen.getByText("autre").closest("tr")!.textContent).toContain("Externe");
});

test("échelle de confiance : seul un essai réel dépasse « installable selon l'analyse »", () => {
  expect(trust({ state: "discovered", badges: [] })).toBe(1);
  expect(trust({ state: "incomplete", badges: [] })).toBe(2);
  expect(trust({ state: "compatible", badges: ["ugreen", "open-source"] })).toBe(3);
  expect(trust({ state: "tested", badges: [], lab: 4 })).toBe(4);
  expect(trust({ state: "valid", badges: [], lab: [{ status: "échec", level: 7 }] })).toBe(3);
  expect(trust({ state: "verified", badges: [], lab: 6 })).toBe(5);
  expect(trust({ state: "verified", badges: [{ id: "ugreen-verified" }], lab: 8 })).toBe(6);
});

test("couleur, densité et comparateur sont gardés dans le navigateur", () => {
  setAccent("violet"); setDensity("compact");
  expect(document.documentElement.dataset.accent).toBe("violet"); expect(document.documentElement.dataset.density).toBe("compact");
  setAccent("petrole"); setDensity("comfortable");
  setCompare(["a", "b", "c", "d"]);
  render(<Cmp id="e" name="E" />);
  fireEvent.click(screen.getByRole("button", { name: "Comparer E" }));
  expect(getCompare()).toEqual(["a", "b", "c", "d"]);
  setCompare([]);
});

test("installation : les étapes suivent l'état du serveur, sans pourcentage", () => {
  const { container, rerender } = render(<Stages task={{ step: 3, steps: 8, status: "running" }} />);
  expect(screen.getByText("Téléchargement").getAttribute("aria-current")).toBe("step");
  expect(container.textContent).not.toContain("%");
  rerender(<Stages task={{ step: 6, steps: 8, status: "failed" }} />);
  expect(screen.getByText("Installation échouée")).toBeTruthy();
  expect(screen.getByText("Démarrage").className).toBe("bad");
});

test("assistant d'installation : rien ne part sans plan valide ni accord explicite", async () => {
  const m = { name: "Web", variables: [], services: [], architectures: [], missing: [] };
  const app = { id: "web", name: "Web", state: "valid", badges: [], lab: [], description: "Essai", templates: [{ id: 7, manifest: m, risk: { level: "low", findings: [], grants: [] } }] };
  const plan = { ok: true, instance: "web", name: "Web", fingerprint: "f", checks: [{ level: "ok", text: "tout va bien", code: "ports" }], ports: [], mounts: [], images: [], services: [{ service: "web" }], volumes: [], notes: [], network: { name: "nexus-web", subnet: "10.0.0.0/24" }, net: { flows: [], egress: [] }, risk: { level: "low", grants: [] }, url: "", estimate_memory: 1 };
  server((u) => (u.endsWith("/auth/state") ? { setup_required: false, user } : u.endsWith("/catalog/apps/web") ? app : u.endsWith("/installs/plan") ? plan : u.endsWith("/installs") ? { task: "t1" } : down()));
  show("/store/web/install/7");
  const go = await screen.findByRole("button", { name: "Continuer" }) as HTMLButtonElement;
  await waitFor(() => expect(go.disabled).toBe(false));
  fireEvent.click(go);
  await screen.findByRole("heading", { name: "Récapitulatif" });
  fireEvent.click(screen.getByRole("button", { name: "Continuer" }));
  const run = await screen.findByRole("button", { name: "Lancer l'installation" }) as HTMLButtonElement;
  expect(run.disabled).toBe(true);
  expect(calls.some((c) => c.url.endsWith("/installs"))).toBe(false);
  fireEvent.click(screen.getByLabelText(/J'ai relu/));
  fireEvent.click(run);
  await waitFor(() => expect(JSON.parse(String(calls.find((c) => c.url.endsWith("/installs"))!.init.body)).fingerprint).toBe("f"));
});
