import { expect, test } from "vitest";
import en from "../src/en.json";
// @ts-expect-error module JavaScript sans types
import { keys } from "./keys.mjs";

const all: string[] = keys("src");
test("chaque texte de l'interface a une traduction anglaise", () => {
  expect(all.length).toBeGreaterThan(500);
  expect(all.filter((k) => !(k in en))).toEqual([]);
});
test("aucune traduction orpheline", () => expect(Object.keys(en).filter((k) => !all.includes(k))).toEqual([]));
test("les paramètres sont conservés", () => {
  for (const [k, v] of Object.entries(en)) expect([...v.matchAll(/\{\w+\}/g)].map(String).sort(), k).toEqual([...k.matchAll(/\{\w+\}/g)].map(String).sort());
});
