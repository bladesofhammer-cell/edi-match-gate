"""Deterministic ANSI X12 EDI parser using 100% Python standard library.

Supports envelope validation (ISA/IEA, GS/GE, ST/SE), automatic delimiter
detection, implied 2-decimal N2 money conversion, and structured parsing for
850 (PO), 856 (ASN), 810 (Invoice), 204 (Freight Tender), 210 (Freight Invoice),
214 (Carrier Shipment Status), and 997 (Functional Acknowledgment).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

TWO_PLACES = Decimal("0.01")
HUNDRED = Decimal("100")

# Accessorial / non-linehaul codes commonly seen in X12 210 L108 elements.
LINEHAUL_CODES = frozenset({"", "FRT", "LH", "LHA", "400", "LINEHAUL", "BAS", "BASE"})
SKU_QUALIFIER_PRIORITY = ("VP", "SK", "BP", "IN", "UP", "EN", "MG", "PN")


def to_decimal(
    value: Any,
    *,
    implied_cents: bool = False,
    quantize_to: Decimal | None = TWO_PLACES,
) -> Decimal | None:
    """Parse an X12 numeric field into a Decimal without float rounding bugs.

    When ``implied_cents=True`` (for X12 N2 fields such as TDS01, B307, L104,
    L305, SAC05), values without a decimal point are divided by 100 while
    values containing a decimal point are parsed verbatim.
    """
    if value is None:
        return None
    if isinstance(value, Decimal):
        dec = value
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            if implied_cents and "." not in text:
                dec = Decimal(text) / HUNDRED
            else:
                dec = Decimal(text)
        except InvalidOperation:
            return None
    if quantize_to is not None:
        return dec.quantize(quantize_to, rounding=ROUND_HALF_UP)
    return dec


def fmt_money(value: Decimal | None) -> str:
    """Format a Decimal as a fixed 2-decimal string using ROUND_HALF_UP."""
    if value is None:
        return "0.00"
    return str(value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def fmt_qty(value: Decimal | None) -> str:
    """Format a quantity Decimal without unnecessary trailing fractional zeros."""
    if value is None:
        return "0"
    normalized = value.normalize()
    text = format(normalized, "f")
    return "0" if text in ("-0", "") else text


def _el(elements: list[str], index: int, default: str = "") -> str:
    """Safely fetch 1-based X12 element from a split segment list."""
    if index < len(elements):
        return elements[index].strip()
    return default


def _parse_product_pairs(elements: list[str], start_index: int) -> dict[str, str]:
    """Parse qualifier/ID pairs starting at ``start_index`` (e.g. PO106/07)."""
    ids: dict[str, str] = {}
    i = start_index
    while i + 1 < len(elements):
        qual = elements[i].strip().upper()
        val = elements[i + 1].strip()
        if qual and val:
            ids[qual] = val
        i += 2
    return ids


def _pick_sku(product_ids: dict[str, str]) -> str:
    """Select the most informative SKU from qualifier/ID pairs."""
    for qual in SKU_QUALIFIER_PRIORITY:
        if qual in product_ids:
            return product_ids[qual]
    for val in product_ids.values():
        return val
    return ""


def _parse_at7_iso_timestamp(date_str: str, time_str: str) -> str | None:
    """Convert X12 YYYYMMDD date and HHMM[SS] time strings into ISO-8601."""
    d = date_str.strip()
    t = time_str.strip()
    if not d or not t:
        return None
    try:
        if len(d) == 8 and len(t) == 4:
            dt = datetime.strptime(f"{d}{t}", "%Y%m%d%H%M")
        elif len(d) == 8 and len(t) == 6:
            dt = datetime.strptime(f"{d}{t}", "%Y%m%d%H%M%S")
        elif len(d) == 6 and len(t) == 4:
            dt = datetime.strptime(f"{d}{t}", "%y%m%d%H%M")
        elif len(d) == 6 and len(t) == 6:
            dt = datetime.strptime(f"{d}{t}", "%y%m%d%H%M%S")
        else:
            return None
        return dt.strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def _detect_delimiters(raw: str) -> tuple[dict[str, str], list[str], bool]:
    """Auto-detect X12 element, component, and segment delimiters from ISA."""
    errors: list[str] = []
    if not raw.startswith("ISA"):
        errors.append("Missing ISA interchange header segment")
        seg_delim = "~" if "~" in raw else ("\n" if "\n" in raw else "~")
        elem_delim = "*"
        comp_delim = ":"
        return (
            {"element": elem_delim, "component": comp_delim, "segment": seg_delim},
            errors,
            False,
        )

    if len(raw) < 4:
        errors.append("ISA header is truncated")
        return {"element": "*", "component": ":", "segment": "~"}, errors, False

    elem_delim = raw[3]
    comp_delim = ":"
    seg_delim = "~"

    # Find the 16th element separator (before ISA16 component separator).
    sep_positions: list[int] = []
    idx = 3
    while len(sep_positions) < 16 and idx < len(raw):
        found = raw.find(elem_delim, idx)
        if found == -1:
            break
        sep_positions.append(found)
        idx = found + 1

    # Standard fixed-width X12 ISA has 106 characters (16th separator at index 103).
    if len(raw) >= 106 and len(sep_positions) == 16 and sep_positions[15] == 103:
        comp_delim = raw[104]
        if raw[105] == "\r" and len(raw) > 106 and raw[106] == "\n":
            seg_delim = "\r\n"
        else:
            seg_delim = raw[105]
    elif len(sep_positions) == 16:
        pos16 = sep_positions[15]
        if pos16 + 2 < len(raw):
            comp_delim = raw[pos16 + 1]
            if raw[pos16 + 2] == "\r" and pos16 + 3 < len(raw) and raw[pos16 + 3] == "\n":
                seg_delim = "\r\n"
            else:
                seg_delim = raw[pos16 + 2]
        else:
            errors.append("ISA header is truncated before segment terminator")
    else:
        errors.append(
            f"Malformed ISA header: expected 16 element separators, found {len(sep_positions)}"
        )
        if "~" in raw:
            seg_delim = "~"
        elif "\n" in raw:
            seg_delim = "\n"

    if seg_delim == elem_delim:
        errors.append("Invalid delimiters: segment terminator equals element separator")

    return (
        {"element": elem_delim, "component": comp_delim, "segment": seg_delim},
        errors,
        True,
    )


def _split_segments(raw: str, seg_delim: str, elem_delim: str) -> list[list[str]]:
    """Split raw X12 text into tokenized segments."""
    if seg_delim == "\r\n":
        chunks = raw.replace("\r\n", "\n").split("\n")
    elif seg_delim in ("\n", "\r"):
        chunks = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    else:
        chunks = raw.split(seg_delim)

    segments: list[list[str]] = []
    for chunk in chunks:
        cleaned = chunk.strip("\r\n")
        if seg_delim not in ("\n", "\r", "\r\n"):
            cleaned = cleaned.strip()
        if not cleaned:
            continue
        parts = cleaned.split(elem_delim)
        if parts and parts[0].strip():
            segments.append(parts)
    return segments


def _parse_transaction_body(
    txn_id: str,
    body_segments: list[list[str]],
    envelope_meta: dict[str, str],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], list[str]]:
    """Parse transaction-set body segments into structured dicts."""
    header: dict[str, Any] = {
        "sender_id": envelope_meta.get("sender_id", ""),
        "receiver_id": envelope_meta.get("receiver_id", ""),
        "gs_functional_id": envelope_meta.get("gs_functional_id", ""),
        "ref_numbers": {},
        "references": [],
        "parties": [],
    }
    lines: list[dict[str, Any]] = []
    accessorials: list[dict[str, Any]] = []
    timestamps: list[dict[str, Any]] = []
    totals: dict[str, Any] = {}
    errors: list[str] = []

    taxes: list[dict[str, str]] = []
    stops: list[dict[str, Any]] = []
    current_line: dict[str, Any] | None = None
    current_l0: dict[str, Any] | None = None
    last_at7: dict[str, Any] | None = None
    current_ak2: dict[str, Any] | None = None
    line_seq = 0

    for parts in body_segments:
        seg = parts[0].strip().upper()

        # --- Common segments ---
        if seg == "CUR":
            currency = _el(parts, 2)
            if currency:
                header["currency"] = currency.upper()
        elif seg == "N1":
            header["parties"].append(
                {
                    "entity_id_code": _el(parts, 1),
                    "name": _el(parts, 2),
                    "id_qualifier": _el(parts, 3),
                    "id": _el(parts, 4),
                }
            )
        elif seg == "REF":
            qual = _el(parts, 1).upper()
            val = _el(parts, 2)
            desc = _el(parts, 3)
            if qual:
                header["ref_numbers"][qual] = val
                header["references"].append({"qualifier": qual, "value": val, "description": desc})
        elif seg == "N9":
            qual = _el(parts, 1).upper()
            val = _el(parts, 2)
            desc = _el(parts, 3)
            if qual:
                header["ref_numbers"].setdefault(qual, val)
                header["references"].append({"qualifier": qual, "value": val, "description": desc})
        elif seg == "L11":
            val = _el(parts, 1)
            qual = _el(parts, 2).upper()
            desc = _el(parts, 3)
            if qual:
                header["ref_numbers"].setdefault(qual, val)
                header["references"].append({"qualifier": qual, "value": val, "description": desc})
        elif seg == "PRF":
            po_num = _el(parts, 1)
            if po_num and not header.get("po_number"):
                header["po_number"] = po_num
            if current_line is not None and po_num:
                current_line["po_number"] = po_num
        elif seg == "DTM":
            ts = {
                "qualifier": _el(parts, 1),
                "date": _el(parts, 2),
                "time": _el(parts, 3),
                "timezone": _el(parts, 4),
                "iso_timestamp": _parse_at7_iso_timestamp(_el(parts, 2), _el(parts, 3)),
            }
            timestamps.append(ts)
        elif seg == "PID":
            desc = _el(parts, 5)
            if current_line is not None and desc:
                current_line["description"] = desc
        elif seg == "CTT":
            count_raw = _el(parts, 1)
            if count_raw.isdigit():
                totals["ctt_line_count"] = int(count_raw)
            if _el(parts, 2):
                totals["ctt_hash_total"] = _el(parts, 2)
        elif seg == "SAC":
            indicator = _el(parts, 1).upper() or "C"
            code = _el(parts, 2).upper()
            amount_dec = to_decimal(_el(parts, 5), implied_cents=True)
            acc = {
                "indicator": indicator,
                "code": code,
                "amount": fmt_money(amount_dec),
                "description": _el(parts, 15) or _el(parts, 12),
                "source": "SAC",
            }
            accessorials.append(acc)
        elif seg == "TXI":
            tax_amt = to_decimal(_el(parts, 2), implied_cents=False)
            taxes.append(
                {
                    "tax_type": _el(parts, 1).upper(),
                    "amount": fmt_money(tax_amt),
                    "percent": _el(parts, 3),
                }
            )
        elif seg == "AMT":
            qual = _el(parts, 1).upper()
            amt = to_decimal(_el(parts, 2), implied_cents=False)
            if amt is not None:
                if qual == "TT" or "amt_total" not in totals:
                    totals["amt_total"] = fmt_money(amt)

        # --- 850 Purchase Order ---
        elif seg == "BEG":
            header["purpose_code"] = _el(parts, 1)
            header["po_type"] = _el(parts, 2)
            header["po_number"] = _el(parts, 3)
            header["release_number"] = _el(parts, 4)
            header["po_date"] = _el(parts, 5)
        elif seg == "PO1":
            line_seq += 1
            qty = to_decimal(_el(parts, 2), implied_cents=False, quantize_to=None)
            price = to_decimal(_el(parts, 4), implied_cents=False, quantize_to=TWO_PLACES)
            product_ids = _parse_product_pairs(parts, 6)
            line_total = (
                (qty * price).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
                if qty is not None and price is not None
                else Decimal("0.00")
            )
            current_line = {
                "line_number": _el(parts, 1) or str(line_seq),
                "quantity": fmt_qty(qty),
                "uom": _el(parts, 3).upper(),
                "unit_price": fmt_money(price),
                "basis_of_unit_price": _el(parts, 5),
                "product_ids": product_ids,
                "sku": _pick_sku(product_ids),
                "line_total": fmt_money(line_total),
                "description": "",
            }
            lines.append(current_line)

        # --- 856 Advance Ship Notice ---
        elif seg == "BSN":
            header["purpose_code"] = _el(parts, 1)
            header["asn_number"] = _el(parts, 2)
            header["ship_date"] = _el(parts, 3)
            header["ship_time"] = _el(parts, 4)
        elif seg == "LIN":
            line_seq += 1
            product_ids = _parse_product_pairs(parts, 2)
            current_line = {
                "line_number": _el(parts, 1) or str(line_seq),
                "product_ids": product_ids,
                "sku": _pick_sku(product_ids),
                "quantity": "0",
                "shipped_qty": "0",
                "uom": "",
                "po_number": header.get("po_number", ""),
            }
            lines.append(current_line)
        elif seg == "SN1":
            qty = to_decimal(_el(parts, 2), implied_cents=False, quantize_to=None)
            uom = _el(parts, 3).upper()
            if current_line is None or (
                txn_id == "856" and current_line.get("_has_sn1")
            ):
                line_seq += 1
                current_line = {
                    "line_number": _el(parts, 1) or str(line_seq),
                    "product_ids": {},
                    "sku": "",
                    "quantity": fmt_qty(qty),
                    "shipped_qty": fmt_qty(qty),
                    "uom": uom,
                    "po_number": header.get("po_number", ""),
                }
                lines.append(current_line)
            else:
                if _el(parts, 1) and not current_line.get("line_number"):
                    current_line["line_number"] = _el(parts, 1)
                current_line["quantity"] = fmt_qty(qty)
                current_line["shipped_qty"] = fmt_qty(qty)
                current_line["uom"] = uom
            current_line["_has_sn1"] = True

        # --- 810 Invoice ---
        elif seg == "BIG":
            header["invoice_date"] = _el(parts, 1)
            header["invoice_number"] = _el(parts, 2)
            header["po_date"] = _el(parts, 3)
            header["po_number"] = _el(parts, 4)
        elif seg == "IT1":
            line_seq += 1
            qty = to_decimal(_el(parts, 2), implied_cents=False, quantize_to=None)
            price = to_decimal(_el(parts, 4), implied_cents=False, quantize_to=TWO_PLACES)
            product_ids = _parse_product_pairs(parts, 6)
            line_total = (
                (qty * price).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
                if qty is not None and price is not None
                else Decimal("0.00")
            )
            current_line = {
                "line_number": _el(parts, 1) or str(line_seq),
                "quantity": fmt_qty(qty),
                "uom": _el(parts, 3).upper(),
                "unit_price": fmt_money(price),
                "basis_of_unit_price": _el(parts, 5),
                "product_ids": product_ids,
                "sku": _pick_sku(product_ids),
                "line_total": fmt_money(line_total),
                "description": "",
            }
            lines.append(current_line)
        elif seg == "TDS":
            tds1 = to_decimal(_el(parts, 1), implied_cents=True)
            if tds1 is not None:
                totals["tds_total"] = fmt_money(tds1)
            tds2 = to_decimal(_el(parts, 2), implied_cents=True)
            if tds2 is not None:
                totals["tds_subject_to_discount"] = fmt_money(tds2)

        # --- 204 Motor Carrier Load Tender ---
        elif seg == "B2":
            header["scac"] = _el(parts, 2).upper()
            header["shipment_id"] = _el(parts, 4)
            header["weight_unit"] = _el(parts, 5)
            header["payment_method"] = _el(parts, 6)
        elif seg == "B2A":
            header["purpose_code"] = _el(parts, 1)
        elif seg == "S5":
            stops.append(
                {
                    "stop_sequence": _el(parts, 1),
                    "stop_reason": _el(parts, 2),
                    "weight": _el(parts, 3),
                    "weight_unit": _el(parts, 4),
                    "lading_quantity": _el(parts, 5),
                }
            )
        elif seg == "G62":
            date_val = _el(parts, 2)
            time_val = _el(parts, 4)
            timestamps.append(
                {
                    "qualifier": _el(parts, 1),
                    "date": date_val,
                    "time_qualifier": _el(parts, 3),
                    "time": time_val,
                    "iso_timestamp": _parse_at7_iso_timestamp(date_val, time_val),
                }
            )

        # --- 210 Motor Carrier Freight Invoice ---
        elif seg == "B3":
            header["invoice_number"] = _el(parts, 2)
            header["pro_number"] = _el(parts, 2)
            header["shipment_id"] = _el(parts, 3)
            header["payment_method"] = _el(parts, 4)
            header["weight_unit"] = _el(parts, 5)
            header["invoice_date"] = _el(parts, 6)
            b3_amt = to_decimal(_el(parts, 7), implied_cents=True)
            if b3_amt is not None:
                totals["b3_total"] = fmt_money(b3_amt)
            header["correction_indicator"] = _el(parts, 8)
            header["delivery_date"] = _el(parts, 9)
            header["scac"] = _el(parts, 11).upper()
        elif seg == "L0":
            current_l0 = {
                "line_number": _el(parts, 1),
                "billed_qty": _el(parts, 2),
                "billed_qty_uom": _el(parts, 3),
                "weight": _el(parts, 4),
                "weight_qualifier": _el(parts, 5),
                "lading_qty": _el(parts, 8),
                "packaging": _el(parts, 9),
            }
        elif seg == "L1":
            line_seq += 1
            amt = to_decimal(_el(parts, 4), implied_cents=True)
            code = _el(parts, 8).upper()
            desc = _el(parts, 12)
            rate = _el(parts, 2)
            rate_qual = _el(parts, 3)
            is_linehaul = code in LINEHAUL_CODES
            entry = {
                "line_number": _el(parts, 1)
                or (current_l0["line_number"] if current_l0 and current_l0["line_number"] else str(line_seq)),
                "rate": rate,
                "rate_qualifier": rate_qual,
                "amount": fmt_money(amt),
                "code": code,
                "description": desc,
                "is_linehaul": is_linehaul,
            }
            if current_l0:
                entry["weight"] = current_l0.get("weight", "")
                entry["lading_qty"] = current_l0.get("lading_qty", "")
            lines.append(entry)
            if not is_linehaul:
                amt_val = amt if amt is not None else Decimal("0.00")
                accessorials.append(
                    {
                        "indicator": "C" if amt_val >= Decimal("0") else "A",
                        "code": code,
                        "amount": fmt_money(abs(amt_val)),
                        "description": desc,
                        "source": "L1",
                    }
                )
        elif seg == "L3":
            totals["weight"] = _el(parts, 1)
            totals["weight_qualifier"] = _el(parts, 2)
            totals["freight_rate"] = _el(parts, 3)
            totals["rate_qualifier"] = _el(parts, 4)
            l3_amt = to_decimal(_el(parts, 5), implied_cents=True)
            if l3_amt is not None:
                totals["l3_total"] = fmt_money(l3_amt)
            if _el(parts, 11):
                totals["lading_quantity"] = _el(parts, 11)

        # --- 214 Carrier Shipment Status ---
        elif seg == "B10":
            header["pro_number"] = _el(parts, 1)
            header["shipment_id"] = _el(parts, 2)
            header["scac"] = _el(parts, 3).upper()
        elif seg == "AT7":
            date_val = _el(parts, 5)
            time_val = _el(parts, 6)
            last_at7 = {
                "status_code": _el(parts, 1).upper(),
                "reason_code": _el(parts, 2).upper(),
                "appointment_status_code": _el(parts, 3).upper(),
                "appointment_reason_code": _el(parts, 4).upper(),
                "date": date_val,
                "time": time_val,
                "timezone": _el(parts, 7).upper(),
                "iso_timestamp": _parse_at7_iso_timestamp(date_val, time_val),
                "location": None,
            }
            timestamps.append(last_at7)
        elif seg == "MS1" and last_at7 is not None:
            last_at7["location"] = {
                "city": _el(parts, 1),
                "state": _el(parts, 2),
                "country": _el(parts, 3),
            }

        # --- 997 Functional Acknowledgment ---
        elif seg == "AK1":
            header["functional_id_code"] = _el(parts, 1)
            header["group_control_number"] = _el(parts, 2)
        elif seg == "AK2":
            current_ak2 = {
                "transaction_set_id": _el(parts, 1),
                "control_number": _el(parts, 2),
                "ack_code": "",
                "error_codes": [],
            }
            lines.append(current_ak2)
        elif seg == "AK3":
            errors.append(
                f"Segment error { _el(parts, 1) } at pos { _el(parts, 2) }: code { _el(parts, 4) }"
            )
        elif seg == "AK4":
            errors.append(
                f"Element error at pos { _el(parts, 1) }: code { _el(parts, 3) } ({ _el(parts, 4) })"
            )
        elif seg == "AK5":
            ack = _el(parts, 1).upper()
            err_codes = [_el(parts, i).upper() for i in range(2, len(parts)) if _el(parts, i)]
            if current_ak2 is not None:
                current_ak2["ack_code"] = ack
                current_ak2["error_codes"].extend(err_codes)
            if err_codes:
                errors.append(f"Transaction set ack {ack} with error codes: {', '.join(err_codes)}")
        elif seg == "AK9":
            header["group_ack_code"] = _el(parts, 1).upper()
            header["txns_included"] = _el(parts, 2)
            header["txns_received"] = _el(parts, 3)
            header["txns_accepted"] = _el(parts, 4)

    # Clean internal parser markers from lines.
    for ln in lines:
        ln.pop("_has_sn1", None)

    if stops:
        header["stops"] = stops
    if taxes:
        totals["taxes"] = taxes

    # Populate PRO/shipment fallbacks from references for freight docs.
    if txn_id == "210" and not header.get("pro_number"):
        header["pro_number"] = header["ref_numbers"].get("CN") or header["ref_numbers"].get("PRO", "")
    if txn_id in ("204", "210", "214") and not header.get("shipment_id"):
        header["shipment_id"] = header["ref_numbers"].get("BM") or header["ref_numbers"].get("SI", "")

    # Compute derived totals per transaction set type.
    if txn_id == "850":
        line_sum = sum(
            (to_decimal(ln.get("line_total"), implied_cents=False) or Decimal("0.00") for ln in lines),
            Decimal("0.00"),
        )
        charges = sum(
            (
                to_decimal(a.get("amount"), implied_cents=False) or Decimal("0.00")
                for a in accessorials
                if a.get("indicator", "C") != "A"
            ),
            Decimal("0.00"),
        )
        allowances = sum(
            (
                to_decimal(a.get("amount"), implied_cents=False) or Decimal("0.00")
                for a in accessorials
                if a.get("indicator") == "A"
            ),
            Decimal("0.00"),
        )
        computed = line_sum + charges - allowances
        totals["computed_line_total"] = fmt_money(line_sum)
        totals["charges_total"] = fmt_money(charges)
        totals["allowances_total"] = fmt_money(allowances)
        totals["po_total"] = totals.get("amt_total") or fmt_money(computed)

    elif txn_id == "856":
        shipped_sum = sum(
            (to_decimal(ln.get("shipped_qty"), implied_cents=False, quantize_to=None) or Decimal("0") for ln in lines),
            Decimal("0"),
        )
        totals["total_shipped_qty"] = fmt_qty(shipped_sum)

    elif txn_id == "810":
        line_sum = sum(
            (to_decimal(ln.get("line_total"), implied_cents=False) or Decimal("0.00") for ln in lines),
            Decimal("0.00"),
        )
        charges = sum(
            (
                to_decimal(a.get("amount"), implied_cents=False) or Decimal("0.00")
                for a in accessorials
                if a.get("indicator", "C") != "A"
            ),
            Decimal("0.00"),
        )
        allowances = sum(
            (
                to_decimal(a.get("amount"), implied_cents=False) or Decimal("0.00")
                for a in accessorials
                if a.get("indicator") == "A"
            ),
            Decimal("0.00"),
        )
        tax_sum = sum(
            (to_decimal(t.get("amount"), implied_cents=False) or Decimal("0.00") for t in taxes),
            Decimal("0.00"),
        )
        computed = line_sum + charges - allowances + tax_sum
        totals["computed_line_total"] = fmt_money(line_sum)
        totals["charges_total"] = fmt_money(charges)
        totals["allowances_total"] = fmt_money(allowances)
        totals["tax_total"] = fmt_money(tax_sum)
        totals["computed_invoice_total"] = fmt_money(computed)
        totals["invoice_total"] = totals.get("tds_total") or fmt_money(computed)

    elif txn_id in ("204", "210"):
        linehaul_sum = sum(
            (
                to_decimal(ln.get("amount"), implied_cents=False) or Decimal("0.00")
                for ln in lines
                if ln.get("is_linehaul")
            ),
            Decimal("0.00"),
        )
        acc_sum = sum(
            (
                (
                    -(to_decimal(a.get("amount"), implied_cents=False) or Decimal("0.00"))
                    if a.get("indicator") == "A"
                    else (to_decimal(a.get("amount"), implied_cents=False) or Decimal("0.00"))
                )
                for a in accessorials
            ),
            Decimal("0.00"),
        )
        computed = linehaul_sum + acc_sum
        if txn_id == "204":
            totals["linehaul_total"] = fmt_money(
                linehaul_sum if lines else (to_decimal(totals.get("l3_total"), implied_cents=False) or Decimal("0.00"))
            )
            totals["total_charge"] = totals.get("l3_total") or fmt_money(computed)
        else:
            totals["linehaul_total"] = fmt_money(linehaul_sum)
            totals["accessorial_total"] = fmt_money(acc_sum)
            totals["computed_total"] = fmt_money(computed)
            totals["billed_total"] = totals.get("l3_total") or totals.get("b3_total") or fmt_money(computed)

    else:
        header.setdefault("segment_ids", [p[0].strip().upper() for p in body_segments])

    return header, lines, accessorials, timestamps, totals, errors


def parse_x12(raw_x12: str) -> dict[str, Any]:
    """Parse an ANSI X12 interchange and validate envelope structure.

    Returns a dictionary containing envelope validation metadata, detected
    delimiters, control numbers, parsed transaction sets, and envelope errors.
    """
    envelope_errors: list[str] = []
    transaction_sets: list[dict[str, Any]] = []
    isa_control_number = ""
    gs_control_number = ""

    if not isinstance(raw_x12, str):
        return {
            "valid_envelope": False,
            "delimiters": {"element": "*", "component": ":", "segment": "~"},
            "isa_control_number": "",
            "gs_control_number": "",
            "transaction_sets": [],
            "envelope_errors": ["Input EDI payload must be a string"],
        }

    cleaned = raw_x12.lstrip("\ufeff").lstrip(" \t\r\n")
    if not cleaned:
        return {
            "valid_envelope": False,
            "delimiters": {"element": "*", "component": ":", "segment": "~"},
            "isa_control_number": "",
            "gs_control_number": "",
            "transaction_sets": [],
            "envelope_errors": ["Input EDI payload is empty"],
        }

    delimiters, delim_errors, has_isa = _detect_delimiters(cleaned)
    envelope_errors.extend(delim_errors)

    segments = _split_segments(cleaned, delimiters["segment"], delimiters["element"])
    if not segments:
        envelope_errors.append("No EDI segments found")
        return {
            "valid_envelope": False,
            "delimiters": delimiters,
            "isa_control_number": "",
            "gs_control_number": "",
            "transaction_sets": [],
            "envelope_errors": envelope_errors,
        }

    # Envelope tracking state
    isa_open = False
    iea_seen = False
    sender_id = ""
    receiver_id = ""
    gs_count_actual = 0

    gs_open = False
    current_gs_control = ""
    current_gs_func_id = ""
    gs_txn_count_actual = 0

    st_open = False
    current_st_id = ""
    current_st_control = ""
    current_st_body: list[list[str]] = []
    current_st_errors: list[str] = []
    current_st_seg_count = 0

    def _finalize_txn(declared_count: int | None, closed: bool) -> None:
        nonlocal st_open, current_st_id, current_st_control, current_st_body
        nonlocal current_st_errors, current_st_seg_count
        env_meta = {
            "sender_id": sender_id,
            "receiver_id": receiver_id,
            "gs_functional_id": current_gs_func_id,
        }
        header, lines, accessorials, timestamps, totals, body_errors = _parse_transaction_body(
            current_st_id, current_st_body, env_meta
        )
        txn_errors = list(current_st_errors) + body_errors
        if not closed:
            msg = f"Unclosed ST transaction set {current_st_id} (control {current_st_control}): missing SE trailer"
            txn_errors.append(msg)
            envelope_errors.append(msg)
        transaction_sets.append(
            {
                "transaction_set_id": current_st_id,
                "control_number": current_st_control,
                "segment_count_declared": declared_count,
                "segment_count_actual": current_st_seg_count,
                "header": header,
                "lines": lines,
                "accessorials": accessorials,
                "timestamps": timestamps,
                "totals": totals,
                "errors": txn_errors,
            }
        )
        st_open = False
        current_st_id = ""
        current_st_control = ""
        current_st_body = []
        current_st_errors = []
        current_st_seg_count = 0

    for parts in segments:
        seg = parts[0].strip().upper()

        if seg == "ISA":
            if isa_open:
                envelope_errors.append("Nested or duplicate ISA header before IEA trailer")
            isa_open = True
            sender_id = _el(parts, 6)
            receiver_id = _el(parts, 8)
            isa_control_number = _el(parts, 13)
            if not isa_control_number:
                envelope_errors.append("ISA13 interchange control number is missing")
            continue

        if seg == "IEA":
            iea_seen = True
            if st_open:
                _finalize_txn(None, closed=False)
            if gs_open:
                envelope_errors.append(
                    f"Unclosed GS functional group (control {current_gs_control}): missing GE trailer"
                )
                gs_open = False
            if not isa_open:
                envelope_errors.append("Orphan IEA trailer without matching ISA header")
            iea_count_raw = _el(parts, 1)
            iea_ctrl = _el(parts, 2)
            try:
                iea_count = int(iea_count_raw)
                if iea_count != gs_count_actual:
                    envelope_errors.append(
                        f"IEA01 group count mismatch: declared {iea_count}, actual {gs_count_actual}"
                    )
            except ValueError:
                envelope_errors.append(f"Invalid IEA01 group count: {iea_count_raw!r}")
            if isa_control_number and iea_ctrl != isa_control_number:
                envelope_errors.append(
                    f"ISA13/IEA02 control number mismatch: ISA={isa_control_number}, IEA={iea_ctrl}"
                )
            isa_open = False
            continue

        if seg == "GS":
            if st_open:
                _finalize_txn(None, closed=False)
            if gs_open:
                envelope_errors.append(
                    f"Nested GS header before GE trailer (previous control {current_gs_control})"
                )
            gs_open = True
            gs_count_actual += 1
            current_gs_func_id = _el(parts, 1)
            current_gs_control = _el(parts, 6)
            gs_txn_count_actual = 0
            if not gs_control_number:
                gs_control_number = current_gs_control
            if not current_gs_control:
                envelope_errors.append("GS06 functional group control number is missing")
            continue

        if seg == "GE":
            if st_open:
                _finalize_txn(None, closed=False)
            if not gs_open:
                envelope_errors.append("Orphan GE trailer without matching GS header")
            ge_count_raw = _el(parts, 1)
            ge_ctrl = _el(parts, 2)
            try:
                ge_count = int(ge_count_raw)
                if ge_count != gs_txn_count_actual:
                    envelope_errors.append(
                        f"GE01 transaction count mismatch: declared {ge_count}, actual {gs_txn_count_actual}"
                    )
            except ValueError:
                envelope_errors.append(f"Invalid GE01 transaction count: {ge_count_raw!r}")
            if current_gs_control and ge_ctrl != current_gs_control:
                envelope_errors.append(
                    f"GS06/GE02 control number mismatch: GS={current_gs_control}, GE={ge_ctrl}"
                )
            gs_open = False
            continue

        if seg == "ST":
            if st_open:
                _finalize_txn(None, closed=False)
            st_open = True
            current_st_id = _el(parts, 1)
            current_st_control = _el(parts, 2)
            current_st_body = []
            current_st_errors = []
            current_st_seg_count = 1
            if gs_open:
                gs_txn_count_actual += 1
            else:
                envelope_errors.append(
                    f"ST transaction set {current_st_id} appears outside a GS/GE functional group"
                )
            if not current_st_id:
                msg = "ST01 transaction set identifier is missing"
                current_st_errors.append(msg)
                envelope_errors.append(msg)
            if not current_st_control:
                msg = f"ST02 control number is missing for transaction set {current_st_id}"
                current_st_errors.append(msg)
                envelope_errors.append(msg)
            continue

        if seg == "SE":
            if not st_open:
                envelope_errors.append("Orphan SE trailer without matching ST header")
                continue
            current_st_seg_count += 1
            se_count_raw = _el(parts, 1)
            se_ctrl = _el(parts, 2)
            declared_count: int | None = None
            try:
                declared_count = int(se_count_raw)
                if declared_count != current_st_seg_count:
                    msg = (
                        f"SE01 segment count mismatch in {current_st_id} (control {current_st_control}): "
                        f"declared {declared_count}, actual {current_st_seg_count}"
                    )
                    current_st_errors.append(msg)
                    envelope_errors.append(msg)
            except ValueError:
                msg = f"Invalid SE01 segment count in {current_st_id}: {se_count_raw!r}"
                current_st_errors.append(msg)
                envelope_errors.append(msg)
            if current_st_control and se_ctrl != current_st_control:
                msg = (
                    f"ST02/SE02 control number mismatch in {current_st_id}: "
                    f"ST={current_st_control}, SE={se_ctrl}"
                )
                current_st_errors.append(msg)
                envelope_errors.append(msg)
            _finalize_txn(declared_count, closed=True)
            continue

        if st_open:
            current_st_seg_count += 1
            current_st_body.append(parts)

    if st_open:
        _finalize_txn(None, closed=False)
    if gs_open:
        envelope_errors.append(
            f"Unclosed GS functional group (control {current_gs_control}): missing GE trailer"
        )
    if has_isa and not iea_seen:
        envelope_errors.append("Missing IEA interchange trailer")
    if gs_count_actual == 0:
        envelope_errors.append("Missing GS functional group header")
    if not transaction_sets:
        envelope_errors.append("No ST/SE transaction sets found")

    return {
        "valid_envelope": len(envelope_errors) == 0,
        "delimiters": delimiters,
        "isa_control_number": isa_control_number,
        "gs_control_number": gs_control_number,
        "transaction_sets": transaction_sets,
        "envelope_errors": envelope_errors,
    }
