"""Comprehensive offline unittest suite for edi-match-gate core engine."""

from __future__ import annotations

import ast
import pathlib
import unittest
from decimal import Decimal

from edi_parser import parse_x12, to_decimal
from matcher import (
    audit_freight_bill,
    generate_ack_997,
    generate_dispute_824,
    match_po_asn_invoice,
)

REPO_DIR = pathlib.Path(__file__).resolve().parent
FIXTURES_DIR = REPO_DIR / "fixtures"


def _load(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _wrap_x12(
    gs_func: str,
    txn_id: str,
    ctrl: str,
    body: list[str],
    *,
    elem: str = "*",
    comp: str = ":",
    seg: str = "~",
    isa_ctrl: str = "000000001",
    gs_ctrl: str = "1",
    se_count_override: int | None = None,
    se_ctrl_override: str | None = None,
    ge_count_override: int | None = None,
    ge_ctrl_override: str | None = None,
    iea_count_override: int | None = None,
    iea_ctrl_override: str | None = None,
) -> str:
    isa = elem.join(
        [
            "ISA",
            "00",
            "          ",
            "00",
            "          ",
            "ZZ",
            "BUYERCO        ",
            "ZZ",
            "VENDORCO       ",
            "261201",
            "0900",
            "U",
            "00401",
            isa_ctrl,
            "0",
            "P",
            comp,
        ]
    )
    gs = elem.join(["GS", gs_func, "BUYERCO", "VENDORCO", "20261201", "0900", gs_ctrl, "X", "004010"])
    st = elem.join(["ST", txn_id, ctrl])
    se_cnt = (2 + len(body)) if se_count_override is None else se_count_override
    se = elem.join(["SE", str(se_cnt), ctrl if se_ctrl_override is None else se_ctrl_override])
    ge = elem.join(
        [
            "GE",
            str(1 if ge_count_override is None else ge_count_override),
            gs_ctrl if ge_ctrl_override is None else ge_ctrl_override,
        ]
    )
    iea = elem.join(
        [
            "IEA",
            str(1 if iea_count_override is None else iea_count_override),
            isa_ctrl if iea_ctrl_override is None else iea_ctrl_override,
        ]
    )
    return seg.join([isa, gs, st, *body, se, ge, iea]) + seg


class TestEDIParser(unittest.TestCase):
    def test_all_fixtures_have_valid_envelopes(self) -> None:
        fixture_files = sorted(FIXTURES_DIR.glob("*.edi"))
        self.assertGreaterEqual(len(fixture_files), 8)
        for path in fixture_files:
            with self.subTest(fixture=path.name):
                parsed = parse_x12(path.read_text(encoding="utf-8"))
                self.assertTrue(
                    parsed["valid_envelope"],
                    f"{path.name} failed envelope validation: {parsed['envelope_errors']}",
                )
                self.assertEqual(len(parsed["transaction_sets"]), 1)
                self.assertEqual(parsed["transaction_sets"][0]["errors"], [])

    def test_custom_delimiters_pipe_caret_newline(self) -> None:
        raw = _wrap_x12(
            "PO",
            "850",
            "0010",
            [
                "BEG|00|SA|PO-PIPE-1||20261205",
                "PO1|1|3|EA|12.50|PE|VP|ITEM-A",
                "AMT|TT|37.50",
            ],
            elem="|",
            comp=">",
            seg="\n",
        )
        parsed = parse_x12(raw)
        self.assertTrue(parsed["valid_envelope"], parsed["envelope_errors"])
        self.assertEqual(parsed["delimiters"], {"element": "|", "component": ">", "segment": "\n"})
        txn = parsed["transaction_sets"][0]
        self.assertEqual(txn["header"]["po_number"], "PO-PIPE-1")
        self.assertEqual(txn["totals"]["po_total"], "37.50")

    def test_implied_cents_vs_explicit_decimal(self) -> None:
        self.assertEqual(to_decimal("245000", implied_cents=True), Decimal("2450.00"))
        self.assertEqual(to_decimal("2450.00", implied_cents=True), Decimal("2450.00"))
        self.assertEqual(to_decimal("12.345", implied_cents=False), Decimal("12.35"))
        self.assertEqual(to_decimal("0.1", implied_cents=False) + to_decimal("0.2", implied_cents=False), Decimal("0.30"))
        self.assertEqual(to_decimal("100", implied_cents=False), Decimal("100.00"))
        self.assertIsNone(to_decimal("", implied_cents=True))

    def test_envelope_errors_detected(self) -> None:
        # SE01 count mismatch
        bad_se_cnt = _wrap_x12("PO", "850", "0001", ["BEG*00*SA*PO1**20261201"], se_count_override=99)
        p1 = parse_x12(bad_se_cnt)
        self.assertFalse(p1["valid_envelope"])
        self.assertTrue(any("SE01" in e for e in p1["envelope_errors"]))

        # ST02 / SE02 mismatch
        bad_se_ctrl = _wrap_x12("PO", "850", "0001", ["BEG*00*SA*PO1**20261201"], se_ctrl_override="9999")
        p2 = parse_x12(bad_se_ctrl)
        self.assertFalse(p2["valid_envelope"])
        self.assertTrue(any("ST02/SE02" in e for e in p2["envelope_errors"]))

        # GS06 / GE02 and GE01 mismatch
        bad_ge = _wrap_x12(
            "PO",
            "850",
            "0001",
            ["BEG*00*SA*PO1**20261201"],
            ge_count_override=2,
            ge_ctrl_override="999",
        )
        p3 = parse_x12(bad_ge)
        self.assertFalse(p3["valid_envelope"])
        self.assertTrue(any("GE01" in e for e in p3["envelope_errors"]))
        self.assertTrue(any("GS06/GE02" in e for e in p3["envelope_errors"]))

        # ISA13 / IEA02 and IEA01 mismatch
        bad_iea = _wrap_x12(
            "PO",
            "850",
            "0001",
            ["BEG*00*SA*PO1**20261201"],
            iea_count_override=3,
            iea_ctrl_override="000000999",
        )
        p4 = parse_x12(bad_iea)
        self.assertFalse(p4["valid_envelope"])
        self.assertTrue(any("IEA01" in e for e in p4["envelope_errors"]))
        self.assertTrue(any("ISA13/IEA02" in e for e in p4["envelope_errors"]))

        # Missing ISA and empty payload
        self.assertFalse(parse_x12("ST*850*0001~BEG*00*SA*PO1~SE*3*0001~")["valid_envelope"])
        self.assertFalse(parse_x12("")["valid_envelope"])


class TestPOASNInvoiceMatcher(unittest.TestCase):
    def test_2way_clean_match(self) -> None:
        res = match_po_asn_invoice(_load("850_po_clean.edi"), _load("810_inv_clean.edi"))
        self.assertEqual(res["status"], "MATCH")
        self.assertTrue(res["approved_for_payment"])
        self.assertEqual(res["po_number"], "PO-2026-1001")
        self.assertEqual(res["invoice_number"], "INV-2026-1001")
        self.assertIsNone(res["asn_number"])
        self.assertEqual(res["summary"]["po_total"], "2450.00")
        self.assertEqual(res["summary"]["invoice_total"], "2450.00")
        self.assertEqual(res["summary"]["computed_invoice_total"], "2450.00")
        self.assertEqual(res["summary"]["variance_amount"], "0.00")
        self.assertEqual(res["summary"]["discrepancy_count"], 0)
        self.assertEqual(res["summary"]["line_count"], 3)

    def test_3way_clean_match(self) -> None:
        res = match_po_asn_invoice(
            _load("850_po_clean.edi"),
            _load("810_inv_clean.edi"),
            _load("856_asn_clean.edi"),
        )
        self.assertEqual(res["status"], "MATCH")
        self.assertTrue(res["approved_for_payment"])
        self.assertEqual(res["asn_number"], "ASN-2026-1001")
        self.assertEqual(res["discrepancies"], [])
        self.assertTrue(all(m["status"] == "MATCH" for m in res["line_matches"]))

    def test_3way_discrepancy_detection(self) -> None:
        res = match_po_asn_invoice(
            _load("850_po_clean.edi"),
            _load("810_inv_discrepancy.edi"),
            _load("856_asn_clean.edi"),
        )
        self.assertEqual(res["status"], "DISCREPANCY")
        self.assertFalse(res["approved_for_payment"])
        self.assertEqual(res["summary"]["variance_amount"], "300.00")
        codes = {d["code"] for d in res["discrepancies"]}
        self.assertIn("PRICE_VARIANCE", codes)
        self.assertIn("QTY_MISMATCH_PO", codes)
        self.assertIn("QTY_MISMATCH_ASN", codes)
        self.assertIn("UOM_MISMATCH", codes)
        self.assertIn("TOTAL_VARIANCE", codes)

    def test_tolerances_allow_small_drift(self) -> None:
        po = _wrap_x12(
            "PO",
            "850",
            "0001",
            [
                "BEG*00*SA*PO-TOL**20261201",
                "PO1*1*10*EA*10.00*PE*VP*SKU-1",
                "AMT*TT*100.00",
            ],
        )
        inv = _wrap_x12(
            "IN",
            "810",
            "0002",
            [
                "BIG*20261202*INV-TOL*20261201*PO-TOL",
                "IT1*1*10*EA*10.05*PE*VP*SKU-1",
                "TDS*10050",
            ],
        )
        strict = match_po_asn_invoice(po, inv)
        self.assertEqual(strict["status"], "DISCREPANCY")

        relaxed = match_po_asn_invoice(
            po,
            inv,
            tolerances={"price_abs": "0.05", "price_pct": "1.0", "total_abs": "0.50"},
        )
        self.assertEqual(relaxed["status"], "MATCH")
        self.assertTrue(relaxed["approved_for_payment"])

    def test_duplicate_missing_extra_currency_and_exact_decimal(self) -> None:
        po = _wrap_x12(
            "PO",
            "850",
            "0001",
            [
                "BEG*00*SA*PO-EDGE**20261201",
                "CUR*BY*USD",
                "PO1*1*1*EA*0.10*PE*VP*SKU-A",
                "PO1*2*1*EA*0.20*PE*VP*SKU-B",
            ],
        )
        inv = _wrap_x12(
            "IN",
            "810",
            "0002",
            [
                "BIG*20261202*INV-EDGE*20261201*PO-EDGE",
                "CUR*SE*CAD",
                "IT1*1*1*EA*0.10*PE*VP*SKU-A",
                "IT1*1*1*EA*0.10*PE*VP*SKU-A",
                "IT1*3*1*EA*5.00*PE*VP*SKU-C",
                "TDS*5.20",
            ],
        )
        res = match_po_asn_invoice(po, inv)
        codes = {d["code"] for d in res["discrepancies"]}
        self.assertIn("CURRENCY_MISMATCH", codes)
        self.assertIn("DUPLICATE_LINE_NUMBER", codes)
        self.assertIn("MISSING_INVOICE_LINE", codes)
        self.assertIn("EXTRA_INVOICE_LINE", codes)

        # Verify exact 0.10 + 0.20 = 0.30 invoice match with SAC & TXI
        po_exact = _wrap_x12(
            "PO",
            "850",
            "0001",
            [
                "BEG*00*SA*PO-DEC**20261201",
                "PO1*1*1*EA*0.10*PE*VP*SKU-A",
                "PO1*2*1*EA*0.20*PE*VP*SKU-B",
                "SAC*C*D240***1000",
                "AMT*TT*10.30",
            ],
        )
        inv_exact = _wrap_x12(
            "IN",
            "810",
            "0002",
            [
                "BIG*20261202*INV-DEC*20261201*PO-DEC",
                "IT1*1*1*EA*0.10*PE*VP*SKU-A",
                "IT1*2*1*EA*0.20*PE*VP*SKU-B",
                "SAC*C*D240***1000",
                "TDS*1030",
            ],
        )
        res_exact = match_po_asn_invoice(po_exact, inv_exact)
        self.assertEqual(res_exact["status"], "MATCH")
        self.assertEqual(res_exact["summary"]["computed_invoice_total"], "10.30")

    def test_missing_transaction_set_returns_error(self) -> None:
        res = match_po_asn_invoice(_load("810_inv_clean.edi"), _load("810_inv_clean.edi"))
        self.assertEqual(res["status"], "ERROR")
        self.assertFalse(res["approved_for_payment"])


class TestFreightAudit(unittest.TestCase):
    def test_clean_freight_bill_approved(self) -> None:
        res = audit_freight_bill(
            _load("210_freight_clean.edi"),
            _load("204_tender_clean.edi"),
            _load("214_status_detention.edi"),
            contract_rates={
                "max_linehaul": "1200.00",
                "free_detention_minutes": 120,
                "detention_rate_per_hour": "75.00",
                "approved_accessorial_codes": ["DET", "FSC"],
                "accessorial_caps": {"FSC": "200.00"},
            },
        )
        self.assertEqual(res["status"], "APPROVED")
        self.assertTrue(res["approved_for_payment"])
        self.assertEqual(res["pro_number"], "PRO-7001")
        self.assertEqual(res["shipment_id"], "SHIP-9001")
        self.assertEqual(res["summary"]["billed_total"], "1350.00")
        self.assertEqual(res["summary"]["approved_total"], "1350.00")
        self.assertEqual(res["summary"]["total_disputed"], "0.00")
        self.assertEqual(res["summary"]["unauthorized_accessorial_count"], 0)
        # Pickup wait: 60 min (0 billable); Delivery wait: 240 min (120 billable = 2.00 hrs @ $75)
        self.assertEqual(res["summary"]["detention_minutes"], 300)
        self.assertEqual(res["summary"]["detention_billable_hours"], "2.00")
        self.assertEqual(res["summary"]["detention_approved_amount"], "150.00")

    def test_disputed_freight_bill_all_checks(self) -> None:
        res = audit_freight_bill(
            _load("210_freight_dispute.edi"),
            _load("204_tender_clean.edi"),
            _load("214_status_detention.edi"),
            contract_rates={
                "max_linehaul": "1200.00",
                "free_detention_minutes": 120,
                "detention_rate_per_hour": "75.00",
                "approved_accessorial_codes": ["DET", "FSC"],
                "accessorial_caps": {"FSC": "200.00"},
            },
        )
        self.assertEqual(res["status"], "DISPUTE")
        self.assertFalse(res["approved_for_payment"])
        self.assertEqual(res["pro_number"], "PRO-7002")
        self.assertEqual(res["summary"]["billed_total"], "2155.00")
        self.assertEqual(res["summary"]["approved_total"], "1530.00")
        self.assertEqual(res["summary"]["total_disputed"], "625.00")
        self.assertEqual(res["summary"]["unauthorized_accessorial_count"], 2)
        codes = {d["code"] for d in res["discrepancies"]}
        self.assertIn("LINEHAUL_EXCEEDS_TENDER", codes)
        self.assertIn("DETENTION_OVERBILLED", codes)
        self.assertIn("UNAUTHORIZED_ACCESSORIAL", codes)
        self.assertIn("DUPLICATE_ACCESSORIAL_CODE", codes)

    def test_accessorial_caps_sac_and_header_mismatch(self) -> None:
        bill = _wrap_x12(
            "IM",
            "210",
            "0010",
            [
                "B3**PRO-900*SHIP-BAD*PP*L*20261204*130000**20261203**ACME",
                "L1*1*1000.00*FL*100000****400****LINEHAUL",
                "SAC*C*FSC***30000***********FUEL SURCHARGE",
                "L3*40000*G***135000******24",
            ],
        )
        res = audit_freight_bill(
            bill,
            contract_rates={
                "max_linehaul": "1000.00",
                "approved_accessorial_codes": ["FSC"],
                "accessorial_caps": {"FSC": "200.00"},
            },
        )
        self.assertEqual(res["status"], "DISPUTE")
        codes = {d["code"] for d in res["discrepancies"]}
        self.assertIn("ACCESSORIAL_OVER_CAP", codes)
        self.assertIn("HEADER_TOTAL_MISMATCH", codes)
        self.assertIn("TOTAL_MATH_ERROR", codes)

    def test_negative_allowance_l1_handled_correctly(self) -> None:
        bill = _wrap_x12(
            "IM",
            "210",
            "0011",
            [
                "B3**PRO-901*SHIP-901*PP*L*20261204*95000**20261203**ACME",
                "L1*1*1000.00*FL*100000****400****LINEHAUL",
                "L1*2*-50.00*FL*-5000****DSC****VOLUME DISCOUNT",
                "L3*40000*G***95000******24",
            ],
        )
        res = audit_freight_bill(bill, contract_rates={"max_linehaul": "1000.00"})
        self.assertEqual(res["status"], "APPROVED")
        self.assertEqual(res["summary"]["billed_total"], "950.00")
        self.assertEqual(res["summary"]["approved_total"], "950.00")


class TestAck997AndDispute824(unittest.TestCase):
    def test_generate_ack_997_accepted_and_rejected(self) -> None:
        ok = generate_ack_997(_load("850_po_clean.edi"))
        self.assertEqual(ok["ack_code"], "A")
        self.assertEqual(ok["transaction_set_id"], "850")
        self.assertEqual(ok["control_number"], "0001")
        self.assertEqual(ok["errors"], [])
        parsed_997 = parse_x12(ok["raw_x12_997"])
        self.assertTrue(parsed_997["valid_envelope"], parsed_997["envelope_errors"])
        self.assertEqual(parsed_997["transaction_sets"][0]["header"]["group_ack_code"], "A")

        bad_x12 = _wrap_x12("PO", "850", "0009", ["BEG*00*SA*PO-BAD**20261201"], se_count_override=42)
        rej = generate_ack_997(bad_x12)
        self.assertEqual(rej["ack_code"], "R")
        self.assertGreater(len(rej["errors"]), 0)
        parsed_rej = parse_x12(rej["raw_x12_997"])
        self.assertTrue(parsed_rej["valid_envelope"], parsed_rej["envelope_errors"])
        self.assertEqual(parsed_rej["transaction_sets"][0]["header"]["group_ack_code"], "R")

        ovr = generate_ack_997(_load("850_po_clean.edi"), overrides={"ack_code": "E"})
        self.assertEqual(ovr["ack_code"], "E")
        self.assertTrue(parse_x12(ovr["raw_x12_997"])["valid_envelope"])

    def test_generate_dispute_824_clean_and_disputed(self) -> None:
        clean_match = match_po_asn_invoice(_load("850_po_clean.edi"), _load("810_inv_clean.edi"))
        acc = generate_dispute_824(clean_match, original_control_number="0003")
        self.assertEqual(acc["status"], "ACCEPTED")
        self.assertEqual(acc["discrepancy_count"], 0)
        self.assertEqual(acc["total_disputed"], "0.00")
        self.assertTrue(parse_x12(acc["raw_x12_824"])["valid_envelope"])

        freight_dispute = audit_freight_bill(
            _load("210_freight_dispute.edi"),
            _load("204_tender_clean.edi"),
            _load("214_status_detention.edi"),
            contract_rates={
                "max_linehaul": "1200.00",
                "free_detention_minutes": 120,
                "detention_rate_per_hour": "75.00",
                "approved_accessorial_codes": ["DET", "FSC"],
            },
        )
        disp = generate_dispute_824(freight_dispute, original_control_number="0008")
        self.assertEqual(disp["status"], "REJECTED_WITH_DISPUTES")
        self.assertEqual(disp["total_disputed"], "625.00")
        self.assertEqual(disp["discrepancy_count"], len(freight_dispute["discrepancies"]))
        parsed_824 = parse_x12(disp["raw_x12_824"])
        self.assertTrue(parsed_824["valid_envelope"], parsed_824["envelope_errors"])

        # Ensure special X12 delimiters in discrepancy messages are sanitized.
        dirty_audit = {
            "approved_for_payment": False,
            "invoice_number": "INV*1:2~3",
            "summary": {"total_disputed": "12.34"},
            "discrepancies": [
                {"code": "BAD", "message": "Weird*chars~and:colons\nhere", "amount": "12.34"}
            ],
        }
        sanitized = generate_dispute_824(dirty_audit, original_control_number="0099")
        self.assertTrue(parse_x12(sanitized["raw_x12_824"])["valid_envelope"])


class TestSecurityAndStdlibOnly(unittest.TestCase):
    def test_no_forbidden_imports_or_calls(self) -> None:
        forbidden_modules = {"subprocess", "os", "socket", "urllib", "http", "requests", "httpx", "pickle"}
        forbidden_calls = {"eval", "exec", "__import__"}
        for filename in ("edi_parser.py", "matcher.py"):
            source = (REPO_DIR / filename).read_text(encoding="utf-8")
            tree = ast.parse(source, filename=filename)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        self.assertNotIn(root, forbidden_modules, f"{filename} imports {root}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root = node.module.split(".")[0]
                    self.assertNotIn(root, forbidden_modules, f"{filename} imports {root}")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, forbidden_calls, f"{filename} calls {node.func.id}")


if __name__ == "__main__":
    unittest.main()
