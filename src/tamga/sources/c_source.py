"""Vendor reference code (``c_source``): recognition and the register width rule, fail-closed.

Layer: sources. A vendor driver ``.c`` file yields no registers and is not searched. One fact is
read from it: the rule that picks a register's data width from its address, written as

.. code-block:: c

    if ((RegAddr >= 0x1000) && (RegAddr <= 0x3014))   /* inside: wide access   */
        ...ReadWrite32B(...)  or  *(volatile uint32_t *)...
    else                                                /* outside: narrow access */
        ...ReadWrite16B(...)  or  *(volatile uint16_t *)...

The extractor is **fail-closed**: every range test on the address variable must have exactly this
shape (closed range, wide access in the ``if`` branch, narrow access in the ``else`` branch), all
occurrences must agree on the bounds and widths, and the rule must appear in at least one function
whose name contains ``Read`` and one containing ``Write``. Any other ``if`` on the address variable
whose branch performs a sized access (``ReadWriteNB`` / ``uintN_t``) but lacks this shape stops the
extraction; range tests guarding something else (e.g. an address limit) are ignored. Anything else (a different library
version, changed code, a half-matching test) yields no rule and a reason; nothing is derived from a
partial match.

TODO(verify): the shape was taken from a single vendor file (ad5940lib ``ad5940.c``); other vendors
write the rule differently and are reported as "not recognized", never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_RANGE_IF = re.compile(
    r"\bif\s*\(\s*\(*\s*(?P<var>[A-Za-z_]\w*)\s*>=\s*(?P<low>0[xX][0-9A-Fa-f]+|\d+)\s*\)*\s*&&\s*\(*\s*"
    r"(?P=var)\s*<=\s*(?P<high>0[xX][0-9A-Fa-f]+|\d+)\s*\)*\s*\)"
)
_ANY_RANGE_TEST = re.compile(r"\b(?P<var>[A-Za-z_]\w*)\s*(?:>=|<=|<|>)\s*(?:0[xX][0-9A-Fa-f]+|\d+)")
_WIDE = re.compile(r"ReadWrite(?P<bits>\d+)B\s*\(|\buint(?P<bits2>\d+)_t\b")
_ELSE = re.compile(r"^\s*(?:\}\s*)?else\b(?!\s+if)")
_FUNC = re.compile(r"^(?:static\s+|inline\s+|extern\s+)*[A-Za-z_][\w\s\*]*?\b(?P<name>[A-Za-z_]\w*)\s*\([^;]*$")
_C_FUNC_DEF = re.compile(r"^[A-Za-z_][\w\s\*]*\b[A-Za-z_]\w*\s*\([^;]*\)\s*(?:\{.*)?$", re.M)
_BRANCH_LINES = 4


@dataclass(frozen=True)
class WidthRule:
    """``low <= var <= high`` → ``inside_bits``; otherwise ``outside_bits`` (open-ended in the code)."""

    variable: str
    low: int
    high: int
    inside_bits: int
    outside_bits: int
    lines: tuple[int, ...]
    """1-based lines of every range test that states the rule."""
    functions: tuple[str, ...]


@dataclass(frozen=True)
class WidthRuleResult:
    """Either a rule or the reason none was derived."""

    rule: WidthRule | None
    reason: str | None = None
    occurrences: list[int] = field(default_factory=list)


def _strip_comments(lines: list[str]) -> list[str]:
    out: list[str] = []
    in_block = False
    for line in lines:
        text = ""
        i = 0
        while i < len(line):
            if in_block:
                end = line.find("*/", i)
                if end < 0:
                    i = len(line)
                    continue
                in_block, i = False, end + 2
                continue
            if line.startswith("/*", i):
                in_block, i = True, i + 2
                continue
            if line.startswith("//", i):
                break
            text += line[i]
            i += 1
        out.append(text)
    return out


def recognize_c_source(path: Path) -> float:
    """Score for a C implementation file: function definitions with bodies, not a header of macros."""
    if path.suffix.lower() not in (".c", ".cc", ".cpp"):
        return 0.0
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0.0
    defs = len(_C_FUNC_DEF.findall(text))
    if defs >= 3 and "{" in text:
        return 0.85
    return 0.4 if defs else 0.0


def _bits(text: str) -> int | None:
    m = _WIDE.search(text)
    if m is None:
        return None
    return int(m.group("bits") or m.group("bits2"))


def _function_at(lines: list[str], index: int) -> str | None:
    for j in range(index, -1, -1):
        m = _FUNC.match(lines[j])
        if m is not None and not lines[j].startswith((" ", "\t")):
            return m.group("name")
    return None


def extract_width_rule(path: Path) -> WidthRuleResult:
    """Read the address → width rule from vendor code (see module docstring); fail-closed."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return WidthRuleResult(None, f"cannot read {path.name}: {exc}")
    lines = _strip_comments(raw)
    found: list[tuple[int, str, int, int, int, int, str | None]] = []
    for i, line in enumerate(lines):
        m = _RANGE_IF.search(line)
        if m is None:
            continue
        var, low, high = m.group("var"), int(m.group("low"), 0), int(m.group("high"), 0)
        rest = line[m.end() :]
        then_bits = _bits(rest)
        else_at: int | None = None
        for j in range(i + 1, min(i + 1 + _BRANCH_LINES, len(lines))):
            if _ELSE.match(lines[j]):
                else_at = j
                break
            then_bits = then_bits or _bits(lines[j])
        if else_at is None or then_bits is None:
            return WidthRuleResult(None, f"line {i + 1}: range test on {var} without the expected if/else access")
        else_text = lines[else_at][_ELSE.match(lines[else_at]).end() :]  # type: ignore[union-attr]
        else_bits = _bits(else_text)
        for j in range(else_at + 1, min(else_at + 1 + _BRANCH_LINES, len(lines))):
            if else_bits is not None:
                break
            else_bits = _bits(lines[j])
        if else_bits is None:
            return WidthRuleResult(None, f"line {i + 1}: else branch of the range test has no recognizable access")
        if low > high or then_bits <= else_bits:
            return WidthRuleResult(None, f"line {i + 1}: range test does not select a wider access inside the range")
        found.append((i + 1, var, low, high, then_bits, else_bits, _function_at(lines, i)))
    if not found:
        return WidthRuleResult(None, "no address range test selecting the access width was found")
    rule_lines = {f[0] for f in found}
    variables = {f[1] for f in found}
    for i, line in enumerate(lines):
        if i + 1 in rule_lines:
            continue
        if not re.search(r"\bif\s*\(", line):
            continue
        window = " ".join(lines[i : i + 1 + _BRANCH_LINES])
        if _WIDE.search(window) is None:
            continue  # this test guards something else (e.g. an address limit), not the access width
        for m in _ANY_RANGE_TEST.finditer(line):
            if m.group("var") in variables:
                return WidthRuleResult(
                    None,
                    f"line {i + 1}: another range test on {m.group('var')} does not have the rule's shape",
                    occurrences=sorted(rule_lines),
                )
    shapes = {(f[2], f[3], f[4], f[5]) for f in found}
    if len(shapes) != 1:
        return WidthRuleResult(None, "range tests disagree on bounds or widths", occurrences=sorted(rule_lines))
    functions = tuple(f[6] or "?" for f in found)
    if not any("read" in fn.lower() for fn in functions) or not any("write" in fn.lower() for fn in functions):
        return WidthRuleResult(
            None, "the rule does not appear in both a read and a write function", occurrences=sorted(rule_lines)
        )
    low, high, inside, outside = shapes.pop()
    return WidthRuleResult(
        WidthRule(
            variable=variables.pop() if len(variables) == 1 else "/".join(sorted(variables)),
            low=low,
            high=high,
            inside_bits=inside,
            outside_bits=outside,
            lines=tuple(sorted(rule_lines)),
            functions=functions,
        ),
        occurrences=sorted(rule_lines),
    )
