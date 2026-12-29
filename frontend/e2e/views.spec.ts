import { expect, test } from "@playwright/test";
import { login, watch } from "./login";

const PAGES = ["/", "/store", "/store/import", "/store?badge=ugreen&license=open", "/ai", "/lab", "/integrations", "/apps", "/containers", "/networks", "/volumes", "/images", "/tasks", "/updates", "/backups", "/security", "/monitoring", "/assistant", "/sources", "/activity", "/settings", "/dashboard", "/categories", "/certified", "/favorites", "/compare", "/docker", "/compatibility", "/help", "/popular", "/new", "/updated"];
const SIZES = { ordinateur: [1440, 900], tablette: [820, 1180], telephone: [390, 844] } as const;

for (const [name, [width, height]] of Object.entries(SIZES)) for (const theme of ["light", "dark"] as const) for (const half of [0, 1])
  test(`toutes les pages (${half + 1}/2) : ${name}, thème ${theme}`, async ({ page }) => {
    const errors = watch(page);
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ colorScheme: theme });
    await login(page);
    for (const u of PAGES.filter((_, i) => i % 2 === half)) {
      await page.goto(u);
      await expect(page.locator("main h1")).toBeVisible();
      await page.waitForLoadState("networkidle");
      await expect(page.locator("main [role=alert]"), u).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), `débordement horizontal ${u}`).toBeLessThanOrEqual(0);
      const low = await page.evaluate(contrast);
      expect(low, `contraste ${u}`).toEqual([]);
    }
    expect(errors).toEqual([]);
  });

test("téléphone : le menu s'ouvre, navigue et se referme", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await login(page);
  await page.getByRole("button", { name: "Ouvrir le menu" }).click();
  await page.getByRole("link", { name: "Réseau", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Réseau", level: 1 })).toBeVisible();
  await expect(page.getByRole("button", { name: "Ouvrir le menu" })).toHaveAttribute("aria-expanded", "false");
});

test("clavier : lien d'évitement, focus visible, onglets et fenêtre", async ({ page }) => {
  await login(page);
  await page.goto("/store/import");
  await expect(page.locator("main h1")).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Aller au contenu" })).toBeFocused();
  const outline = await page.evaluate(() => getComputedStyle(document.activeElement!).outlineStyle);
  expect(outline).not.toBe("none");
  await page.keyboard.press("Enter");
  await page.getByRole("radio", { name: "Docker Compose" }).focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("radio", { name: "Image Docker" })).toHaveAttribute("aria-checked", "true");
  await page.goto("/settings");
  await page.getByRole("button", { name: "Ajouter un utilisateur" }).press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  for (let i = 0; i < 12; i++) await page.keyboard.press("Tab");
  expect(await page.evaluate(() => !!document.activeElement?.closest("dialog") || document.activeElement === document.body)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("langue anglaise et thème conservés après rechargement", async ({ page }) => {
  await login(page);
  await page.goto("/settings");
  await page.getByRole("radio", { name: "English" }).click();
  await page.getByRole("radio", { name: "Dark" }).click();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Settings", level: 1 })).toBeVisible();
  expect(await page.evaluate(() => [document.documentElement.dataset.theme, document.documentElement.lang])).toEqual(["dark", "en"]);
});

test("chaque couleur d'accent garde un contraste suffisant, en clair et en sombre", async ({ page }) => {
  await login(page);
  for (const theme of ["light", "dark"]) for (const accent of ["bleu", "violet", "framboise", "cuivre", "foret"]) {
    await page.evaluate(([a, b]) => { localStorage.setItem("nexus.accent", a); localStorage.setItem("nexus.theme", b); }, [accent, theme]);
    for (const u of ["/", "/store", "/assistant"]) { await page.goto(u); await expect(page.locator("main h1")).toBeAttached(); await page.waitForLoadState("networkidle"); expect(await page.evaluate(contrast), `${accent} ${theme} ${u}`).toEqual([]); }
  }
});

/** Textes dont le contraste est inférieur au seuil WCAG AA. */
function contrast() {
  const rgb = (c: string) => { const x = document.createElement("canvas").getContext("2d")!; x.fillStyle = c; x.fillRect(0, 0, 1, 1); return [...x.getImageData(0, 0, 1, 1).data]; };
  const lum = (c: number[]) => { const [r, g, b] = c.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const bg = (e: Element | null): number[] => { const layers: number[][] = []; for (; e; e = e.parentElement) { const c = rgb(getComputedStyle(e).backgroundColor); if (c[3]) layers.push(c); if (c[3] === 255) break; } let out = [255, 255, 255]; for (const l of layers.reverse()) out = out.map((v, i) => v + (l[i] - v) * (l[3] / 255)); return out; };
  const bad = new Set<string>();
  for (const e of document.querySelectorAll("body *")) {
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent!.trim()) || !(e as HTMLElement).offsetParent) continue;
    const s = getComputedStyle(e); if (s.visibility === "hidden" || e.closest(":disabled,.skip")) continue;
    const a = lum(rgb(s.color)), b = lum(bg(e)), r = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05), size = parseFloat(s.fontSize);
    if (r < (size >= 24 || (size >= 18.6 && Number(s.fontWeight) >= 700) ? 3 : 4.5)) bad.add(`${e.tagName}.${e.className} « ${e.textContent!.slice(0, 30)} » ${r.toFixed(2)}`);
  }
  return [...bad].slice(0, 8);
}
