"""Zero-dependency pure-stdlib stdio MCP server for EDI Match Gate.

Speaks JSON-RPC 2.0 over stdin/stdout so Claude Desktop, Cursor, Antigravity,
Glama, and other MCP clients can parse ANSI X12, run 3-way PO/ASN/Invoice
matching, audit freight bills, and generate 997/824 responses with zero external
dependencies and zero LLM calls.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

from edi_parser import parse_x12
from matcher import (
    audit_freight_bill,
    generate_ack_997,
    generate_dispute_824,
    match_po_asn_invoice,
)

SERVER_NAME = "edi-match-gate"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "parse_x12",
        "description": "Parse a raw ANSI X12 document (850, 856, 810, 204, 214, 210, 997, 824, etc.) into structured envelopes, segments, and delimiters.",
        "inputSchema": {
            "type": "object",
            "required": ["raw_x12"],
            "properties": {
                "raw_x12": {"type": "string", "description": "Raw ANSI X12 document string."},
            },
        },
    },
    {
        "name": "match_po_asn_invoice",
        "description": "Perform deterministic 3-way PO/ASN/Invoice matching using ANSI X12 850, optional 856, and 810 with configurable tolerances.",
        "inputSchema": {
            "type": "object",
            "required": ["x12_850", "x12_810"],
            "properties": {
                "x12_850": {"type": "string", "description": "ANSI X12 850 Purchase Order."},
                "x12_810": {"type": "string", "description": "ANSI X12 810 Invoice."},
                "x12_856": {"type": "string", "description": "Optional ANSI X12 856 Advance Ship Notice (ASN)."},
                "tolerances": {"type": "object", "description": "Optional price, quantity, or total variance tolerances."},
            },
        },
    },
    {
        "name": "audit_freight_bill",
        "description": "Audit an ANSI X12 210 Freight Invoice against optional 204 Load Tender, 214 Shipment Status, and contract rates.",
        "inputSchema": {
            "type": "object",
            "required": ["x12_210"],
            "properties": {
                "x12_210": {"type": "string", "description": "ANSI X12 210 Motor Carrier Freight Invoice."},
                "x12_204": {"type": "string", "description": "Optional ANSI X12 204 Motor Carrier Load Tender."},
                "x12_214": {"type": "string", "description": "Optional ANSI X12 214 Shipment Status Message."},
                "contract_rates": {"type": "object", "description": "Optional contracted linehaul and approved accessorial rates."},
            },
        },
    },
    {
        "name": "generate_ack_997",
        "description": "Generate an ANSI X12 997 Functional Acknowledgment for an inbound X12 interchange.",
        "inputSchema": {
            "type": "object",
            "required": ["raw_x12"],
            "properties": {
                "raw_x12": {"type": "string", "description": "Inbound ANSI X12 document string."},
                "overrides": {"type": "object", "description": "Optional overrides for control numbers or ack codes."},
            },
        },
    },
    {
        "name": "generate_dispute_824",
        "description": "Generate an ANSI X12 824 Application Advice dispute notice from a 3-way match or freight audit result.",
        "inputSchema": {
            "type": "object",
            "required": ["audit_result"],
            "properties": {
                "audit_result": {"type": "object", "description": "Result object from match_po_asn_invoice or audit_freight_bill."},
                "original_control_number": {"type": "string", "default": "0001", "description": "Control number of the disputed transaction."},
            },
        },
    },
]


def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "parse_x12":
        return parse_x12(args.get("raw_x12", ""))
    if name == "match_po_asn_invoice":
        return match_po_asn_invoice(
            x12_850=args.get("x12_850", ""),
            x12_810=args.get("x12_810", ""),
            x12_856=args.get("x12_856"),
            tolerances=args.get("tolerances"),
        )
    if name == "audit_freight_bill":
        return audit_freight_bill(
            x12_210=args.get("x12_210", ""),
            x12_204=args.get("x12_204"),
            x12_214=args.get("x12_214"),
            contract_rates=args.get("contract_rates"),
        )
    if name == "generate_ack_997":
        return generate_ack_997(
            raw_x12=args.get("raw_x12", ""),
            overrides=args.get("overrides"),
        )
    if name == "generate_dispute_824":
        return generate_dispute_824(
            audit_result=args.get("audit_result") or {},
            original_control_number=str(args.get("original_control_number", "0001")),
        )
    raise ValueError(f"Unknown tool: {name}")


def handle_message(msg: dict[str, Any]) -> Optional[dict[str, Any]]:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if msg_id is None:
        return None

    try:
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            args = params.get("arguments") or {}
            try:
                data = _call_tool(tool_name, args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                        "isError": True,
                    },
                }
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    except Exception as exc:
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32603, "message": str(exc)},
        }


def main() -> None:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
