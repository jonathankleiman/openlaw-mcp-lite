# OpenLaw MCP Lite

OpenLaw MCP Lite is the reusable code shell for an MCP server that lets AI tools
search and retrieve Canadian legal materials from a local SQLite database.

This repository intentionally does **not** include the database. The full local
version I use runs against a large SQLite/FTS5 corpus of Canadian cases,
statutes, regulations, and citation data. This public version is plug-and-play
with any compatible `.db` file supplied by the user.

## What it does

- Exposes legal research tools through the Model Context Protocol.
- Supports full-text search over cases and legislation through SQLite FTS5.
- Fetches source documents by citation.
- Includes citation extraction and note-up helpers for case and legislation
  citation graphs.
- Includes optional judicial analytics tools where the backing database has the
  expected tables.
- Runs locally over stdio or as a private HTTP MCP service.

## Bring your own database

Set `OPENLAW_DB` to the path of a compatible SQLite database:

```bash
export OPENLAW_DB=/absolute/path/to/ontario_cases.db
python run_server.py
```

The server defaults to `./ontario_cases.db` if `OPENLAW_DB` is not set, but no
database is committed here.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export OPENLAW_DB=/absolute/path/to/your_legal_corpus.db
python run_server.py
```

For HTTP transport:

```bash
python run_server.py --transport http --host 127.0.0.1 --port 8001
```

## Building a compatible database

The `tools/` directory includes maintenance scripts from the local project:

- `sync_a2aj.py` syncs open Canadian case-law and legislation datasets into a
  SQLite schema and rebuilds FTS indexes.
- `migrate_noteup_tables.py` creates note-up citation tables.
- `extract_citations.py` extracts case and legislation citations from decision
  text and populates the note-up graph.
- `convert_to_structured.py` converts locally collected PDF/text material into
  the expected case schema.

The scripts are included to show the ingestion path, but the repo is designed so
someone can also provide their own database as long as it follows the expected
table/column shape used by `openlaw_mcp/db.py`.

## Why I built it

I wanted AI legal research tools to search actual Canadian legal source
materials instead of relying on plausible summaries. The main design goal was
practical retrieval: get the right source text, cite it, note it up, and make it
usable by an agent through a small set of predictable MCP tools.

## Not included

- No `.db`, `.db-wal`, or `.db-shm` files.
- No scraped PDFs, HTML archives, local browser data, or credentials.
- No private deployment configuration.

