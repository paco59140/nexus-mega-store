"""Interpolation de variables, sémantique de Docker Compose."""
import re
from collections.abc import Callable, Iterator

_VAR = re.compile(r"\$(?:(?P<esc>\$)|(?P<plain>[A-Za-z_][A-Za-z0-9_]*)|\{(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P<op>:?[-?+])?)")


class InterpError(ValueError):
    pass


def _close(s: str, i: int) -> int:
    depth = 1
    while i < len(s):
        if s.startswith("${", i):
            depth += 1
            i += 1
        elif s[i] == "}":
            depth -= 1
            if not depth:
                return i
        i += 1
    raise InterpError("accolade non fermée dans une variable")


def _parse(s: str) -> Iterator[tuple[str, str, str, str]]:
    """Produit (littéral, nom, opérateur, argument) ; nom vide pour un littéral."""
    i = 0
    while (m := _VAR.search(s, i)):
        if m.start() > i:
            yield s[i:m.start()], "", "", ""
        if m["esc"]:
            yield "$", "", "", ""
            i = m.end()
        elif m["plain"]:
            yield "", m["plain"], "", ""
            i = m.end()
        else:
            end = _close(s, m.end())
            arg = s[m.end():end]
            if arg and not m["op"]:
                raise InterpError(f"substitution non prise en charge : ${{{m['name']}{arg}}}")
            yield "", m["name"], m["op"] or "", arg
            i = end + 1
    if i < len(s):
        yield s[i:], "", "", ""


def substitute(s: str, get: Callable[[str], str | None], _depth: int = 0) -> str:
    if "$" not in s:
        return s
    if _depth > 8:
        raise InterpError("variables imbriquées trop profondément")
    out = []
    for lit, name, op, arg in _parse(s):
        if not name:
            out.append(lit)
            continue
        v = get(name)
        colon = op.startswith(":")
        absent = v is None or (colon and v == "")
        if op.endswith("-") and absent:
            v = substitute(arg, get, _depth + 1)
        elif op.endswith("+"):
            v = "" if absent else substitute(arg, get, _depth + 1)
        elif op.endswith("?") and absent:
            raise InterpError(f"variable obligatoire absente : {name}")
        out.append(v or "")
    return "".join(out)


def references(s: str) -> list[tuple[str, str | None, bool]]:
    """Variables citées : (nom, valeur par défaut ou None, obligatoire)."""
    out = []
    if "$" not in s:
        return out
    for _, name, op, arg in _parse(s):
        if name:
            out.append((name, arg if op.endswith("-") else None, op.endswith("?")))
            if arg and not op.endswith("?"):
                out += references(arg)
    return out


def rename(s: str, fn: Callable[[str], str | None]) -> str:
    """Remplace ${X} par le texte fourni par fn (None : inchangé). Utilisé par les adaptateurs."""
    if "$" not in s:
        return s
    out = []
    for lit, name, op, arg in _parse(s):
        if not name:
            out.append("$$" if lit == "$" else lit)
            continue
        r = fn(name)
        out.append(r if r is not None else f"${{{name}{op}{rename(arg, fn) if arg else ''}}}")
    return "".join(out)
