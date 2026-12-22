# Tamga

**Every register value, stamped with its source.**

Tamga is an MCP server that gives AI agents reliable tools for embedded development. Instead of recalling register addresses, bit positions and timing limits from memory, the agent looks them up, and every value comes back with the file and line or datasheet page it came from.

A *tamga* is the seal that Turkic tribes used to mark where something came from and who it belonged to.

## Why

LLMs write convincing register addresses that do not exist. In firmware, that error compiles cleanly and fails on the hardware. Tamga follows three rules:

- **No source, no value.** A missing fact is reported as missing, not guessed.
- **Confidence is explicit.** A value from a vendor header is `exact`, one quoted from a PDF is `cited`, and a rule-based guess is `heuristic`.
- **Generated code is checked** with real compilers and static analysers.

## Tools

| Tool | What it does |
|---|---|
| `platform_info` | Describes the device and bus, and lists what is still unknown |
| `register_lookup` | Returns a register's address, width, fields and reset value |
| `register_generate_header` | Generates a C header with a source comment on every constant |
| `doc_search` | Searches datasheets and returns passages with page and table numbers |
| `compile_check` | Compiles code with GCC, Arm GCC or TI Arm Clang |
| `static_analyze` | Runs cppcheck (including MISRA checks) and clang-tidy |

Generated headers look like this (from the made-up chip used in the tests):

```c
/* [fake_mcu.svd: FKTIM1/FKCTRL] */
#define FK_FKCTRL_RESET 0x10UL
```

## How it works

You put a chip's documents in a folder: datasheet, vendor header or SVD file. `tamga platform init` recognises them, parses the registers and indexes the PDFs. Adding a chip needs documents, not changes to the core code.

Registers come only from structured sources such as headers and SVD files. PDFs are searched and quoted, never turned into register values automatically. Search uses SQLite FTS5 and runs locally.

## Quick start

You need Python 3.11+, [uv](https://docs.astral.sh/uv/) and GCC.

```bash
git clone https://github.com/alperglcoglu/Tamga.git
cd Tamga
uv sync
uv run tamga check-config tamga.yaml
```

To add the server to Claude Code, use absolute paths:

```bash
claude mcp add tamga -- uv --directory /path/to/Tamga run tamga serve --config /path/to/your-project/tamga.yaml
```

## Status

Work in progress. The six tools above and the MCP server work today and are tested on made-up chips. No real chip package is included, because most vendor documents cannot be redistributed. Next up are hooks and skills that check an agent's sources, a first microcontroller package, and memory profiling.

## Documentation

The detailed design document is in Turkish: [docs/README.tr.md](docs/README.tr.md). The code and its comments are in English.
