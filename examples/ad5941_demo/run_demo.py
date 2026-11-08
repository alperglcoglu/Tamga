"""Scripted replay of the Phase 3 end-to-end demo over MCP stdio (what the agent does, step by step).

Usage (from the repository root)::

    uv run python examples/ad5941_demo/run_demo.py            # writes include/ad5941_regs*.h + transcript
    uv run python examples/ad5941_demo/run_demo.py --check    # same, but fails if the headers would change

The request to the agent was: "AD5941 için platform bağımsız bir register oku/yaz katmanı ve chip ID okuyan
bir init fonksiyonu yaz; SPI erişimi port katmanı üzerinden olsun". This script starts ``serve`` like Claude
Code does, calls the tools in the order listed in the README, writes the generated headers, and checks the
hand-written driver (``src/ad5941.c``, ``include/ad5941.h``, ``include/ad5941_port.h``) with compile_check on
both toolchains and with static_analyze. ``demo_transcript.json`` records every call with the citations used.

The demo needs register widths and the address width in ``platforms/ad5941/platform.yaml``. Those are written
only when the engineer confirms init's proposals interactively (``tamga platform init platforms/ad5941``); the
agent never answers them. Until then ``register_generate_header`` emits no accessors (FACT_MISSING) and the
compile step fails. ``tests/test_demo.py`` runs the demo against a temporary copy of the package initialized
with scripted test answers (allowed in tests only) through ``--config``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "tamga.yaml"
GENERATED = ("ad5941_regs.h", "ad5941_regs_port.h")
DRIVER = ("include/ad5941.h", "include/ad5941_port.h", "src/ad5941.c")
QUERIES = [
    ("register access protocol", "writing to and reading from registers SPI transactions"),
    ("CS high time between transactions", "minimum CS high time SPI timing"),
    ("reset pulse", "External Reset Minimum Pulse Width"),
    ("interrupt output pins", "configuring the interrupts GPIO output"),
    ("GPIO pins of the AD5941", "GPIO pins GPIO0 GPIO2 digital inputs outputs features"),
]


async def _demo(check: bool, config: Path, include: Path) -> dict[str, Any]:
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    calls: list[dict[str, Any]] = []
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from tamga.cli import app; app()", "serve", "--config", str(config)],
        env=dict(os.environ),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(tool: str, why: str, **arguments: Any) -> dict[str, Any]:
            result = await session.call_tool(tool, {"params": arguments})
            payload = result.structured_content or {}
            calls.append({"tool": tool, "why": why, "arguments": arguments, "status": payload.get("status")})
            return payload

        info = await call("platform_info", "device, access model, bus facts, what is missing")
        lookups = {
            name: await call("register_lookup", f"address/width/fields of {name}", name=name)
            for name in ("ADIID", "CHIPID")
        }
        docs = {
            label: await call("doc_search", f"datasheet: {label}", query=query, limit=3) for label, query in QUERIES
        }
        gen = await call(
            "register_generate_header",
            "accessor code for the ID registers via the port API",
            package="ad5941",
            device="AD5941",
            registers=["ADIID", "CHIPID"],
            header_name="ad5941_regs.h",
        )
        headers = {i["header_name"]: i["content"] for i in gen["items"]}
        changed = (
            [n for n in GENERATED if (include / n).read_text(encoding="utf-8") != headers[n]]
            if all((include / n).is_file() for n in GENERATED)
            else list(GENERATED)
        )
        if not check:
            for n in GENERATED:
                (include / n).write_text(headers[n], encoding="utf-8")
        files = [{"path": f"include/{n}", "content": headers[n]} for n in GENERATED]
        files += [{"path": p, "content": (HERE / p).read_text(encoding="utf-8")} for p in DRIVER]
        compiled = await call(
            "compile_check",
            "driver + generated headers on host gcc and arm-none-eabi-gcc",
            files=files,
            extra_flags=["-Wall", "-Wextra"],
            profile="full",
        )
        analyzed = await call("static_analyze", "rule checks on the driver", files=files)
    return {
        "calls": calls,
        "platform_info": info,
        "register_lookup": lookups,
        "doc_search": docs,
        "register_generate_header": gen,
        "headers_changed": changed,
        "compile_check": compiled,
        "static_analyze": analyzed,
    }


def _summary(r: dict[str, Any]) -> list[str]:
    out = ["tool calls:"]
    out += [f"  {n + 1}. {c['tool']} ({c['status']}): {c['why']}" for n, c in enumerate(r["calls"])]
    device = r["platform_info"]["items"][0]
    out.append(f"device {device['device_id']}: access_model {device['access_model']}")
    for name, look in r["register_lookup"].items():
        item = look["items"][0]
        width = item["data_width"]
        shown = f"{width['value']} bit {_line(width['provenance'])}" if width else "NOT CONFIRMED (FACT_MISSING)"
        out.append(
            f"  {name}: address 0x{item['definition']['address']['value']:04X} {_line(item['provenance'])}, "
            f"width {shown}"
        )
    for label, found in r["doc_search"].items():
        top = found["items"][0]
        out.append(f"  {label}: {_line(top['provenance'])}")
    for item in r["compile_check"]["items"]:
        out.append(
            f"compile_check {item['toolchain_id']}: success={item['success']}, "
            f"diagnostics={len(item['diagnostics'])}, {item['provenance']['tool']} {item['provenance']['version']}"
        )
    rules = [f for f in r["static_analyze"]["items"] if f["analyzer"].endswith("-rules")]
    out.append(f"static_analyze: {len(r['static_analyze']['items'])} finding(s), {len(rules)} from config rules")
    return out


def _line(prov: Any) -> str:
    if isinstance(prov, str):
        return prov
    from pydantic import TypeAdapter

    from tamga.core.provenance import Provenance, format_provenance

    return format_provenance(TypeAdapter(Provenance).validate_python(prov))


def main() -> int:
    """Run the demo; exit 1 when a check fails."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="do not write headers; fail if they would change")
    parser.add_argument("--include-dir", type=Path, default=HERE / "include", help="where generated headers go")
    parser.add_argument("--config", type=Path, default=CONFIG, help="project config (default: the demo's)")
    parser.add_argument("--transcript", type=Path, default=HERE / "demo_transcript.json", help="where to write it")
    args = parser.parse_args()
    result = asyncio.run(_demo(args.check, args.config.resolve(), args.include_dir.resolve()))
    args.transcript.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("\n".join(_summary(result)))
    if any(i["data_width"] is None for look in result["register_lookup"].values() for i in look["items"]):
        print(
            "BLOCKED: register widths are not confirmed in platform.yaml. Run 'tamga platform init "
            "platforms/ad5941' interactively and confirm the proposals yourself, then run this demo again."
        )
        return 1
    ok = all(i["success"] and not i["diagnostics"] for i in result["compile_check"]["items"])
    ok = ok and len(result["compile_check"]["items"]) == 2
    if args.check and result["headers_changed"]:
        print(f"generated headers differ from the committed ones: {result['headers_changed']}")
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
