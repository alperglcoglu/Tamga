"""Line-oriented C header scanning: object-like ``#define`` macros, banners and integer values.

Layer: sources/registers. This is deliberately **not** a C parser. It recognizes:

* object-like macros ``#define NAME value /* comment */`` (backslash continuations joined, the
  1-based start and end line kept for provenance);
* function-like macros (``#define F(x) ...``), reported as such so callers can list them as
  unrecognized;
* banner comments (a block comment whose only text line names a section, as in generated vendor
  headers);
* integer values made of literals (``0x1F``, ``12U``, ``0x3UL``), casts to integer types,
  previously defined integer macros and the operators ``<< >> | & + - * ~`` and parentheses.

Anything else is left for the caller to report as unrecognized content.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from dataclasses import dataclass

_DEFINE = re.compile(r"^\s*#\s*define\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P<fn>\()?(?P<rest>.*)$")
_BLOCK_COMMENT = re.compile(r"/\*(.*?)\*/", re.S)
_LINE_COMMENT = re.compile(r"//(.*)$")
_INT_SUFFIX = re.compile(r"\b(0[xX][0-9A-Fa-f]+|\d+)(?:[uU](?:ll|LL|l|L)?|(?:ll|LL|l|L)[uU]?)\b")
_CAST = re.compile(
    r"\(\s*(?:const\s+)?(?:volatile\s+)?(?:u?int(?:8|16|32|64)_t|unsigned(?:\s+(?:long\s+long|long|int|short|char))?"
    r"|signed(?:\s+(?:long|int|short|char))?|long\s+long|long|int|short|char)\s*\)"
)
_IDENT = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_BANNER_RULE = re.compile(r"^[\s=\-*#]*$")


@dataclass(frozen=True)
class Macro:
    """One ``#define``: name, raw value text, trailing comment and 1-based line span."""

    name: str
    value: str
    comment: str
    line: int
    end_line: int
    function_like: bool = False


@dataclass(frozen=True)
class Banner:
    """A banner comment naming a section of the header."""

    title: str
    line: int


def _logical_lines(text: str) -> list[tuple[int, int, str]]:
    """Join backslash continuations; return (first line, last line, text)."""
    out: list[tuple[int, int, str]] = []
    raw = text.splitlines()
    i = 0
    while i < len(raw):
        start = i
        line = raw[i]
        while line.endswith("\\") and i + 1 < len(raw):
            i += 1
            line = line[:-1] + " " + raw[i]
        out.append((start + 1, i + 1, line))
        i += 1
    return out


def scan_macros(text: str) -> list[Macro]:
    """All ``#define`` macros of ``text`` in order."""
    macros: list[Macro] = []
    for first, last, line in _logical_lines(text):
        m = _DEFINE.match(line)
        if m is None:
            continue
        rest = m.group("rest")
        if m.group("fn") is not None:
            close = rest.find(")")
            rest = rest[close + 1 :] if close >= 0 else ""
        comments = [c.strip(" *!<") for c in _BLOCK_COMMENT.findall(rest)]
        rest = _BLOCK_COMMENT.sub(" ", rest)
        lc = _LINE_COMMENT.search(rest)
        if lc is not None:
            comments.append(lc.group(1).strip(" /*!<"))
            rest = rest[: lc.start()]
        macros.append(
            Macro(
                name=m.group("name"),
                value=rest.strip(),
                comment=" ".join(c for c in comments if c).strip(),
                line=first,
                end_line=last,
                function_like=m.group("fn") is not None,
            )
        )
    return macros


def scan_banners(text: str) -> list[Banner]:
    """Block comments whose only non-rule text line is a title (e.g. a section name)."""
    banners: list[Banner] = []
    for m in _BLOCK_COMMENT.finditer(text):
        body = m.group(1).splitlines()
        content = [(i, ln.strip()) for i, ln in enumerate(body) if not _BANNER_RULE.match(ln)]
        rules = [ln for ln in body if _BANNER_RULE.match(ln) and set(ln.strip()) & set("=-*")]
        if len(content) == 1 and rules:
            offset, title = content[0]
            line = text.count("\n", 0, m.start()) + 1 + offset
            banners.append(Banner(title=title, line=line))
    return banners


_ALLOWED_BINOPS = (ast.LShift, ast.RShift, ast.BitOr, ast.BitAnd, ast.BitXor, ast.Add, ast.Sub, ast.Mult)


def _binop(op: ast.operator, left: int, right: int) -> int:
    if isinstance(op, ast.LShift | ast.RShift) and not 0 <= right <= 128:
        raise ValueError("shift out of range")
    if isinstance(op, ast.LShift):
        return left << right
    if isinstance(op, ast.RShift):
        return left >> right
    if isinstance(op, ast.BitOr):
        return left | right
    if isinstance(op, ast.BitAnd):
        return left & right
    if isinstance(op, ast.BitXor):
        return left ^ right
    if isinstance(op, ast.Add):
        return left + right
    if isinstance(op, ast.Sub):
        return left - right
    return left * right


def _eval(node: ast.AST) -> int:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, _ALLOWED_BINOPS):
        return _binop(node.op, _eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Invert | ast.USub | ast.UAdd):
        v = _eval(node.operand)
        return ~v if isinstance(node.op, ast.Invert) else (-v if isinstance(node.op, ast.USub) else v)
    raise ValueError("unsupported expression")


def eval_int(expr: str, known: Mapping[str, int] | None = None) -> int | None:
    """Evaluate an integer macro value; ``None`` when it is not a plain integer expression."""
    text = _CAST.sub(" ", expr)
    text = _INT_SUFFIX.sub(r"\1", text)
    names = set(_IDENT.findall(text))  # hex literals never match: no word boundary after their 0
    known = known or {}
    for name in sorted(names, key=len, reverse=True):
        if name not in known:
            return None
        text = re.sub(rf"\b{name}\b", f"({known[name]})", text)
    text = text.strip()
    if not text:
        return None
    try:
        return _eval(ast.parse(text, mode="eval"))
    except (SyntaxError, ValueError, RecursionError):
        return None
