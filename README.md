# EDI Match Gate

Deterministic REST API and zero-dependency stdio MCP server for ANSI X12 supply-chain and freight document workflows.

- **Source:** https://github.com/bladesofhammer-cell/edi-match-gate
- **Hosted API Docs:** https://edi-match-gate.onrender.com/docs
- **License:** MIT

No LLM calls are used inside the parser, matcher, auditor, or X12 generators. Every calculation and exception flag runs deterministically in Python.

## Capabilities

- **Parse ANSI X12 (`parse_x12`):** Extracts interchange (`ISA`/`IEA`), functional group (`GS`/`GE`), and transaction set (`ST`/`SE`) envelopes along with detected delimiters and segments.
- **3-Way PO / ASN / Invoice Match (`match_po_asn_invoice`):** Compares `850` Purchase Order, optional `856` Advance Ship Notice, and `810` Invoice with configurable price, quantity, and total tolerances.
- **Freight Bill Audit (`audit_freight_bill`):** Audits `210` Freight Invoice against optional `204` Load Tender, `214` Shipment Status, and contracted linehaul/accessorial rates.
- **997 Functional Acknowledgment (`generate_ack_997`):** Generates ANSI X12 `997` acknowledgment output for inbound X12 interchanges with optional overrides.
- **824 Application Advice Dispute (`generate_dispute_824`):** Produces an ANSI X12 `824` dispute notice from a match or freight audit exception result.

## REST API Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Service health check |
| `GET` | `/v1/health` | Versioned health check |
| `GET` | `/v1/metrics` | Counters (`total_requests`, `parses`, `three_way_matches`, `freight_audits`, `acks_generated`, `disputes_flagged`, `total_disputed_usd`) |
| `POST` | `/v1/parse` | Body: `{"raw_x12": "..."}` |
| `POST` | `/v1/match` | Body: `{"x12_850": "...", "x12_810": "...", "x12_856": null, "tolerances": {}}` |
| `POST` | `/v1/audit-freight` | Body: `{"x12_210": "...", "x12_204": null, "x12_214": null, "contract_rates": {}}` |
| `POST` | `/v1/ack-997` | Body: `{"raw_x12": "...", "overrides": {}}` |
| `POST` | `/v1/dispute-824` | Body: `{"audit_result": {...}, "original_control_number": "0001"}` |
| `GET` | `/llms.txt` | Plain-text LLM/agent guide |
| `GET` | `/robots.txt` | Crawler rules pointing to discovery endpoints |
| `GET` | `/.well-known/agent-card.json` | A2A v1.0 Agent Card |
| `GET` | `/.well-known/agent.json` | A2A v0.3 Agent Card |

## Quickstart (Local)

```bash
pip install -r requirements.txt
uvicorn api:app --host 0.0.0.0 --port 8000
```

Interactive OpenAPI documentation is available at `http://localhost:8000/docs`.

## MCP Server (Zero External Dependencies)

`mcp_server.py` uses only the Python standard library and speaks JSON-RPC 2.0 over stdio.

Example MCP client config:

```json
{
  "mcpServers": {
    "edi-match-gate": {
      "command": "python",
      "args": ["mcp_server.py"]
    }
  }
}
```

Exposed tools:
- `parse_x12`
- `match_po_asn_invoice`
- `audit_freight_bill`
- `generate_ack_997`
- `generate_dispute_824`

## Running with Docker

```bash
docker build -t edi-match-gate .
docker run -p 8000:8000 edi-match-gate
```

## Optional x402 Payment Gate

x402 gating is **disabled by default** (`X402_ENABLED=false`). When enabled, `/v1/*` endpoints require a valid `X-PAYMENT` header (or `x402_token` query parameter), while discovery paths (`/health`, `/v1/health`, `/llms.txt`, `/robots.txt`, `/.well-known/agent-card.json`, `/.well-known/agent.json`, `/docs`, `/openapi.json`) always remain public.

See `.env.example` for supported environment variables.

## Tests

```bash
python -m unittest discover -v
```

---

## Discovery & Ecosystem Links

- **Unified Hub (19 deterministic tools):** https://bladesofhammer-cell.github.io/
- **Hosted API Docs:** https://edi-match-gate.onrender.com/docs
- **Glama MCP Server:** https://glama.ai/mcp/servers/bladesofhammer-cell/edi-match-gate
- **RapidAPI (Free 100/mo):** https://rapidapi.com/bladesofhammercell/api/edi-match-gate
- **A2A v1.0 Agent Card:** https://edi-match-gate.onrender.com/.well-known/agent-card.json
- **a2acards.com Listing Request:** https://github.com/stliu/a2acards/issues/172
- **Agent Trust Pulse (6h uptime & latency):** https://bladesofhammer-cell.github.io/benchmark/

---

## A2A v1.0 Protocol Endpoints (`HTTP+JSON`)

- `GET /.well-known/agent-card.json` — A2A v1.0 Agent Card
- `GET /.well-known/agent.json` — Legacy A2A v0.3 Agent Card
- `POST /message:send` — Stateless A2A `SendMessage` dispatcher backed by the deterministic `/v1/*` handlers
- `GET /tasks/{id}` — Returns A2A `TaskNotFoundError` (`-32001`, HTTP `404`) because this agent is stateless
