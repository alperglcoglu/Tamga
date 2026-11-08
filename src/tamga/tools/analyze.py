"""``static_analyze``: cppcheck / clang-tidy findings plus deterministic checks of the config ``rules``.

Layer: tools. Findings are rule-check results, never a compliance claim.

* **cppcheck**: ``--enable=warning,style,portability``; a rule set starting with ``misra`` adds
  ``--addon=misra``. The project config has no place for MISRA rule texts, so the addon runs without them
  (rule ids only) and the envelope says so with a ``CAPABILITY_MISSING`` warning.
* **clang-tidy**: ``--checks=-*,<rule sets>``; the build's include dirs/defines/standard after ``--``.
* **rules** (deterministic, source scan): ``forbid_dynamic_alloc`` (calls to ``malloc``, ``calloc``,
  ``realloc``, ``aligned_alloc``, ``free``), ``forbid_recursion`` (a function calling itself directly;
  indirect recursion is not detected) and ``max_function_lines``.

Inline suppressions (``cppcheck-suppress``, ``NOLINT``) are reported as findings: cppcheck runs without
``--inline-suppr`` so a suppressed finding still appears, marked ``suppressed`` with the comment as reason;
a ``NOLINT`` comment (clang-tidy hides what it suppresses) is a finding of its own. With
``analysis.suppression.allow_inline: false`` a suppression is not honoured; with
``require_justification: true`` a suppression without a reason is a finding. ``compact`` drops suppressed
findings and shortens messages, ``standard`` drops suppressed findings, ``full`` returns everything.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from tamga.constants import PACKAGE_NAME, PACKAGE_VERSION
from tamga.core.config import AnalyzerConfig, AnalyzerKind
from tamga.core.enums import Confidence, Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.provenance import ToolRunProvenance, package_relative
from tamga.tools.context import ToolContext
from tamga.tools.models import AnalyzerFinding, SourceFile, StaticAnalyzeInput, StaticAnalyzeOutput

RULES_TOOL = f"{PACKAGE_NAME}-rules"
_ALLOC = re.compile(r"\b(malloc|calloc|realloc|aligned_alloc|free)\s*\(")
_FUNC_START = re.compile(r"^[A-Za-z_][\w\s\*]*?\b(?P<name>[A-Za-z_]\w*)\s*\([^;{]*\)\s*\{?\s*$")
_CPPCHECK_SUPPRESS = re.compile(r"cppcheck-suppress\s+(?P<id>[\w-]+)\s*(?P<reason>.*)")
_NOLINT = re.compile(r"\bNOLINT(?:NEXTLINE)?\b(?:\((?P<checks>[^)]*)\))?\s*:?\s*(?P<reason>.*)")
_TIDY = re.compile(
    r"^(?P<file>[^:\n]+):(?P<line>\d+):(?P<col>\d+):\s*(?P<sev>warning|error|note):\s*"
    r"(?P<msg>.*?)\s*\[(?P<check>[\w.,-]+)\]$",
    re.M,
)
_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof"}


def _code_only(text: str) -> list[str]:
    """Lines with comments and string/char literals blanked (positions kept)."""
    out: list[str] = []
    in_block = False
    for line in text.splitlines():
        buf = list(line)
        i = 0
        while i < len(buf):
            if in_block:
                if line.startswith("*/", i):
                    buf[i] = buf[i + 1] = " "
                    in_block = False
                    i += 2
                    continue
                buf[i] = " "
                i += 1
                continue
            if line.startswith("/*", i):
                in_block = True
                buf[i] = buf[i + 1] = " "
                i += 2
                continue
            if line.startswith("//", i):
                for j in range(i, len(buf)):
                    buf[j] = " "
                break
            if buf[i] in "\"'":
                q = buf[i]
                j = i + 1
                while j < len(buf) and buf[j] != q:
                    j += 2 if buf[j] == "\\" else 1
                for k in range(i + 1, min(j, len(buf))):
                    buf[k] = " "
                i = j + 1
                continue
            i += 1
        out.append("".join(buf))
    return out


def _functions(code: list[str]) -> list[tuple[str, int, int]]:
    """(name, first line, last line) of every top-level function definition (brace counting)."""
    out: list[tuple[str, int, int]] = []
    depth = 0
    current: tuple[str, int] | None = None
    pending: tuple[str, int] | None = None
    for n, line in enumerate(code, start=1):
        if depth == 0:
            m = _FUNC_START.match(line)
            if m is not None and m.group("name") not in _KEYWORDS:
                pending = (m.group("name"), n)
        for ch in line:
            if ch == "{":
                if depth == 0 and pending is not None:
                    current, pending = pending, None
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and current is not None:
                    out.append((current[0], current[1], n))
                    current = None
        if depth == 0 and line.strip().endswith(";"):
            pending = None
    return out


def _rule_prov(rule: str, path: str) -> ToolRunProvenance:
    return ToolRunProvenance(tool=RULES_TOOL, version=PACKAGE_VERSION, command_line=[RULES_TOOL, rule, path])


def rule_findings(ctx: ToolContext, files: list[SourceFile]) -> list[AnalyzerFinding]:
    """Deterministic checks of the config ``rules`` over the sources."""
    rules = ctx.config.rules
    out: list[AnalyzerFinding] = []
    for f in files:
        code = _code_only(f.content)
        if rules.get("forbid_dynamic_alloc"):
            for n, line in enumerate(code, start=1):
                for m in _ALLOC.finditer(line):
                    out.append(
                        AnalyzerFinding(
                            analyzer=RULES_TOOL,
                            rule_id="forbid_dynamic_alloc",
                            severity="error",
                            file=f.path,
                            line=n,
                            message=f"dynamic memory allocation: call to {m.group(1)}() (rules.forbid_dynamic_alloc)",
                            provenance=_rule_prov("forbid_dynamic_alloc", f.path),
                        )
                    )
        funcs = _functions(code)
        if rules.get("forbid_recursion"):
            for name, start, end in funcs:
                body = code[start:end]  # lines after the signature line
                if any(re.search(rf"\b{re.escape(name)}\s*\(", ln) for ln in body):
                    out.append(
                        AnalyzerFinding(
                            analyzer=RULES_TOOL,
                            rule_id="forbid_recursion",
                            severity="error",
                            file=f.path,
                            line=start,
                            message=f"{name}() calls itself (rules.forbid_recursion; direct recursion only)",
                            provenance=_rule_prov("forbid_recursion", f.path),
                        )
                    )
        limit = rules.get("max_function_lines")
        if isinstance(limit, int) and not isinstance(limit, bool):
            for name, start, end in funcs:
                if end - start + 1 > limit:
                    out.append(
                        AnalyzerFinding(
                            analyzer=RULES_TOOL,
                            rule_id="max_function_lines",
                            severity="style",
                            file=f.path,
                            line=start,
                            message=f"{name}() has {end - start + 1} lines (rules.max_function_lines = {limit})",
                            provenance=_rule_prov("max_function_lines", f.path),
                        )
                    )
    return out


def _suppressions(files: list[SourceFile]) -> dict[tuple[str, int], tuple[str, str]]:
    """(file, line the suppression applies to) → (kind, reason) for cppcheck-suppress comments."""
    out: dict[tuple[str, int], tuple[str, str]] = {}
    for f in files:
        lines = f.content.splitlines()
        for n, line in enumerate(lines, start=1):
            m = _CPPCHECK_SUPPRESS.search(line)
            if m is None:
                continue
            target = n if line[: m.start()].strip().rstrip("/").strip() else n + 1
            out[(f.path, target)] = (m.group("id"), m.group("reason").strip(" :-/*"))
    return out


def _run(cmd: list[str], ctx: ToolContext, cwd: Path) -> tuple[str, bool]:
    limits = ctx.config.limits
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=limits.subprocess_timeout_s, check=False, cwd=cwd)
    except subprocess.TimeoutExpired:
        return "", True
    return (proc.stdout + proc.stderr)[: limits.max_output_bytes].decode("utf-8", errors="replace"), False


def _build_flags(ctx: ToolContext) -> list[str]:
    b = ctx.config.build
    flags = [f"-I{ctx.resolve(d)}" for d in b.include_dirs] + [f"-D{d}" for d in b.defines]
    if b.c_standard:
        flags.append(f"-std={b.c_standard}")
    return flags


def _cppcheck(
    ctx: ToolContext,
    an: AnalyzerConfig,
    exe: str,
    version: str | None,
    files: list[str],
    tmp: Path,
    rule_sets: list[str],
) -> tuple[list[AnalyzerFinding], list[EnvelopeWarning]]:
    warnings: list[EnvelopeWarning] = []
    cmd = [exe, "--enable=warning,style,portability", "--quiet", f"-I{tmp}"]
    cmd += [f for f in _build_flags(ctx) if not f.startswith("-std=")]
    if ctx.config.build.c_standard:
        cmd.append(f"--std={ctx.config.build.c_standard}")
    if any(r.lower().startswith("misra") for r in rule_sets):
        cmd.append("--addon=misra")
        warnings.append(
            EnvelopeWarning(
                code=ErrorCode.CAPABILITY_MISSING,
                message="cppcheck MISRA addon runs without the MISRA rule texts: findings carry rule ids only "
                "(no rule text); they are rule checks, not a compliance statement",
                component="cppcheck",
            )
        )
    cmd += ["--template={file}\t{line}\t{column}\t{severity}\t{id}\t{message}", *files]
    text, timed_out = _run(cmd, ctx, tmp)
    if timed_out:
        warnings.append(EnvelopeWarning(code=ErrorCode.TIMEOUT, message="cppcheck timed out", component="cppcheck"))
    prov = ToolRunProvenance(tool="cppcheck", version=version, command_line=cmd)
    out: list[AnalyzerFinding] = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 6 or not parts[1].isdigit():
            continue
        file, ln, _, sev, rid, msg = parts
        if rid in ("missingIncludeSystem", "checkersReport", "missingInclude"):
            continue
        out.append(
            AnalyzerFinding(
                analyzer=an.kind.value,
                rule_id=rid,
                severity=sev,
                file=file,
                line=int(ln),
                message=msg,
                provenance=prov,
            )
        )
    return out, warnings


def _clang_tidy(
    ctx: ToolContext,
    an: AnalyzerConfig,
    exe: str,
    version: str | None,
    files: list[str],
    tmp: Path,
    rule_sets: list[str],
) -> tuple[list[AnalyzerFinding], list[EnvelopeWarning]]:
    checks = ",".join(["-*", *rule_sets]) if rule_sets else "-*,bugprone-*"
    out: list[AnalyzerFinding] = []
    warnings: list[EnvelopeWarning] = []
    for f in [x for x in files if x.endswith(".c")] or files:
        cmd = [exe, f"--checks={checks}", "--quiet", f, "--", f"-I{tmp}", *_build_flags(ctx)]
        text, timed_out = _run(cmd, ctx, tmp)
        if timed_out:
            warnings.append(EnvelopeWarning(code=ErrorCode.TIMEOUT, message="clang-tidy timed out", component=f))
            continue
        prov = ToolRunProvenance(tool="clang-tidy", version=version, command_line=cmd)
        for m in _TIDY.finditer(text):
            if m.group("sev") == "note":
                continue
            out.append(
                AnalyzerFinding(
                    analyzer=an.kind.value,
                    rule_id=m.group("check"),
                    severity=m.group("sev"),
                    file=m.group("file"),
                    line=int(m.group("line")),
                    message=m.group("msg"),
                    provenance=prov,
                )
            )
    return out, warnings


def _nolint_findings(files: list[SourceFile]) -> list[AnalyzerFinding]:
    out: list[AnalyzerFinding] = []
    for f in files:
        for n, line in enumerate(f.content.splitlines(), start=1):
            m = _NOLINT.search(line)
            if m is None:
                continue
            reason = m.group("reason").strip(" */") or None
            out.append(
                AnalyzerFinding(
                    analyzer="clang_tidy",
                    rule_id="suppression",
                    severity="information",
                    file=f.path,
                    line=n,
                    message=f"inline NOLINT{('(' + m.group('checks') + ')') if m.group('checks') else ''} suppresses "
                    "clang-tidy findings on this line",
                    suppressed=True,
                    suppression_reason=reason,
                    provenance=_rule_prov("suppression-scan", f.path),
                )
            )
    return out


def static_analyze(ctx: ToolContext, params: StaticAnalyzeInput) -> StaticAnalyzeOutput:
    """Run analyzers and rule checks (see module docstring)."""
    profile = ctx.profile(params.profile)
    try:
        paths = [package_relative(f.path) for f in params.files]
    except ValueError as exc:
        return StaticAnalyzeOutput.failure(ToolError.of(ErrorCode.INVALID_ARGUMENT, str(exc)), profile)
    configured = {a.kind: a for a in ctx.config.analysis.analyzers}
    try:
        wanted = [AnalyzerKind(k) for k in params.analyzers] if params.analyzers else None
    except ValueError as exc:
        return StaticAnalyzeOutput.failure(ToolError.of(ErrorCode.INVALID_ARGUMENT, str(exc)), profile)
    selected = [a for a in configured.values() if (a.enabled if wanted is None else a.kind in wanted)]
    for k in wanted or []:
        if k not in configured:
            selected.append(AnalyzerConfig(kind=k, required=False))
    files = [f.model_copy(update={"path": p}) for f, p in zip(params.files, paths, strict=True)]
    findings: list[AnalyzerFinding] = rule_findings(ctx, files)
    warnings: list[EnvelopeWarning] = []
    policy = ctx.config.analysis.suppression
    with tempfile.TemporaryDirectory(prefix="static-analyze-") as tmpdir:
        tmp = Path(tmpdir)
        for f in files:
            (tmp / f.path).parent.mkdir(parents=True, exist_ok=True)
            (tmp / f.path).write_text(f.content, encoding="utf-8")
        for an in selected:
            exe_cfg = str(ctx.resolve(an.path)) if an.path is not None else an.executable()
            exe = (ctx.which or shutil.which)(exe_cfg)
            if exe is None:
                warnings.append(
                    EnvelopeWarning(
                        code=ErrorCode.ANALYZER_MISSING,
                        message=f"analyzer {an.kind.value}: executable {exe_cfg!r} not found; not run",
                        component=an.kind.value,
                    )
                )
                continue
            check = ctx.tool_check(f"analyzer {an.kind.value}")
            version = check.version if check is not None else None
            rule_sets = params.rule_sets or an.rule_sets
            run = _cppcheck if an.kind is AnalyzerKind.CPPCHECK else _clang_tidy
            found, warns = run(ctx, an, exe, version, [f.path for f in files], tmp, rule_sets)
            findings += found
            warnings += warns
            if an.kind is AnalyzerKind.CLANG_TIDY:
                findings += _nolint_findings(files)
    sup = _suppressions(files)
    marked: list[AnalyzerFinding] = []
    for fd in findings:
        hit = sup.get((fd.file, fd.line or 0))
        if fd.analyzer == AnalyzerKind.CPPCHECK.value and hit is not None and hit[0] == fd.rule_id:
            fd = fd.model_copy(update={"suppressed": policy.allow_inline, "suppression_reason": hit[1] or None})
        marked.append(fd)
    for (path, line), (rid, reason) in sorted(sup.items()):
        problems = []
        if not policy.allow_inline:
            problems.append("inline suppressions are not allowed (analysis.suppression.allow_inline: false)")
        if policy.require_justification and not reason:
            problems.append("suppression without a justification (analysis.suppression.require_justification)")
        marked.append(
            AnalyzerFinding(
                analyzer=RULES_TOOL,
                rule_id="suppression",
                severity="warning" if problems else "information",
                file=path,
                line=line,
                message=f"inline cppcheck-suppress {rid}" + (": " + "; ".join(problems) if problems else ""),
                suppressed=False,
                suppression_reason=reason or None,
                provenance=_rule_prov("suppression-scan", path),
            )
        )
    for fd in [m for m in marked if m.rule_id == "suppression" and m.analyzer == "clang_tidy"]:
        if policy.require_justification and not fd.suppression_reason:
            marked.append(
                fd.model_copy(
                    update={
                        "analyzer": RULES_TOOL,
                        "severity": "warning",
                        "suppressed": False,
                        "message": "NOLINT without a justification (analysis.suppression.require_justification)",
                    }
                )
            )
    if profile is not Profile.FULL:
        marked = [m for m in marked if not m.suppressed]
    if profile is Profile.COMPACT:
        marked = [m.model_copy(update={"message": m.message[:120]}) for m in marked]
    ran = [RULES_TOOL] + [a.kind.value for a in selected if a.kind.value not in {w.component for w in warnings}]
    run_prov = ToolRunProvenance(
        tool=RULES_TOOL, version=PACKAGE_VERSION, command_line=["static_analyze", *ran, *paths]
    )
    return StaticAnalyzeOutput(
        status=ResultStatus.PARTIAL if warnings else ResultStatus.OK,
        confidence=Confidence.EXACT,
        profile=profile,
        items=marked,
        warnings=warnings,
        provenance=[run_prov],
    )
