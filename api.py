"""FastAPI service for EDI Match Gate — ANSI X12 parsing, 3-way match, freight audit, 997 & 824."""

from __future__ import annotations

import os
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from edi_parser import parse_x12
from matcher import (
    audit_freight_bill,
    generate_ack_997,
    generate_dispute_824,
    match_po_asn_invoice,
)
from x402_payment import is_x402_enabled, x402_middleware

SERVICE_NAME = "edi-match-gate"
SERVICE_VERSION = "1.0.0"

app = FastAPI(
    title="EDI Match Gate API",
    version=SERVICE_VERSION,
    description=(
        "Deterministic REST API & zero-dependency MCP server to parse ANSI X12 documents, "
        "run 3-way PO/ASN/Invoice matching (850/856/810), audit freight bills (210/204/214), "
        "generate ANSI X12 997 Functional Acknowledgments, and produce ANSI X12 824 "
        "Application Advice dispute notices."
    ),
)

app.middleware("http")(x402_middleware)

_metrics: dict[str, Any] = {
    "total_requests": 0,
    "parses": 0,
    "three_way_matches": 0,
    "freight_audits": 0,
    "acks_generated": 0,
    "disputes_flagged": 0,
    "total_disputed_usd": Decimal("0.00"),
    "endpoint_counts": Counter(),
}

_DISPUTE_STATUS_TOKENS = {
    "dispute",
    "disputed",
    "hold",
    "reject",
    "rejected",
    "exception",
    "mismatch",
    "variance",
    "fail",
    "failed",
    "overcharge",
    "block",
    "blocked",
}

_DISPUTE_AMOUNT_KEYS = (
    "total_disputed_usd",
    "disputed_amount_usd",
    "disputed_usd",
    "disputed_amount",
    "total_variance_usd",
    "total_variance",
    "overcharge_usd",
    "overcharge_amount",
    "variance_usd",
    "variance_amount",
)


def _track(endpoint: str) -> None:
    _metrics["total_requests"] += 1
    _metrics["endpoint_counts"][endpoint] += 1


def _to_decimal(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        return Decimal("0")
    try:
        dec = Decimal(str(value).strip().lstrip("$").replace(",", ""))
    except (InvalidOperation, ValueError):
        return Decimal("0")
    return dec if dec > 0 else Decimal("0")


def _record_dispute_metrics(result: Any) -> None:
    if not isinstance(result, dict):
        return

    flagged = False
    for key in ("status", "decision", "verdict", "match_status", "audit_status"):
        val = str(result.get(key, "")).strip().lower()
        if val and any(tok in val for tok in _DISPUTE_STATUS_TOKENS):
            flagged = True
            break

    if not flagged:
        for key in ("dispute_required", "has_discrepancies", "has_exceptions"):
            if result.get(key) is True:
                flagged = True
                break
        if result.get("matched") is False or result.get("approved") is False:
            flagged = True

    if not flagged:
        for key in ("exceptions", "discrepancies", "variances", "findings"):
            items = result.get(key)
            if isinstance(items, list) and len(items) > 0:
                flagged = True
                break

    disputed = Decimal("0")
    for key in _DISPUTE_AMOUNT_KEYS:
        if key in result:
            amt = _to_decimal(result.get(key))
            if amt > 0:
                disputed = amt
                break

    if disputed == 0 and isinstance(result.get("summary"), dict):
        summary = result["summary"]
        for key in _DISPUTE_AMOUNT_KEYS:
            if key in summary:
                amt = _to_decimal(summary.get(key))
                if amt > 0:
                    disputed = amt
                    break

    if flagged or disputed > 0:
        _metrics["disputes_flagged"] += 1
        _metrics["total_disputed_usd"] += disputed


def _public_base_url(request: Request) -> str:
    configured = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


def _self_skills() -> list[dict[str, Any]]:
    return [
        {
            "id": "parse-x12",
            "name": "Parse ANSI X12 Document",
            "description": "Parses raw ANSI X12 interchange/group/transaction envelopes (850, 856, 810, 204, 214, 210, 997, 824) into structured JSON with detected delimiters and control numbers.",
            "tags": ["edi", "x12", "parser", "supply-chain", "logistics"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
        {
            "id": "match-po-asn-invoice",
            "name": "3-Way PO / ASN / Invoice Match",
            "description": "Matches ANSI X12 850 Purchase Order, optional 856 Ship Notice (ASN), and 810 Invoice with configurable price/quantity tolerances and line-level exception reporting.",
            "tags": ["edi", "x12", "850", "856", "810", "3-way-match", "ap-automation"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
        {
            "id": "audit-freight-bill",
            "name": "Freight Bill Audit (210 / 204 / 214)",
            "description": "Audits ANSI X12 210 Freight Invoice against optional 204 Load Tender, 214 Shipment Status, and contract rates to flag overcharges, duplicate bills, and unapproved accessorials.",
            "tags": ["edi", "x12", "210", "204", "214", "freight-audit", "logistics"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
        {
            "id": "generate-ack-997",
            "name": "Generate ANSI X12 997 Functional Ack",
            "description": "Generates a deterministic ANSI X12 997 Functional Acknowledgment (AK1/AK2/AK5/AK9) for any inbound X12 interchange with optional overrides.",
            "tags": ["edi", "x12", "997", "acknowledgment", "compliance"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
        {
            "id": "generate-dispute-824",
            "name": "Generate ANSI X12 824 Dispute Advice",
            "description": "Produces an ANSI X12 824 Application Advice dispute notice from a 3-way match or freight audit exception result.",
            "tags": ["edi", "x12", "824", "dispute", "chargeback"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
    ]


class ParseX12Request(BaseModel):
    raw_x12: str = Field(..., min_length=1, max_length=500_000, description="Raw ANSI X12 document string.")


class MatchRequest(BaseModel):
    x12_850: str = Field(..., min_length=1, max_length=500_000, description="ANSI X12 850 Purchase Order.")
    x12_810: str = Field(..., min_length=1, max_length=500_000, description="ANSI X12 810 Invoice.")
    x12_856: Optional[str] = Field(default=None, max_length=500_000, description="Optional ANSI X12 856 Advance Ship Notice (ASN).")
    tolerances: Optional[dict[str, Any]] = Field(default=None, description="Optional price/quantity/total matching tolerances.")


class AuditFreightRequest(BaseModel):
    x12_210: str = Field(..., min_length=1, max_length=500_000, description="ANSI X12 210 Motor Carrier Freight Invoice.")
    x12_204: Optional[str] = Field(default=None, max_length=500_000, description="Optional ANSI X12 204 Motor Carrier Load Tender.")
    x12_214: Optional[str] = Field(default=None, max_length=500_000, description="Optional ANSI X12 214 Shipment Status Message.")
    contract_rates: Optional[dict[str, Any]] = Field(default=None, description="Optional contracted linehaul and approved accessorial rates.")


class Ack997Request(BaseModel):
    raw_x12: str = Field(..., min_length=1, max_length=500_000, description="Inbound ANSI X12 document to acknowledge.")
    overrides: Optional[dict[str, Any]] = Field(default=None, description="Optional 997 control number or acceptance code overrides.")


class Dispute824Request(BaseModel):
    audit_result: dict[str, Any] = Field(..., description="Output dict from /v1/match or /v1/audit-freight.")
    original_control_number: str = Field(default="0001", min_length=1, max_length=20, description="Control number of the disputed transaction.")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME, "version": SERVICE_VERSION}


@app.get("/v1/health")
def v1_health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME, "version": SERVICE_VERSION}


@app.get("/v1/metrics")
def v1_metrics() -> dict[str, Any]:
    return {
        "total_requests": _metrics["total_requests"],
        "parses": _metrics["parses"],
        "three_way_matches": _metrics["three_way_matches"],
        "freight_audits": _metrics["freight_audits"],
        "acks_generated": _metrics["acks_generated"],
        "disputes_flagged": _metrics["disputes_flagged"],
        "total_disputed_usd": f"{_metrics['total_disputed_usd'].quantize(Decimal('0.01'))}",
        "endpoint_counts": dict(_metrics["endpoint_counts"]),
    }


@app.post("/v1/parse")
def v1_parse(payload: ParseX12Request) -> dict[str, Any]:
    _track("/v1/parse")
    try:
        result = parse_x12(payload.raw_x12)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result.get("valid_envelope") and not result.get("transaction_sets"):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_x12",
                "envelope_errors": result.get("envelope_errors", ["Not a valid ANSI X12 payload."]),
            },
        )
    _metrics["parses"] += 1
    return result


@app.post("/v1/match")
def v1_match(payload: MatchRequest) -> dict[str, Any]:
    _track("/v1/match")
    try:
        result = match_po_asn_invoice(
            x12_850=payload.x12_850,
            x12_810=payload.x12_810,
            x12_856=payload.x12_856,
            tolerances=payload.tolerances,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _metrics["three_way_matches"] += 1
    _record_dispute_metrics(result)
    return result


@app.post("/v1/audit-freight")
def v1_audit_freight(payload: AuditFreightRequest) -> dict[str, Any]:
    _track("/v1/audit-freight")
    try:
        result = audit_freight_bill(
            x12_210=payload.x12_210,
            x12_204=payload.x12_204,
            x12_214=payload.x12_214,
            contract_rates=payload.contract_rates,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _metrics["freight_audits"] += 1
    _record_dispute_metrics(result)
    return result


@app.post("/v1/ack-997")
def v1_ack_997(payload: Ack997Request) -> dict[str, Any]:
    _track("/v1/ack-997")
    try:
        result = generate_ack_997(payload.raw_x12, overrides=payload.overrides)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _metrics["acks_generated"] += 1
    return result


@app.post("/v1/dispute-824")
def v1_dispute_824(payload: Dispute824Request) -> dict[str, Any]:
    _track("/v1/dispute-824")
    try:
        result = generate_dispute_824(
            payload.audit_result,
            original_control_number=payload.original_control_number,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms_txt(request: Request) -> str:
    base = _public_base_url(request)
    return (
        "# EDI Match Gate API\n\n"
        "> Deterministic REST API & zero-dependency MCP server for ANSI X12 parsing,\n"
        "> 3-way PO/ASN/Invoice matching (850/856/810), freight bill auditing (210/204/214),\n"
        "> 997 Functional Acknowledgments, and 824 Application Advice disputes.\n\n"
        "## Endpoints\n"
        f"- POST {base}/v1/parse — Parse raw ANSI X12 into structured JSON.\n"
        f"- POST {base}/v1/match — Run 3-way match (850 PO, optional 856 ASN, 810 Invoice).\n"
        f"- POST {base}/v1/audit-freight — Audit freight invoice (210 vs optional 204/214 & contract rates).\n"
        f"- POST {base}/v1/ack-997 — Generate ANSI X12 997 Functional Acknowledgment.\n"
        f"- POST {base}/v1/dispute-824 — Generate ANSI X12 824 Application Advice dispute notice.\n"
        f"- GET  {base}/v1/metrics — Usage, dispute flags, and total disputed USD counters.\n"
        f"- GET  {base}/v1/health — Health check.\n\n"
        "## Machine-Readable Discovery\n"
        f"- A2A v1.0 Card: {base}/.well-known/agent-card.json\n"
        f"- A2A v0.3 Card: {base}/.well-known/agent.json\n"
        f"- OpenAPI Spec: {base}/openapi.json\n"
        f"- Docs: {base}/docs\n"
    )


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt(request: Request) -> str:
    base = _public_base_url(request)
    return (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /llms.txt\n"
        "Allow: /.well-known/agent.json\n"
        "Allow: /.well-known/agent-card.json\n"
        "Allow: /openapi.json\n"
        "Allow: /docs\n\n"
        f"# LLM Guide: {base}/llms.txt\n"
        f"# A2A v1.0 Agent Card: {base}/.well-known/agent-card.json\n"
    )


@app.get("/.well-known/agent-card.json")
def agent_card_v1(request: Request) -> JSONResponse:
    base = _public_base_url(request)
    card: dict[str, Any] = {
        "name": "EDI Match Gate",
        "description": (
            "Deterministically parses ANSI X12 documents, runs 3-way PO/ASN/Invoice matching "
            "(850/856/810), audits freight bills (210/204/214), generates 997 Functional "
            "Acknowledgments, and produces 824 Application Advice dispute notices."
        ),
        "version": SERVICE_VERSION,
        "supportedInterfaces": [
            {
                "url": base,
                "protocolBinding": "HTTP+JSON",
                "protocolVersion": "1.0",
            }
        ],
        "documentationUrl": f"{base}/docs",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "securitySchemes": (
            {"x402": {"type": "apiKey", "in": "header", "name": "X-PAYMENT"}}
            if is_x402_enabled()
            else {}
        ),
        "skills": _self_skills(),
    }
    return JSONResponse(content=card)


@app.get("/.well-known/agent.json")
def agent_card_v03(request: Request) -> JSONResponse:
    base = _public_base_url(request)
    card = {
        "name": "EDI Match Gate",
        "description": (
            "Deterministically parses ANSI X12 documents, runs 3-way PO/ASN/Invoice matching "
            "(850/856/810), audits freight bills (210/204/214), generates 997 Functional "
            "Acknowledgments, and produces 824 Application Advice dispute notices."
        ),
        "url": base,
        "protocolVersion": "0.3.0",
        "version": SERVICE_VERSION,
        "documentationUrl": f"{base}/docs",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "authentication": {
            "schemes": ["x402"] if is_x402_enabled() else ["none"],
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": _self_skills(),
    }
    return JSONResponse(content=card)


# --- A2A v1.0 HTTP+JSON Binding ---
from fastapi import Body
from a2a_protocol import (
    a2a_error_response,
    build_a2a_message_response,
    extract_a2a_input,
    task_not_found_response,
)


@app.post("/message:send")
def a2a_message_send(body: dict[str, Any] = Body(...)) -> Any:
    """A2A v1.0 HTTP+JSON SendMessage endpoint backed by EDI Match Gate."""
    try:
        skill, data, raw_text, context_id = extract_a2a_input(body)
    except ValueError as exc:
        return a2a_error_response(400, -32602, str(exc))

    try:
        _track("/message:send")
        if skill == "match-po-asn-invoice" or ("x12_850" in data and "x12_810" in data):
            res = match_po_asn_invoice(
                x12_850=str(data.get("x12_850", "")),
                x12_810=str(data.get("x12_810", "")),
                x12_856=data.get("x12_856"),
                tolerances=data.get("tolerances"),
            )
            _metrics["three_way_matches"] += 1
            _record_dispute_metrics(res)
            return build_a2a_message_response(res, f"Completed 3-way match (status={res.get('status')}).", context_id=context_id)
        if skill == "audit-freight-bill" or "x12_210" in data:
            res = audit_freight_bill(
                x12_210=str(data.get("x12_210", "")),
                x12_204=data.get("x12_204"),
                x12_214=data.get("x12_214"),
                contract_rates=data.get("contract_rates"),
            )
            _metrics["freight_audits"] += 1
            _record_dispute_metrics(res)
            return build_a2a_message_response(res, f"Completed freight audit (status={res.get('status')}).", context_id=context_id)
        if skill == "generate-ack-997":
            res = generate_ack_997(str(data.get("raw_x12", raw_text)), overrides=data.get("overrides"))
            _metrics["acks_generated"] += 1
            return build_a2a_message_response(res, "Generated ANSI X12 997 Functional Acknowledgment.", context_id=context_id)
        if skill == "generate-dispute-824" or "audit_result" in data:
            res = generate_dispute_824(
                data.get("audit_result") or {},
                original_control_number=str(data.get("original_control_number", "0001")),
            )
            return build_a2a_message_response(res, "Generated ANSI X12 824 Application Advice dispute notice.", context_id=context_id)
        raw_x12 = data.get("raw_x12") if isinstance(data.get("raw_x12"), str) else raw_text
        if raw_x12:
            res = parse_x12(raw_x12)
            if not res.get("valid_envelope") and not res.get("transaction_sets"):
                return a2a_error_response(400, -32602, "Not a valid ANSI X12 payload.")
            _metrics["parses"] += 1
            return build_a2a_message_response(res, f"Parsed {len(res.get('transaction_sets', []))} ANSI X12 transaction set(s).", context_id=context_id)
        return a2a_error_response(400, -32602, "Provide 'raw_x12', 'x12_850'+'x12_810', 'x12_210', or 'audit_result'.")
    except ValueError as exc:
        return a2a_error_response(400, -32602, str(exc))


@app.get("/tasks/{task_id}")
def a2a_get_task(task_id: str) -> Any:
    """A2A v1.0 GetTask endpoint (stateless agent returns TaskNotFound -32001)."""
    return task_not_found_response(task_id)
