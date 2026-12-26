# Launch Post Drafts — EDI Match Gate

Honest, straightforward drafts with no hype. Edit details as needed after deployment and live verification.

---

## 1. Show HN

**Title:** Show HN: EDI Match Gate – Deterministic X12 3-way match, freight audit, and 997/824 API + MCP server

**Body:**

I built a small, deterministic REST API and zero-dependency stdio MCP server for common ANSI X12 checks that usually get glued together in brittle scripts or handed off to LLMs (which shouldn't be doing invoice math).

What it currently does:
- Parses raw ANSI X12 (`850`, `856`, `810`, `204`, `214`, `210`, `997`, `824`, etc.) into structured JSON.
- Runs 3-way matching across `850` PO, optional `856` ASN, and `810` Invoice with configurable tolerances.
- Audits `210` Freight Invoices against optional `204` Load Tenders, `214` Shipment Status messages, and contract rates.
- Generates ANSI X12 `997` Functional Acknowledgments and `824` Application Advice dispute notices.

No LLM calls inside the engine — it's plain Python exposed via FastAPI and a pure-stdlib JSON-RPC 2.0 MCP server (`mcp_server.py`). License is MIT.

Repo: https://github.com/bladesofhammer-cell/edi-match-gate
API docs: https://edi-match-gate.onrender.com/docs

Limitations / what I'd like feedback on:
- It focuses on core 3-way AP and freight-bill matching segments rather than full HIPAA/healthcare or complex nested retail EDI dialects.
- If you run X12 in production, which edge-case segments or trading-partner quirks break naive parsers most often for you?

---

## 2. r/supplychain

**Title:** Built an open-source tool to deterministically check 850/856/810 3-way matches and generate 997/824 responses

**Body:**

Sharing a small MIT-licensed utility in case it's useful to anyone testing or automating EDI workflows without handing dollar/quantity comparisons to an LLM.

It exposes both a REST API and an MCP server (so coding/ops assistants can call it directly) with five functions:
1. Parse raw ANSI X12 into JSON
2. 3-way match `850` (PO) / optional `856` (ASN) / `810` (Invoice) with tolerance settings
3. Freight bill audit: `210` vs optional `204` / `214` and contract rates
4. Generate `997` Functional Acknowledgment
5. Generate `824` Application Advice dispute payload from match/audit exceptions

Code (MIT): https://github.com/bladesofhammer-cell/edi-match-gate
API docs: https://edi-match-gate.onrender.com/docs

Note: it's hosted on Render's free tier so cold starts take a few seconds. Happy to hear what segments or real-world variance rules you'd want supported next.

---

## 3. r/freightbrokers

**Title:** Open-source freight bill audit API (EDI 210 vs 204/214 + contract rates) with 824 dispute output

**Body:**

Put together an open-source tool focused on checking EDI `210` freight invoices against the `204` load tender, `214` shipment status, and your contracted rates.

What it handles:
- Parses ANSI X12 freight docs (`204`, `214`, `210`) into JSON
- Audits `210` charges against optional `204`/`214` and a contract rate map
- Generates `997` acknowledgments and `824` dispute advice notices when exceptions show up

No AI guessing on the math — the parser and audit checks are deterministic Python. You can self-host via Docker or try the OpenAPI docs.

GitHub: https://github.com/bladesofhammer-cell/edi-match-gate
Docs: https://edi-match-gate.onrender.com/docs

Not trying to replace a full TMS or freight audit vendor — just a lightweight building block if you're scripting checks internally. Would love to know which accessorial or detention billing discrepancies hit you most often.

---

## 4. r/MCP

**Title:** edi-match-gate: zero-dependency stdio MCP server for ANSI X12 parsing, 3-way matching, freight audit, and 997/824

**Body:**

Sharing a pure-stdlib MCP server (`mcp_server.py`) for teams working with ANSI X12 EDI documents. Instead of asking an LLM to eyeball pipe/asterisk-delimited X12 segments and check totals in prose, it delegates parsing and matching to deterministic Python.

Tools exposed over stdio JSON-RPC 2.0:
- `parse_x12` — parse raw ANSI X12 into structured envelopes/segments
- `match_po_asn_invoice` — `850` / optional `856` / `810` 3-way match with tolerances
- `audit_freight_bill` — `210` vs optional `204` / `214` and contract rates
- `generate_ack_997` — build an ANSI X12 `997` functional acknowledgment
- `generate_dispute_824` — build an ANSI X12 `824` dispute notice from audit results

Also ships with a FastAPI wrapper, Dockerfile, and A2A agent cards (`/.well-known/agent-card.json` and `/.well-known/agent.json`).

GitHub (MIT): https://github.com/bladesofhammer-cell/edi-match-gate
REST API docs: https://edi-match-gate.onrender.com/docs
