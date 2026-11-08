"""``compile_check``: compile in-memory C sources with every configured toolchain; results per toolchain.

Layer: tools. For each toolchain (``toolchains`` input or all of the config):

* the files are written to a temporary directory (paths must stay inside it);
* flags: if ``build.compile_commands`` names an entry for a file, its arguments are reused (include paths
  made absolute, output and source arguments replaced); otherwise ``build.include_dirs``/``defines``/
  ``c_standard``; then the toolchain's ``arch_flags`` and the call's ``extra_flags``. Only translation is
  checked (``-fsyntax-only`` or ``-c``): no link, so a port API needs only its prototypes. A run with only
  headers compiles each header as C;
* diagnostics: GCC-family compilers (``gcc``, ``arm-none-eabi-gcc``, version ≥ 9) run with
  ``-fdiagnostics-format=json``; other GCC versions and clang-style compilers (``clang``, ``tiarmclang``)
  are parsed from text ``file:line:col: severity: message [-Wflag]``. TODO(verify): tiarmclang's output was
  not available to check; it is assumed to follow clang's format;
* limits: ``limits.subprocess_timeout_s`` (a timeout is a failed result plus a ``TIMEOUT`` warning) and
  ``limits.max_output_bytes`` for the compiler output (cut output adds an ``OUTPUT_TOO_LARGE`` warning);
* a missing compiler is a ``TOOLCHAIN_MISSING`` warning (error when no toolchain could run); a version
  outside the configured range still compiles, with a ``TOOLCHAIN_VERSION_MISMATCH`` warning (``partial``).

Suppressions are findings: ``#pragma … diagnostic ignored``, ``#pragma diag_suppress``, inline
``cppcheck-suppress`` and ``NOLINT`` comments, and ``-w`` / ``-Wno-…`` flags appear in every toolchain's
diagnostics as warnings with flag ``suppression`` (found by a source scan, not by the compiler). Each result's
provenance is the exact compiler command line and the real compiler version.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion

from tamga.core.config import ToolchainConfig, ToolchainKind
from tamga.core.enums import Confidence, Profile, ResultStatus
from tamga.core.envelope import EnvelopeWarning
from tamga.core.errors import ErrorCode, ToolError
from tamga.core.platform_package import version_in_range
from tamga.core.provenance import ToolRunProvenance, package_relative
from tamga.tools.context import ToolContext
from tamga.tools.models import (
    CompileCheckInput,
    CompileCheckOutput,
    Diagnostic,
    DiagnosticSeverity,
    SourceFile,
    ToolchainCompileResult,
)

SUPPRESSION_FLAG = "suppression"
_GCC_KINDS = {ToolchainKind.GCC, ToolchainKind.ARM_NONE_EABI_GCC}
_TEXT_DIAG = re.compile(
    r"^(?P<file>[^:\n]+):(?P<line>\d+):(?:(?P<col>\d+):)?\s*(?P<sev>fatal error|error|warning|note|remark):\s*"
    r"(?P<msg>.*?)(?:\s*\[(?P<flag>-W[^\]]+|[a-z][\w.-]+)\])?$",
    re.M,
)
_SUPPRESSIONS = [
    (
        re.compile(r"#\s*pragma\s+(?:GCC|clang)\s+diagnostic\s+ignored\s+\"([^\"]+)\""),
        "#pragma diagnostic ignored {0}",
    ),
    (re.compile(r"#\s*pragma\s+diag_suppress\s*(\S.*)?"), "#pragma diag_suppress {0}"),
    (re.compile(r"cppcheck-suppress\s+(\S+)"), "inline cppcheck-suppress {0}"),
    (re.compile(r"\bNOLINT(?:NEXTLINE|BEGIN|END)?\b(\([^)]*\))?"), "inline NOLINT {0}"),
]
_VERSION = re.compile(r"(\d+\.\d+(?:\.\d+)?)")


def suppression_findings(files: list[SourceFile], flags: list[str]) -> list[Diagnostic]:
    """Suppressions in the sources and flags, as warning diagnostics."""
    out: list[Diagnostic] = []
    for f in files:
        for n, line in enumerate(f.content.splitlines(), start=1):
            for pattern, text in _SUPPRESSIONS:
                m = pattern.search(line)
                if m is not None:
                    arg = (m.group(1) or "").strip()
                    out.append(
                        Diagnostic(
                            severity=DiagnosticSeverity.WARNING,
                            file=f.path,
                            line=n,
                            column=m.start() + 1,
                            message=f"suppression: {text.format(arg).strip()}",
                            flag=SUPPRESSION_FLAG,
                        )
                    )
    for flag in flags:
        if flag == "-w" or flag.startswith("-Wno-"):
            out.append(
                Diagnostic(
                    severity=DiagnosticSeverity.WARNING,
                    file="<command line>",
                    message=f"suppression: compiler flag {flag}",
                    flag=SUPPRESSION_FLAG,
                )
            )
    return out


def _gcc_json(text: str, names: dict[str, str]) -> list[Diagnostic] | None:
    start = text.find("[")
    if start < 0:
        return [] if not text.strip() else None
    try:
        data = json.loads(text[start:])
    except ValueError:
        return None
    out: list[Diagnostic] = []

    def walk(entries: list[dict[str, Any]]) -> None:
        for e in entries:
            kind = str(e.get("kind", "note"))
            sev = (
                DiagnosticSeverity.ERROR
                if "error" in kind
                else DiagnosticSeverity.WARNING
                if kind == "warning"
                else DiagnosticSeverity.NOTE
            )
            loc = (e.get("locations") or [{}])[0].get("caret", {})
            out.append(
                Diagnostic(
                    severity=sev,
                    file=names.get(str(loc.get("file", "")), str(loc.get("file", "<unknown>"))),
                    line=loc.get("line"),
                    column=loc.get("column"),
                    message=str(e.get("message", "")),
                    flag=e.get("option"),
                )
            )
            walk(e.get("children") or [])

    walk(data if isinstance(data, list) else [])
    return out


def _text(text: str, names: dict[str, str]) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    for m in _TEXT_DIAG.finditer(text):
        sev = m.group("sev")
        severity = (
            DiagnosticSeverity.ERROR
            if "error" in sev
            else DiagnosticSeverity.WARNING
            if sev == "warning"
            else DiagnosticSeverity.NOTE
        )
        out.append(
            Diagnostic(
                severity=severity,
                file=names.get(m.group("file"), m.group("file")),
                line=int(m.group("line")),
                column=int(m.group("col")) if m.group("col") else None,
                message=m.group("msg").strip(),
                flag=m.group("flag"),
            )
        )
    return out


def _safe_path(p: str) -> str:
    """Relative path inside the temporary directory (no absolute path, no '..')."""
    return package_relative(p)


def _commands_entry(ctx: ToolContext, path: str) -> dict[str, Any] | None:
    cc = ctx.config.build.compile_commands
    if cc is None:
        return None
    try:
        entries = json.loads(ctx.resolve(cc).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for e in entries if isinstance(entries, list) else []:
        f = str(e.get("file", ""))
        if f == path or f.endswith("/" + path) or Path(f).name == path:
            return dict(e)
    return None


def _flags_from_entry(entry: dict[str, Any]) -> list[str]:
    args: list[str] = list(entry.get("arguments") or shlex.split(str(entry.get("command", ""))))
    directory = Path(str(entry.get("directory", ".")))
    src = str(entry.get("file", ""))
    out: list[str] = []
    skip = False
    for i, a in enumerate(args[1:], start=1):
        if skip:
            skip = False
            continue
        if a == "-o":
            skip = True
            continue
        if a in ("-c", "-fsyntax-only") or a == src or (i == len(args) - 1 and a.endswith((".c", ".h"))):
            continue
        if a.startswith("-I") and len(a) > 2 and not Path(a[2:]).is_absolute():
            a = "-I" + str(directory / a[2:])
        out.append(a)
    return out


def _version(ctx: ToolContext, tc: ToolchainConfig, exe: str) -> str | None:
    check = ctx.tool_check(f"toolchain {tc.id}")
    if check is not None and check.version:
        return check.version
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _VERSION.search(proc.stdout + proc.stderr)
    return m.group(1) if m else None


def _json_supported(tc: ToolchainConfig, version: str | None) -> bool:
    if tc.kind not in _GCC_KINDS or version is None:
        return False
    try:
        return int(version.split(".")[0]) >= 9
    except ValueError:
        return False


def _compile_one(
    ctx: ToolContext,
    tc: ToolchainConfig,
    exe: str,
    version: str | None,
    params: CompileCheckInput,
    tmp: Path,
    names: dict[str, str],
    warnings: list[EnvelopeWarning],
) -> ToolchainCompileResult:
    limits = ctx.config.limits
    use_json = _json_supported(tc, version)
    logical_paths = list(dict.fromkeys(names.values()))
    sources = [p for p in logical_paths if p.endswith(".c")] or [p for p in logical_paths if p.endswith(".h")]
    commands: list[list[str]] = []
    for logical in sources:
        tmp_file = tmp / logical
        entry = _commands_entry(ctx, logical)
        if entry is not None:
            flags = _flags_from_entry(entry)
        else:
            b = ctx.config.build
            flags = [f"-I{ctx.resolve(d)}" for d in b.include_dirs] + [f"-D{d}" for d in b.defines]
            if b.c_standard:
                flags.append(f"-std={b.c_standard}")
        # in-memory headers win over files of the same name in the configured include dirs
        own = list(dict.fromkeys([str(tmp)] + [str((tmp / p).parent) for p in logical_paths if p.endswith(".h")]))
        cmd = [exe, *(f"-I{d}" for d in own), *flags, *tc.arch_flags, *params.extra_flags]
        if use_json:
            cmd.append("-fdiagnostics-format=json")
        if logical.endswith(".h"):
            cmd += ["-x", "c"]
        cmd += ["-fsyntax-only"] if params.syntax_only else ["-c", "-o", str(tmp_file.with_suffix(".o"))]
        cmd.append(str(tmp_file))
        commands.append(cmd)
    diagnostics: list[Diagnostic] = []
    success = True
    started = time.monotonic()
    for cmd in commands:
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=limits.subprocess_timeout_s, check=False, cwd=tmp)
        except subprocess.TimeoutExpired:
            success = False
            warnings.append(
                EnvelopeWarning(
                    code=ErrorCode.TIMEOUT,
                    message=f"{tc.id}: compiler timed out after {limits.subprocess_timeout_s} s",
                    component=tc.id,
                )
            )
            diagnostics.append(
                Diagnostic(severity=DiagnosticSeverity.ERROR, file=cmd[-1], message="compiler timed out")
            )
            continue
        raw = proc.stderr + proc.stdout
        if len(raw) > limits.max_output_bytes:
            raw = raw[: limits.max_output_bytes]
            warnings.append(
                EnvelopeWarning(
                    code=ErrorCode.OUTPUT_TOO_LARGE, message=f"{tc.id}: compiler output cut", component=tc.id
                )
            )
        text = raw.decode("utf-8", errors="replace")
        parsed = _gcc_json(text, names) if use_json else None
        found = parsed if parsed is not None else _text(text, names)
        diagnostics += found
        if proc.returncode != 0:
            success = False
    duration = int((time.monotonic() - started) * 1000)
    if any(d.severity is DiagnosticSeverity.ERROR for d in diagnostics):
        success = False
    command_line = commands[0] if len(commands) == 1 else [c for cmd in commands for c in [*cmd, "&&"]][:-1]
    expected = tc.version
    in_range: bool | None = None
    if expected is not None:
        try:
            in_range = version is not None and version_in_range(version, expected)
        except (ValueError, InvalidVersion):
            in_range = False
        if not in_range:
            warnings.append(
                EnvelopeWarning(
                    code=ErrorCode.TOOLCHAIN_VERSION_MISMATCH,
                    message=f"{tc.id}: version {version or 'unknown'} not in {expected!r}; compiled anyway",
                    component=tc.id,
                )
            )
    prov = ToolRunProvenance(
        tool=Path(exe).name, version=version or ("unknown" if expected else None), command_line=command_line
    )
    return ToolchainCompileResult(
        toolchain_id=tc.id,
        success=success,
        diagnostics=diagnostics,
        duration_ms=duration,
        expected_version=expected,
        version_in_range=in_range,
        provenance=prov,
    )


def compile_check(ctx: ToolContext, params: CompileCheckInput) -> CompileCheckOutput:
    """Compile ``params.files`` with each selected toolchain (see module docstring)."""
    profile = ctx.profile(params.profile)
    known = {t.id: t for t in ctx.config.toolchains}
    unknown = [t for t in params.toolchains if t not in known]
    if unknown:
        error = ToolError.of(
            ErrorCode.INVALID_ARGUMENT,
            f"unknown toolchain id(s) {unknown}; configured: {sorted(known)}",
        )
        return CompileCheckOutput.failure(error, profile)
    try:
        logical = [_safe_path(f.path) for f in params.files]
    except ValueError as exc:
        return CompileCheckOutput.failure(ToolError.of(ErrorCode.INVALID_ARGUMENT, str(exc)), profile)
    selected = [known[t] for t in params.toolchains] if params.toolchains else list(ctx.config.toolchains)
    warnings: list[EnvelopeWarning] = []
    items: list[ToolchainCompileResult] = []
    suppressions = suppression_findings(params.files, params.extra_flags)
    with tempfile.TemporaryDirectory(prefix="compile-check-") as tmpdir:
        tmp = Path(tmpdir)
        names: dict[str, str] = {}
        for f, rel in zip(params.files, logical, strict=True):
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(f.content, encoding="utf-8")
            names[str(dst)] = rel
            names[rel] = rel
        for tc in selected:
            exe_cfg = str(ctx.resolve(tc.path)) if tc.path is not None else tc.executable()
            which = ctx.which or shutil.which
            exe = which(exe_cfg)
            if exe is None:
                warnings.append(
                    EnvelopeWarning(
                        code=ErrorCode.TOOLCHAIN_MISSING,
                        message=f"toolchain {tc.id}: executable {exe_cfg!r} not found; not compiled",
                        component=tc.id,
                    )
                )
                continue
            version = _version(ctx, tc, exe)
            result = _compile_one(ctx, tc, exe, version, params, tmp, names, warnings)
            items.append(result.model_copy(update={"diagnostics": [*result.diagnostics, *suppressions]}))
    if profile is Profile.COMPACT:
        items = [
            i.model_copy(update={"diagnostics": [d for d in i.diagnostics if d.severity is DiagnosticSeverity.ERROR]})
            for i in items
        ]
    elif profile is Profile.STANDARD:
        items = [
            i.model_copy(
                update={"diagnostics": [d for d in i.diagnostics if d.severity is not DiagnosticSeverity.NOTE]}
            )
            for i in items
        ]
    if not items:
        error = ToolError.of(
            ErrorCode.TOOLCHAIN_MISSING,
            "no selected toolchain could run: " + "; ".join(w.message for w in warnings),
        )
        return CompileCheckOutput.failure(error, profile)
    return CompileCheckOutput(
        status=ResultStatus.PARTIAL if warnings else ResultStatus.OK,
        confidence=Confidence.EXACT,
        profile=profile,
        items=items,
        warnings=warnings,
        provenance=[i.provenance for i in items],
    )
