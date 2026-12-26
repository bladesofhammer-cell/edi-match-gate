"""Deterministic ANSI X12 matching, freight audit, 997 ACK, and 824 dispute engine.

100% pure Python standard library. Exact Decimal arithmetic rounded to 2 decimal
places using ROUND_HALF_UP. Zero network calls, zero LLM calls.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

try:
    from .edi_parser import TWO_PLACES, fmt_money, fmt_qty, parse_x12, to_decimal
except ImportError:
    from edi_parser import TWO_PLACES, fmt_money, fmt_qty, parse_x12, to_decimal

DEFAULT_TOLERANCES: dict[str, str] = {
    "price_abs": "0.01",
    "price_pct": "0.0",
    "qty_abs": "0",
    "total_abs": "0.02",
}

DEFAULT_CONTRACT_RATES: dict[str, Any] = {
    "max_linehaul": None,
    "free_detention_minutes": 120,
    "detention_rate_per_hour": None,
    "approved_accessorial_codes": [],
    "accessorial_caps": {},
}

DETENTION_CODES = frozenset({"DET", "405", "DTN"})
PICKUP_ARRIVE_CODES = frozenset({"X3"})
PICKUP_DEPART_CODES = frozenset({"AF", "CP"})
DELIVERY_ARRIVE_CODES = frozenset({"X1"})
DELIVERY_DEPART_CODES = frozenset({"D1", "CD"})

HUNDRED = Decimal("100")
SIXTY = Decimal("60")
ZERO = Decimal("0.00")
DEFAULT_MONEY_TOL = Decimal("0.02")


def _find_txn(parsed: dict[str, Any], txn_id: str) -> dict[str, Any] | None:
    """Return the first transaction set matching ``txn_id``."""
    for ts in parsed.get("transaction_sets", []):
        if ts.get("transaction_set_id") == txn_id:
            return ts
    return None


def _dec(value: Any, default: Decimal = ZERO) -> Decimal:
    """Convert any numeric-ish value to a Decimal quantized to 0.01."""
    d = to_decimal(value, implied_cents=False, quantize_to=TWO_PLACES)
    return default if d is None else d


def _dec_raw(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    """Convert any numeric-ish value to an unquantized Decimal (for quantities)."""
    d = to_decimal(value, implied_cents=False, quantize_to=None)
    return default if d is None else d


def _sanitize_x12_text(text: str, max_len: int = 80) -> str:
    """Strip X12 delimiters and control characters from generated message text."""
    cleaned = (
        str(text or "")
        .replace("*", " ")
        .replace("~", " ")
        .replace(":", "-")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len]


def _build_x12_envelope(
    *,
    gs_func_id: str,
    txn_id: str,
    body_segments: list[str],
    sender_id: str = "EDIMATCHGATE",
    receiver_id: str = "TRADINGPARTNER",
    control_number: str = "0001",
    isa_control: str = "000000001",
    gs_control: str = "1",
    version: str = "004010",
    elem_sep: str = "*",
    comp_sep: str = ":",
    seg_term: str = "~",
) -> str:
    """Build a spec-valid ANSI X12 interchange with exact 106-byte ISA and SE01."""
    now = datetime.utcnow()
    isa_date = now.strftime("%y%m%d")
    isa_time = now.strftime("%H%M")
    gs_date = now.strftime("%Y%m%d")
    gs_time = now.strftime("%H%M")

    s_id = _sanitize_x12_text(sender_id, 15).ljust(15)
    r_id = _sanitize_x12_text(receiver_id, 15).ljust(15)
    isa_ctrl_clean = "".join(ch for ch in str(isa_control) if ch.isdigit()) or "1"
    isa_ctrl_padded = isa_ctrl_clean[-9:].zfill(9)
    gs_ctrl_clean = "".join(ch for ch in str(gs_control) if ch.isdigit()) or "1"
    st_ctrl_clean = _sanitize_x12_text(control_number, 9) or "0001"
    if len(st_ctrl_clean) < 4:
        st_ctrl_clean = st_ctrl_clean.zfill(4)

    gs_sender = _sanitize_x12_text(sender_id, 15) or "EDIMATCHGATE"
    gs_receiver = _sanitize_x12_text(receiver_id, 15) or "TRADINGPARTNER"

    isa_seg = elem_sep.join(
        [
            "ISA",
            "00",
            "          ",
            "00",
            "          ",
            "ZZ",
            s_id,
            "ZZ",
            r_id,
            isa_date,
            isa_time,
            "U",
            "00401",
            isa_ctrl_padded,
            "0",
            "P",
            comp_sep,
        ]
    )
    gs_seg = elem_sep.join(
        ["GS", gs_func_id, gs_sender, gs_receiver, gs_date, gs_time, gs_ctrl_clean, "X", version]
    )
    st_seg = elem_sep.join(["ST", txn_id, st_ctrl_clean])
    txn_seg_count = 2 + len(body_segments)  # ST + body + SE
    se_seg = elem_sep.join(["SE", str(txn_seg_count), st_ctrl_clean])
    ge_seg = elem_sep.join(["GE", "1", gs_ctrl_clean])
    iea_seg = elem_sep.join(["IEA", "1", isa_ctrl_padded])

    all_segments = [isa_seg, gs_seg, st_seg, *body_segments, se_seg, ge_seg, iea_seg]
    return seg_term.join(all_segments) + seg_term


def _has_overlapping_product_id(line_a: dict[str, Any], line_b: dict[str, Any]) -> bool:
    """Return True if two lines share any qualifier/value product identifier."""
    ids_a = line_a.get("product_ids") or {}
    ids_b = line_b.get("product_ids") or {}
    for qual, val in ids_a.items():
        if qual in ids_b and ids_b[qual] == val:
            return True
    sku_a = str(line_a.get("sku") or "").strip()
    sku_b = str(line_b.get("sku") or "").strip()
    if sku_a and sku_b and sku_a == sku_b:
        return True
    return False


def match_po_asn_invoice(
    x12_850: str,
    x12_810: str,
    x12_856: str | None = None,
    tolerances: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform deterministic 2-way (850/810) or 3-way (850/856/810) EDI matching."""
    tol_cfg = dict(DEFAULT_TOLERANCES)
    if tolerances:
        for key, val in tolerances.items():
            if val is not None:
                tol_cfg[key] = val

    price_abs_tol = _dec(tol_cfg.get("price_abs"), Decimal("0.01"))
    price_pct_tol = _dec_raw(tol_cfg.get("price_pct"), Decimal("0"))
    qty_abs_tol = _dec_raw(tol_cfg.get("qty_abs"), Decimal("0"))
    total_abs_tol = _dec(tol_cfg.get("total_abs"), Decimal("0.02"))

    discrepancies: list[dict[str, Any]] = []
    line_matches: list[dict[str, Any]] = []
    fatal_error = False

    def _add_disc(
        code: str,
        message: str,
        *,
        severity: str = "ERROR",
        line_number: str | None = None,
        expected: str | None = None,
        actual: str | None = None,
        amount: Decimal | None = None,
    ) -> None:
        item: dict[str, Any] = {
            "code": code,
            "severity": severity,
            "message": message,
        }
        if line_number is not None:
            item["line_number"] = line_number
        if expected is not None:
            item["expected"] = expected
        if actual is not None:
            item["actual"] = actual
        if amount is not None:
            item["amount"] = fmt_money(amount)
        discrepancies.append(item)

    parsed_850 = parse_x12(x12_850)
    parsed_810 = parse_x12(x12_810)
    parsed_856 = parse_x12(x12_856) if x12_856 is not None else None

    txn_850 = _find_txn(parsed_850, "850")
    txn_810 = _find_txn(parsed_810, "810")
    txn_856 = _find_txn(parsed_856, "856") if parsed_856 is not None else None

    if not parsed_850["valid_envelope"]:
        fatal_error = True
        for err in parsed_850["envelope_errors"]:
            _add_disc("ENVELOPE_ERROR", f"850 envelope error: {err}")
    if not parsed_810["valid_envelope"]:
        fatal_error = True
        for err in parsed_810["envelope_errors"]:
            _add_disc("ENVELOPE_ERROR", f"810 envelope error: {err}")
    if parsed_856 is not None and not parsed_856["valid_envelope"]:
        fatal_error = True
        for err in parsed_856["envelope_errors"]:
            _add_disc("ENVELOPE_ERROR", f"856 envelope error: {err}")

    if txn_850 is None:
        fatal_error = True
        _add_disc("MISSING_TRANSACTION_SET", "No 850 (Purchase Order) transaction set found")
    if txn_810 is None:
        fatal_error = True
        _add_disc("MISSING_TRANSACTION_SET", "No 810 (Invoice) transaction set found")
    if x12_856 is not None and txn_856 is None:
        fatal_error = True
        _add_disc("MISSING_TRANSACTION_SET", "No 856 (ASN) transaction set found")

    if txn_850 is None or txn_810 is None:
        return {
            "status": "ERROR",
            "approved_for_payment": False,
            "po_number": txn_850["header"].get("po_number", "") if txn_850 else "",
            "invoice_number": txn_810["header"].get("invoice_number", "") if txn_810 else "",
            "asn_number": txn_856["header"].get("asn_number") if txn_856 else None,
            "summary": {
                "po_total": fmt_money(ZERO),
                "invoice_total": fmt_money(ZERO),
                "computed_invoice_total": fmt_money(ZERO),
                "variance_amount": fmt_money(ZERO),
                "discrepancy_count": len(discrepancies),
                "line_count": 0,
            },
            "line_matches": [],
            "discrepancies": discrepancies,
        }

    h_850 = txn_850["header"]
    h_810 = txn_810["header"]
    h_856 = txn_856["header"] if txn_856 else {}

    po_number = h_850.get("po_number", "")
    invoice_number = h_810.get("invoice_number", "")
    asn_number = h_856.get("asn_number") if txn_856 else None

    # Header cross-checks
    inv_po_num = h_810.get("po_number", "")
    if po_number and inv_po_num and po_number != inv_po_num:
        _add_disc(
            "PO_NUMBER_MISMATCH",
            f"Invoice PO number {inv_po_num} does not match PO {po_number}",
            expected=po_number,
            actual=inv_po_num,
        )

    if txn_856:
        asn_po_num = h_856.get("po_number", "")
        if po_number and asn_po_num and po_number != asn_po_num:
            _add_disc(
                "ASN_PO_NUMBER_MISMATCH",
                f"ASN PO number {asn_po_num} does not match PO {po_number}",
                expected=po_number,
                actual=asn_po_num,
            )

    cur_850 = h_850.get("currency")
    cur_810 = h_810.get("currency")
    if cur_850 and cur_810 and cur_850 != cur_810:
        _add_disc(
            "CURRENCY_MISMATCH",
            f"Currency mismatch: PO is {cur_850}, invoice is {cur_810}",
            expected=cur_850,
            actual=cur_810,
        )

    # Index lines and detect duplicate line numbers
    def _index_lines(lines: list[dict[str, Any]], doc_label: str) -> dict[str, dict[str, Any]]:
        indexed: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        for ln in lines:
            num = str(ln.get("line_number") or "").strip()
            if num in seen:
                _add_disc(
                    "DUPLICATE_LINE_NUMBER",
                    f"Duplicate line number {num} in {doc_label}",
                    line_number=num,
                )
            else:
                seen.add(num)
                indexed[num] = ln
        return indexed

    po_lines = _index_lines(txn_850["lines"], "850 PO")
    inv_lines = _index_lines(txn_810["lines"], "810 Invoice")
    asn_lines = _index_lines(txn_856["lines"], "856 ASN") if txn_856 else {}
    asn_by_sku: dict[str, dict[str, Any]] = {}
    if txn_856:
        for ln in txn_856["lines"]:
            sku = str(ln.get("sku") or "").strip()
            if sku and sku not in asn_by_sku:
                asn_by_sku[sku] = ln

    # Preserve ordered union of line numbers
    ordered_line_nums: list[str] = list(po_lines.keys())
    for num in inv_lines.keys():
        if num not in po_lines:
            ordered_line_nums.append(num)

    for num in ordered_line_nums:
        po_ln = po_lines.get(num)
        inv_ln = inv_lines.get(num)
        asn_ln = asn_lines.get(num) if txn_856 else None
        if txn_856 and asn_ln is None:
            ref_sku = (inv_ln or po_ln or {}).get("sku", "")
            if ref_sku and ref_sku in asn_by_sku:
                asn_ln = asn_by_sku[ref_sku]

        issues: list[str] = []

        po_qty = _dec_raw(po_ln.get("quantity")) if po_ln else None
        inv_qty = _dec_raw(inv_ln.get("quantity")) if inv_ln else None
        asn_qty = _dec_raw(asn_ln.get("shipped_qty")) if asn_ln else None

        po_price = _dec(po_ln.get("unit_price")) if po_ln else None
        inv_price = _dec(inv_ln.get("unit_price")) if inv_ln else None

        po_line_total = _dec(po_ln.get("line_total")) if po_ln else None
        inv_line_total = _dec(inv_ln.get("line_total")) if inv_ln else None

        po_uom = str(po_ln.get("uom") or "").upper() if po_ln else None
        inv_uom = str(inv_ln.get("uom") or "").upper() if inv_ln else None
        asn_uom = str(asn_ln.get("uom") or "").upper() if asn_ln else None

        if po_ln and not inv_ln:
            issues.append("MISSING_INVOICE_LINE")
            _add_disc(
                "MISSING_INVOICE_LINE",
                f"PO line {num} is missing from invoice",
                line_number=num,
                expected=fmt_qty(po_qty),
                actual="0",
                amount=po_line_total,
            )
        elif inv_ln and not po_ln:
            issues.append("EXTRA_INVOICE_LINE")
            _add_disc(
                "EXTRA_INVOICE_LINE",
                f"Invoice line {num} does not exist on PO {po_number}",
                line_number=num,
                expected="0",
                actual=fmt_qty(inv_qty),
                amount=inv_line_total,
            )
        elif po_ln and inv_ln:
            # SKU mismatch check
            if (
                (po_ln.get("sku") or inv_ln.get("sku"))
                and not _has_overlapping_product_id(po_ln, inv_ln)
            ):
                issues.append("SKU_MISMATCH")
                _add_disc(
                    "SKU_MISMATCH",
                    f"Line {num} SKU mismatch: PO={po_ln.get('sku')}, Invoice={inv_ln.get('sku')}",
                    line_number=num,
                    expected=po_ln.get("sku", ""),
                    actual=inv_ln.get("sku", ""),
                )

            # Quantity vs PO check
            assert po_qty is not None and inv_qty is not None
            qty_diff_po = abs(inv_qty - po_qty)
            if qty_diff_po > qty_abs_tol:
                issues.append("QTY_MISMATCH_PO")
                amt_impact = (inv_qty - po_qty) * (po_price or ZERO)
                _add_disc(
                    "QTY_MISMATCH_PO",
                    f"Line {num} billed qty {fmt_qty(inv_qty)} differs from PO qty {fmt_qty(po_qty)}",
                    line_number=num,
                    expected=fmt_qty(po_qty),
                    actual=fmt_qty(inv_qty),
                    amount=amt_impact.quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
                )

            # Quantity vs ASN check (3-way match)
            if txn_856:
                if asn_ln is None:
                    issues.append("MISSING_ASN_LINE")
                    _add_disc(
                        "MISSING_ASN_LINE",
                        f"Line {num} billed on invoice is missing from ASN {asn_number or ''}".strip(),
                        line_number=num,
                        expected="0",
                        actual=fmt_qty(inv_qty),
                        amount=inv_line_total,
                    )
                else:
                    assert asn_qty is not None
                    if abs(inv_qty - asn_qty) > qty_abs_tol:
                        issues.append("QTY_MISMATCH_ASN")
                        amt_impact = (inv_qty - asn_qty) * (inv_price or ZERO)
                        _add_disc(
                            "QTY_MISMATCH_ASN",
                            f"Line {num} billed qty {fmt_qty(inv_qty)} differs from ASN shipped qty {fmt_qty(asn_qty)}",
                            line_number=num,
                            expected=fmt_qty(asn_qty),
                            actual=fmt_qty(inv_qty),
                            amount=amt_impact.quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
                        )
                    if po_uom and asn_uom and asn_uom != po_uom:
                        issues.append("UOM_MISMATCH_ASN")
                        _add_disc(
                            "UOM_MISMATCH_ASN",
                            f"Line {num} ASN UoM {asn_uom} differs from PO UoM {po_uom}",
                            line_number=num,
                            expected=po_uom,
                            actual=asn_uom,
                        )

            # Unit price variance check
            assert po_price is not None and inv_price is not None
            price_diff = abs(inv_price - po_price)
            pct_allowed = (abs(po_price) * price_pct_tol / HUNDRED).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            allowed_price_drift = max(price_abs_tol, pct_allowed)
            if price_diff > allowed_price_drift:
                issues.append("PRICE_VARIANCE")
                amt_impact = ((inv_price - po_price) * inv_qty).quantize(
                    TWO_PLACES, rounding=ROUND_HALF_UP
                )
                _add_disc(
                    "PRICE_VARIANCE",
                    f"Line {num} unit price {fmt_money(inv_price)} differs from PO price {fmt_money(po_price)}",
                    line_number=num,
                    expected=fmt_money(po_price),
                    actual=fmt_money(inv_price),
                    amount=amt_impact,
                )

            # UoM mismatch check
            if po_uom and inv_uom and po_uom != inv_uom:
                issues.append("UOM_MISMATCH")
                _add_disc(
                    "UOM_MISMATCH",
                    f"Line {num} invoice UoM {inv_uom} differs from PO UoM {po_uom}",
                    line_number=num,
                    expected=po_uom,
                    actual=inv_uom,
                )

        line_matches.append(
            {
                "line_number": num,
                "sku": (inv_ln or po_ln or {}).get("sku", ""),
                "po_qty": fmt_qty(po_qty) if po_qty is not None else None,
                "asn_qty": fmt_qty(asn_qty) if asn_qty is not None else None,
                "invoice_qty": fmt_qty(inv_qty) if inv_qty is not None else None,
                "po_uom": po_uom,
                "invoice_uom": inv_uom,
                "po_unit_price": fmt_money(po_price) if po_price is not None else None,
                "invoice_unit_price": fmt_money(inv_price) if inv_price is not None else None,
                "po_line_total": fmt_money(po_line_total) if po_line_total is not None else None,
                "invoice_line_total": fmt_money(inv_line_total) if inv_line_total is not None else None,
                "status": "MATCH" if not issues else "DISCREPANCY",
                "issues": issues,
            }
        )

    # Totals checks
    po_total = _dec(txn_850["totals"].get("po_total"))
    computed_inv_total = _dec(txn_810["totals"].get("computed_invoice_total"))
    tds_total = to_decimal(txn_810["totals"].get("tds_total"), implied_cents=False)
    invoice_total = tds_total if tds_total is not None else computed_inv_total

    if tds_total is not None and abs(tds_total - computed_inv_total) > total_abs_tol:
        _add_disc(
            "INVOICE_TOTAL_MATH_ERROR",
            f"Invoice TDS total {fmt_money(tds_total)} does not equal computed total {fmt_money(computed_inv_total)}",
            expected=fmt_money(computed_inv_total),
            actual=fmt_money(tds_total),
            amount=(tds_total - computed_inv_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
        )

    variance = (invoice_total - po_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if abs(variance) > total_abs_tol:
        _add_disc(
            "TOTAL_VARIANCE",
            f"Invoice total {fmt_money(invoice_total)} differs from PO total {fmt_money(po_total)} by {fmt_money(variance)}",
            expected=fmt_money(po_total),
            actual=fmt_money(invoice_total),
            amount=variance,
        )

    if fatal_error:
        status = "ERROR"
    elif discrepancies:
        status = "DISCREPANCY"
    else:
        status = "MATCH"

    return {
        "status": status,
        "approved_for_payment": len(discrepancies) == 0,
        "po_number": po_number,
        "invoice_number": invoice_number,
        "asn_number": asn_number,
        "summary": {
            "po_total": fmt_money(po_total),
            "invoice_total": fmt_money(invoice_total),
            "computed_invoice_total": fmt_money(computed_inv_total),
            "variance_amount": fmt_money(variance),
            "discrepancy_count": len(discrepancies),
            "line_count": len(line_matches),
        },
        "line_matches": line_matches,
        "discrepancies": discrepancies,
    }


def _calculate_detention(
    timestamps: list[dict[str, Any]],
    free_detention_minutes: int,
    detention_rate_per_hour: Decimal | None,
) -> tuple[int, int, Decimal, Decimal]:
    """Calculate total wait minutes, billable minutes, billable hours, and approved amount.

    Pairs pickup arrival (X3) with pickup departure (AF/CP) and delivery arrival (X1)
    with delivery departure (D1/CD). Applies ``free_detention_minutes`` per stop pair.
    """
    parsed_events: list[tuple[datetime, str]] = []
    for ts in timestamps:
        iso = ts.get("iso_timestamp")
        code = str(ts.get("status_code") or "").upper()
        if not iso or not code:
            continue
        try:
            dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S")
            parsed_events.append((dt, code))
        except ValueError:
            continue

    parsed_events.sort(key=lambda pair: pair[0])

    total_wait_min = 0
    total_billable_min = 0

    def _pair_stops(arrive_codes: frozenset[str], depart_codes: frozenset[str]) -> None:
        nonlocal total_wait_min, total_billable_min
        arrive_dt: datetime | None = None
        for dt, code in parsed_events:
            if code in arrive_codes and arrive_dt is None:
                arrive_dt = dt
            elif code in depart_codes and arrive_dt is not None:
                delta_min = int((dt - arrive_dt).total_seconds() // 60)
                if delta_min > 0:
                    total_wait_min += delta_min
                    billable = max(0, delta_min - max(0, free_detention_minutes))
                    total_billable_min += billable
                arrive_dt = None

    _pair_stops(PICKUP_ARRIVE_CODES, PICKUP_DEPART_CODES)
    _pair_stops(DELIVERY_ARRIVE_CODES, DELIVERY_DEPART_CODES)

    billable_hours = (Decimal(total_billable_min) / SIXTY).quantize(
        TWO_PLACES, rounding=ROUND_HALF_UP
    )
    if detention_rate_per_hour is not None:
        approved_amount = (billable_hours * detention_rate_per_hour).quantize(
            TWO_PLACES, rounding=ROUND_HALF_UP
        )
    else:
        approved_amount = ZERO

    return total_wait_min, total_billable_min, billable_hours, approved_amount


def audit_freight_bill(
    x12_210: str,
    x12_204: str | None = None,
    x12_214: str | None = None,
    contract_rates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit a freight invoice (210) against optional tender (204), status (214), and contract rates."""
    rates_cfg = dict(DEFAULT_CONTRACT_RATES)
    if contract_rates:
        rates_cfg.update(contract_rates)

    max_linehaul = (
        _dec(rates_cfg["max_linehaul"]) if rates_cfg.get("max_linehaul") is not None else None
    )
    free_detention_minutes = int(rates_cfg.get("free_detention_minutes", 120))
    detention_rate_per_hour = (
        _dec(rates_cfg["detention_rate_per_hour"])
        if rates_cfg.get("detention_rate_per_hour") is not None
        else None
    )
    approved_codes = {
        str(c).strip().upper()
        for c in (rates_cfg.get("approved_accessorial_codes") or [])
        if str(c).strip()
    }
    accessorial_caps: dict[str, Decimal] = {}
    for code, cap in (rates_cfg.get("accessorial_caps") or {}).items():
        if cap is not None:
            accessorial_caps[str(code).strip().upper()] = _dec(cap)

    discrepancies: list[dict[str, Any]] = []
    accessorial_audit: list[dict[str, Any]] = []
    fatal_error = False

    def _add_disc(
        code: str,
        message: str,
        *,
        severity: str = "ERROR",
        charge_code: str | None = None,
        expected: str | None = None,
        actual: str | None = None,
        amount: Decimal | None = None,
    ) -> None:
        item: dict[str, Any] = {
            "code": code,
            "severity": severity,
            "message": message,
        }
        if charge_code is not None:
            item["charge_code"] = charge_code
        if expected is not None:
            item["expected"] = expected
        if actual is not None:
            item["actual"] = actual
        if amount is not None:
            item["amount"] = fmt_money(amount)
        discrepancies.append(item)

    parsed_210 = parse_x12(x12_210)
    parsed_204 = parse_x12(x12_204) if x12_204 is not None else None
    parsed_214 = parse_x12(x12_214) if x12_214 is not None else None

    txn_210 = _find_txn(parsed_210, "210")
    txn_204 = _find_txn(parsed_204, "204") if parsed_204 is not None else None
    txn_214 = _find_txn(parsed_214, "214") if parsed_214 is not None else None

    if not parsed_210["valid_envelope"]:
        fatal_error = True
        for err in parsed_210["envelope_errors"]:
            _add_disc("ENVELOPE_ERROR", f"210 envelope error: {err}")
    if parsed_204 is not None and not parsed_204["valid_envelope"]:
        fatal_error = True
        for err in parsed_204["envelope_errors"]:
            _add_disc("ENVELOPE_ERROR", f"204 envelope error: {err}")
    if parsed_214 is not None and not parsed_214["valid_envelope"]:
        fatal_error = True
        for err in parsed_214["envelope_errors"]:
            _add_disc("ENVELOPE_ERROR", f"214 envelope error: {err}")

    if txn_210 is None:
        fatal_error = True
        _add_disc("MISSING_TRANSACTION_SET", "No 210 (Freight Invoice) transaction set found")
    if x12_204 is not None and txn_204 is None:
        fatal_error = True
        _add_disc("MISSING_TRANSACTION_SET", "No 204 (Freight Tender) transaction set found")
    if x12_214 is not None and txn_214 is None:
        fatal_error = True
        _add_disc("MISSING_TRANSACTION_SET", "No 214 (Carrier Status) transaction set found")

    if txn_210 is None:
        return {
            "status": "ERROR",
            "approved_for_payment": False,
            "pro_number": "",
            "shipment_id": None,
            "summary": {
                "billed_total": fmt_money(ZERO),
                "approved_total": fmt_money(ZERO),
                "total_disputed": fmt_money(ZERO),
                "unauthorized_accessorial_count": 0,
                "detention_minutes": 0,
                "detention_billable_hours": fmt_money(ZERO),
                "detention_approved_amount": fmt_money(ZERO),
                "discrepancy_count": len(discrepancies),
            },
            "accessorial_audit": [],
            "discrepancies": discrepancies,
        }

    h_210 = txn_210["header"]
    h_204 = txn_204["header"] if txn_204 else {}
    h_214 = txn_214["header"] if txn_214 else {}

    pro_number = h_210.get("pro_number", "")
    shipment_id = h_210.get("shipment_id") or h_204.get("shipment_id") or h_214.get("shipment_id") or None

    if txn_204 and h_210.get("shipment_id") and h_204.get("shipment_id"):
        if h_210["shipment_id"] != h_204["shipment_id"]:
            _add_disc(
                "SHIPMENT_ID_MISMATCH",
                f"210 shipment ID {h_210['shipment_id']} does not match 204 tender {h_204['shipment_id']}",
                expected=h_204["shipment_id"],
                actual=h_210["shipment_id"],
            )

    # Calculate deterministic detention from 214 timestamps
    detention_minutes = 0
    detention_billable_hours = ZERO
    detention_approved_amount = ZERO
    if txn_214:
        detention_minutes, _, detention_billable_hours, detention_approved_amount = _calculate_detention(
            txn_214["timestamps"], free_detention_minutes, detention_rate_per_hour
        )

    # Linehaul audit
    billed_linehaul = _dec(txn_210["totals"].get("linehaul_total"))
    linehaul_overage = ZERO

    if txn_204:
        tender_lh = _dec(txn_204["totals"].get("linehaul_total"))
        if tender_lh == ZERO:
            tender_lh = _dec(txn_204["totals"].get("total_charge"))
        if tender_lh > ZERO and billed_linehaul > tender_lh + DEFAULT_MONEY_TOL:
            diff = (billed_linehaul - tender_lh).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
            linehaul_overage = max(linehaul_overage, diff)
            _add_disc(
                "LINEHAUL_EXCEEDS_TENDER",
                f"Billed linehaul {fmt_money(billed_linehaul)} exceeds 204 tender {fmt_money(tender_lh)}",
                expected=fmt_money(tender_lh),
                actual=fmt_money(billed_linehaul),
                amount=diff,
            )

    if max_linehaul is not None and billed_linehaul > max_linehaul + DEFAULT_MONEY_TOL:
        diff = (billed_linehaul - max_linehaul).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        linehaul_overage = max(linehaul_overage, diff)
        _add_disc(
            "LINEHAUL_EXCEEDS_CONTRACT_CAP",
            f"Billed linehaul {fmt_money(billed_linehaul)} exceeds contract max {fmt_money(max_linehaul)}",
            expected=fmt_money(max_linehaul),
            actual=fmt_money(billed_linehaul),
            amount=diff,
        )

    approved_linehaul = max(ZERO, (billed_linehaul - linehaul_overage).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))

    # Accessorial audit
    seen_codes: set[str] = set()
    unauthorized_count = 0
    approved_acc_total = ZERO

    for acc in txn_210["accessorials"]:
        code = str(acc.get("code") or "").strip().upper()
        desc = str(acc.get("description") or "").strip()
        source = str(acc.get("source") or "L1")
        indicator = str(acc.get("indicator") or "C").upper()
        raw_amt = _dec(acc.get("amount"))
        billed_amt = -raw_amt if indicator == "A" else raw_amt

        approved_amt = billed_amt
        disputed_amt = ZERO
        acc_status = "APPROVED"
        reason = "Approved"

        if billed_amt < ZERO:
            # Allowance / credit reduces the invoice total.
            acc_status = "APPROVED"
            reason = "Allowance/credit applied"
        elif code in seen_codes:
            acc_status = "DUPLICATE"
            approved_amt = ZERO
            disputed_amt = billed_amt
            reason = f"Duplicate charge code {code} on invoice"
            _add_disc(
                "DUPLICATE_ACCESSORIAL_CODE",
                f"Duplicate accessorial charge code {code} ({fmt_money(billed_amt)})",
                charge_code=code,
                expected="0.00",
                actual=fmt_money(billed_amt),
                amount=disputed_amt,
            )
        elif code not in approved_codes:
            acc_status = "UNAUTHORIZED"
            unauthorized_count += 1
            approved_amt = ZERO
            disputed_amt = billed_amt
            reason = f"Accessorial code {code} is not authorized"
            _add_disc(
                "UNAUTHORIZED_ACCESSORIAL",
                f"Unauthorized accessorial code {code} billed for {fmt_money(billed_amt)}",
                charge_code=code,
                expected="0.00",
                actual=fmt_money(billed_amt),
                amount=disputed_amt,
            )
        else:
            # Authorized code: apply detention timestamp check if applicable.
            if code in DETENTION_CODES and txn_214 is not None and detention_rate_per_hour is not None:
                if billed_amt > detention_approved_amount + DEFAULT_MONEY_TOL:
                    acc_status = "OVERBILLED"
                    approved_amt = detention_approved_amount
                    disputed_amt = (billed_amt - approved_amt).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
                    reason = (
                        f"Detention exceeds 214 timestamp-verified amount "
                        f"({fmt_money(detention_billable_hours)} hrs @ {fmt_money(detention_rate_per_hour)}/hr)"
                    )
                    _add_disc(
                        "DETENTION_OVERBILLED",
                        (
                            f"Detention {code} billed {fmt_money(billed_amt)} exceeds verified "
                            f"{fmt_money(detention_approved_amount)} ({fmt_money(detention_billable_hours)} billable hrs)"
                        ),
                        charge_code=code,
                        expected=fmt_money(detention_approved_amount),
                        actual=fmt_money(billed_amt),
                        amount=disputed_amt,
                    )
                else:
                    reason = (
                        f"Verified against 214 timestamps ({fmt_money(detention_billable_hours)} billable hrs)"
                    )

            # Apply explicit per-code dollar cap if configured.
            if code in accessorial_caps and approved_amt > accessorial_caps[code] + DEFAULT_MONEY_TOL:
                cap = accessorial_caps[code]
                extra_disputed = (approved_amt - cap).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
                approved_amt = cap
                disputed_amt = (billed_amt - approved_amt).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
                acc_status = "OVER_CAP"
                reason = f"Exceeds contract cap of {fmt_money(cap)}"
                _add_disc(
                    "ACCESSORIAL_OVER_CAP",
                    f"Accessorial {code} billed {fmt_money(billed_amt)} exceeds contract cap {fmt_money(cap)}",
                    charge_code=code,
                    expected=fmt_money(cap),
                    actual=fmt_money(billed_amt),
                    amount=extra_disputed,
                )

        if billed_amt >= ZERO:
            seen_codes.add(code)

        approved_acc_total += approved_amt
        accessorial_audit.append(
            {
                "code": code,
                "description": desc,
                "source": source,
                "billed_amount": fmt_money(billed_amt),
                "approved_amount": fmt_money(approved_amt),
                "disputed_amount": fmt_money(disputed_amt),
                "status": acc_status,
                "reason": reason,
            }
        )

    # Total math checks
    b3_total = to_decimal(txn_210["totals"].get("b3_total"), implied_cents=False)
    l3_total = to_decimal(txn_210["totals"].get("l3_total"), implied_cents=False)
    computed_total = _dec(txn_210["totals"].get("computed_total"))
    billed_total = l3_total if l3_total is not None else (b3_total if b3_total is not None else computed_total)

    if b3_total is not None and l3_total is not None and abs(b3_total - l3_total) > DEFAULT_MONEY_TOL:
        _add_disc(
            "HEADER_TOTAL_MISMATCH",
            f"B307 net amount {fmt_money(b3_total)} does not match L305 total {fmt_money(l3_total)}",
            expected=fmt_money(l3_total),
            actual=fmt_money(b3_total),
            amount=(b3_total - l3_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
        )

    if abs(billed_total - computed_total) > DEFAULT_MONEY_TOL:
        _add_disc(
            "TOTAL_MATH_ERROR",
            f"Billed total {fmt_money(billed_total)} does not equal sum of linehaul + accessorials {fmt_money(computed_total)}",
            expected=fmt_money(computed_total),
            actual=fmt_money(billed_total),
            amount=(billed_total - computed_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP),
        )

    approved_total = (approved_linehaul + approved_acc_total).quantize(
        TWO_PLACES, rounding=ROUND_HALF_UP
    )
    total_disputed = max(ZERO, (billed_total - approved_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))

    if fatal_error:
        status = "ERROR"
    elif discrepancies:
        status = "DISPUTE"
    else:
        status = "APPROVED"

    return {
        "status": status,
        "approved_for_payment": len(discrepancies) == 0,
        "pro_number": pro_number,
        "shipment_id": shipment_id,
        "summary": {
            "billed_total": fmt_money(billed_total),
            "approved_total": fmt_money(approved_total),
            "total_disputed": fmt_money(total_disputed),
            "unauthorized_accessorial_count": unauthorized_count,
            "detention_minutes": detention_minutes,
            "detention_billable_hours": fmt_money(detention_billable_hours),
            "detention_approved_amount": fmt_money(detention_approved_amount),
            "discrepancy_count": len(discrepancies),
        },
        "accessorial_audit": accessorial_audit,
        "discrepancies": discrepancies,
    }


def generate_ack_997(
    raw_x12: str,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a spec-valid ANSI X12 997 Functional Acknowledgment."""
    opts = overrides or {}
    parsed = parse_x12(raw_x12)
    txns = parsed.get("transaction_sets", [])
    errors: list[str] = list(parsed.get("envelope_errors", []))

    first_txn = txns[0] if txns else None
    txn_set_id = first_txn["transaction_set_id"] if first_txn else str(opts.get("transaction_set_id") or "")
    txn_ctrl = first_txn["control_number"] if first_txn else str(opts.get("control_number") or "0001")
    gs_func_id = (
        first_txn["header"].get("gs_functional_id") or "XX"
        if first_txn
        else str(opts.get("functional_id_code") or "XX")
    )
    gs_ctrl = parsed.get("gs_control_number") or "1"

    for ts in txns:
        errors.extend(ts.get("errors", []))

    # Deduplicate while preserving order
    deduped_errors = list(dict.fromkeys(errors))

    if opts.get("ack_code") in ("A", "E", "R"):
        ack_code = str(opts["ack_code"])
    elif not parsed["valid_envelope"] or not txns:
        ack_code = "R"
    elif deduped_errors:
        ack_code = "R"
    else:
        ack_code = "A"

    body: list[str] = [f"AK1*{gs_func_id}*{gs_ctrl}"]
    accepted_count = 0
    for ts in txns:
        ts_id = ts["transaction_set_id"] or "000"
        ts_ctrl = ts["control_number"] or "0001"
        ts_errors = ts.get("errors", [])
        if ack_code == "A" and not ts_errors:
            ts_ack = "A"
            accepted_count += 1
        elif ack_code == "E":
            ts_ack = "E"
            accepted_count += 1
        else:
            ts_ack = "R" if (ts_errors or not parsed["valid_envelope"] or ack_code == "R") else "A"
            if ts_ack in ("A", "E"):
                accepted_count += 1
        body.append(f"AK2*{ts_id}*{ts_ctrl}")
        if ts_ack == "R":
            body.append("AK5*R*5")
        else:
            body.append(f"AK5*{ts_ack}")

    if not txns:
        body.append(f"AK2*{txn_set_id or '000'}*{txn_ctrl}")
        body.append("AK5*R*1")

    included_count = max(len(txns), 1)
    body.append(f"AK9*{ack_code}*{included_count}*{len(txns)}*{accepted_count}")

    orig_header = first_txn["header"] if first_txn else {}
    sender_id = str(opts.get("sender_id") or orig_header.get("receiver_id") or "EDIMATCHGATE")
    receiver_id = str(opts.get("receiver_id") or orig_header.get("sender_id") or "TRADINGPARTNER")
    out_ctrl = str(opts.get("ack_control_number") or "0001")

    raw_997 = _build_x12_envelope(
        gs_func_id="FA",
        txn_id="997",
        body_segments=body,
        sender_id=sender_id,
        receiver_id=receiver_id,
        control_number=out_ctrl,
        isa_control=str(opts.get("isa_control_number") or "000000997"),
        gs_control=str(opts.get("gs_control_number") or "997"),
    )

    return {
        "ack_code": ack_code,
        "raw_x12_997": raw_997,
        "transaction_set_id": txn_set_id,
        "control_number": txn_ctrl,
        "errors": deduped_errors,
    }


def generate_dispute_824(
    audit_result: dict[str, Any],
    original_control_number: str = "0001",
) -> dict[str, Any]:
    """Generate a spec-valid ANSI X12 824 Application Advice for approvals or disputes."""
    discrepancies = list(audit_result.get("discrepancies") or [])
    discrepancy_count = len(discrepancies)
    summary = audit_result.get("summary") or {}

    if "total_disputed" in summary:
        total_disputed_dec = _dec(summary["total_disputed"])
    elif "variance_amount" in summary:
        total_disputed_dec = abs(_dec(summary["variance_amount"]))
    else:
        total_disputed_dec = sum(
            (abs(_dec(d.get("amount"))) for d in discrepancies if d.get("amount") is not None),
            ZERO,
        )
    total_disputed = fmt_money(total_disputed_dec)

    is_accepted = discrepancy_count == 0 and bool(audit_result.get("approved_for_payment"))
    status = "ACCEPTED" if is_accepted else "REJECTED_WITH_DISPUTES"
    oti_ack = "IA" if is_accepted else "IR"

    ref_id = (
        audit_result.get("invoice_number")
        or audit_result.get("pro_number")
        or audit_result.get("po_number")
        or original_control_number
    )
    ref_id_clean = _sanitize_x12_text(str(ref_id), 30) or "UNKNOWN"
    ctrl_clean = _sanitize_x12_text(str(original_control_number), 9) or "0001"
    now_str = datetime.utcnow().strftime("%Y%m%d")
    time_str = datetime.utcnow().strftime("%H%M")

    body: list[str] = [
        f"BGN*11*{ref_id_clean}*{now_str}*{time_str}",
        f"OTI*{oti_ack}*CN*{ref_id_clean}*****{ctrl_clean}",
        f"REF*ZZ*DISPUTED-{total_disputed}",
    ]

    if is_accepted:
        body.append("TED*000*ACCEPTED WITHOUT DISCREPANCIES")
    else:
        for idx, disc in enumerate(discrepancies, start=1):
            err_code = _sanitize_x12_text(str(disc.get("code") or f"ERR{idx}"), 3) or "ZZZ"
            msg = _sanitize_x12_text(str(disc.get("message") or "Discrepancy noted"), 60)
            amt_part = f" AMT {fmt_money(_dec(disc['amount']))}" if disc.get("amount") is not None else ""
            full_msg = _sanitize_x12_text(f"{disc.get('code', 'DISC')}-{msg}{amt_part}", 60)
            body.append(f"TED*{err_code}*{full_msg}")

    raw_824 = _build_x12_envelope(
        gs_func_id="AG",
        txn_id="824",
        body_segments=body,
        sender_id="EDIMATCHGATE",
        receiver_id="TRADINGPARTNER",
        control_number=ctrl_clean,
        isa_control="000000824",
        gs_control="824",
    )

    return {
        "status": status,
        "raw_x12_824": raw_824,
        "discrepancy_count": discrepancy_count,
        "total_disputed": total_disputed,
    }
