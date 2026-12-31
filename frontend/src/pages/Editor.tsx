import { useMemo, useRef, type ReactNode } from "react";
import { t } from "../prefs";

/** Colore une ligne YAML. Le texte est rendu tel quel par React : rien n'est interprété. */
function paint(line: string): ReactNode {
  const c = line.match(/^(.*?)(\s*#.*|)$/)!, hash = /(^|\s)#/.test(line) && !/["'][^"']*#[^"']*["']/.test(line), body = hash ? c[1] : line;
  const m = body.match(/^(\s*(?:- )?)([\w./@${}"'-][^:]*?)(:)(\s.*|)$/) ?? body.match(/^(\s*- )()()(.*)$/);
  const val = (v: string) => v.split(/(\$\{[^}]*\})/).map((x, i) => i % 2 ? <i key={i} className="y-var">{x}</i> : <span key={i} className={/^\s*(-?\d[\d.]*|true|false|null)\s*$/.test(x) ? "y-num" : "y-str"}>{x}</span>);
  return <>{m ? <>{m[1]}<b className="y-key">{m[2]}</b>{m[3]}{val(m[4])}</> : val(body)}{hash && <i className="y-com">{c[2]}</i>}</>;
}

/** Éditeur de texte avec numéros de ligne et couleurs, sans bibliothèque : une zone de saisie posée sur le texte coloré. */
export function CodeEditor({ value, onChange, bad, label, readOnly }: { value: string; onChange: (v: string) => void; bad: Map<number, string>; label: string; readOnly?: boolean }) {
  const ref = useRef<HTMLTextAreaElement>(null), lines = value.split("\n"), wide = useMemo(() => Math.max(40, ...lines.map((l) => l.length)) + 2, [value]);
  return <div className="code"><div className="code-in" style={{ width: `calc(${wide}ch + 4.4em)` }}>
    <pre aria-hidden>{lines.map((l, i) => <div key={i} className={bad.has(i + 1) ? "bad" : ""} title={bad.get(i + 1)}>{l ? paint(l) : " "}</div>)}</pre>
    <textarea ref={ref} aria-label={label} value={value} rows={lines.length} readOnly={readOnly} spellCheck={false} autoCapitalize="off" autoCorrect="off" wrap="off" onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        const a = e.currentTarget, s = a.selectionStart;
        if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {  // garde l'alignement, essentiel en YAML
          const pad = value.slice(value.lastIndexOf("\n", s - 1) + 1, s).match(/^\s*/)![0];
          if (pad) { e.preventDefault(); onChange(value.slice(0, s) + "\n" + pad + value.slice(a.selectionEnd)); requestAnimationFrame(() => ref.current?.setSelectionRange(s + 1 + pad.length, s + 1 + pad.length)); }
        }
      }} /></div></div>;
}

/** Différences ligne à ligne : plus longue suite commune, entre le début et la fin identiques. */
export function diff(a: string, b: string): { k: " " | "-" | "+"; x: string }[] {
  const A = a.split("\n"), B = b.split("\n");
  let p = 0, q = 0;
  while (p < A.length && p < B.length && A[p] === B[p]) p++;
  while (q < A.length - p && q < B.length - p && A[A.length - 1 - q] === B[B.length - 1 - q]) q++;
  const x = A.slice(p, A.length - q), y = B.slice(p, B.length - q), L = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--) L[i][j] = x[i] === y[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const out: { k: " " | "-" | "+"; x: string }[] = A.slice(0, p).map((l) => ({ k: " ", x: l }));
  let i = 0, j = 0;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) { out.push({ k: " ", x: x[i++] }); j++; }
    else if (j >= y.length || (i < x.length && L[i + 1][j] >= L[i][j + 1])) out.push({ k: "-", x: x[i++] });
    else out.push({ k: "+", x: y[j++] });
  }
  return [...out, ...A.slice(A.length - q).map((l) => ({ k: " " as const, x: l }))];
}

export function Diff({ a, b }: { a: string; b: string }) {
  const l = diff(a, b), keep = new Set<number>();
  l.forEach((x, i) => { if (x.k !== " ") for (let k = i - 2; k <= i + 2; k++) keep.add(k); });
  if (!keep.size) return <p className="empty">{t("Aucune différence.")}</p>;
  return <pre className="block diff" tabIndex={0} aria-label={t("Différences entre l'ancienne et la nouvelle configuration")}>{l.map((x, i) => keep.has(i) ? <div key={i} className={x.k === "+" ? "add" : x.k === "-" ? "del" : ""}>{x.k} {x.x}</div> : keep.has(i - 1) ? <div key={i} className="skip">…</div> : null)}</pre>;
}

/** Lit un fichier .env. Les guillemets sont retirés, les commentaires ignorés. */
export function readEnv(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const l of text.split(/\r?\n/)) {
    const m = l.match(/^\s*(?:export\s+)?([A-Za-z_][\w.-]*)\s*=\s*(.*?)\s*$/);
    if (!m) continue;
    const q = m[2].match(/^"((?:[^"\\]|\\.)*)"|^'([^']*)'/);
    out[m[1]] = q ? (q[2] ?? q[1].replace(/\\n/g, "\n").replace(/\\(["\\$])/g, "$1")) : m[2].replace(/\s+#.*$/, "");
  }
  return out;
}

/** Mot de passe fabriqué par le navigateur, sans caractère ambigu. */
export function password(n = 24): string {
  const abc = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789", out: string[] = [];
  while (out.length < n) for (const b of crypto.getRandomValues(new Uint8Array(n))) if (b < 256 - (256 % abc.length) && out.length < n) out.push(abc[b % abc.length]);
  return out.join("");
}
