// Extrait les textes de l'interface : appels t("…") et tables de libellés.
import fs from "node:fs";
export function keys(root = "src") {
  const s = new Set();
  const files = [...fs.readdirSync(root).filter((x) => /\.tsx?$/.test(x)).map((x) => `${root}/${x}`), ...fs.readdirSync(`${root}/pages`).map((x) => `${root}/pages/${x}`)];
  const str = /"((?:[^"\\]|\\.)*)"/g;
  for (const f of files) {
    const c = fs.readFileSync(f, "utf8");
    for (const m of c.matchAll(/\bt\([^()"]*"((?:[^"\\]|\\.)*)"(?:\s*:\s*"((?:[^"\\]|\\.)*)")?/g)) s.add(JSON.parse(`"${m[1]}"`));
    for (const m of c.matchAll(/const (?:RISK|STATE|RUN|KIND|KINDS|GRANT|NAMES|GR|ideas|MENU|SHELF|LEVEL|CONF|MODES|GPU|MAINT|SECTIONS|INTERNET|LADDER|STAGES|ACCENT|GROUP|STEPS|ROWS)\b[^=]*= ([\s\S]*?)[}\]](?: as const)?;\n/g))
      for (const x of m[1].matchAll(str)) if (!/^[a-z_:/@-]*$/.test(x[1]) && !/^\S+=\S+$/.test(x[1])) s.add(x[1]);
  }
  return [...s];
}
