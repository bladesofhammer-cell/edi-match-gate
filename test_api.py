"""Self-contained offline API tests for EDI Match Gate."""

import unittest

from fastapi.testclient import TestClient

from api import app

SAMPLE_850 = (
    "ISA*00*          *00*          *ZZ*BUYER123       *ZZ*VENDOR456      "
    "*260115*1200*U*00401*000000001*0*P*:~"
    "GS*PO*BUYER123*VENDOR456*20260115*1200*1*X*004010~"
    "ST*850*0001~"
    "BEG*00*SA*PO-1001**20260115~"
    "REF*DP*001~"
    "N1*BT*Acme Buyer*92*BUYER123~"
    "PO1*1*10*EA*25.00**VP*SKU-100~"
    "PID*F****Widget Alpha~"
    "CTT*1*10~"
    "SE*8*0001~"
    "GE*1*1~"
    "IEA*1*000000001~"
)

SAMPLE_856 = (
    "ISA*00*          *00*          *ZZ*VENDOR456      *ZZ*BUYER123       "
    "*260116*0900*U*00401*000000002*0*P*:~"
    "GS*SH*VENDOR456*BUYER123*20260116*0900*2*X*004010~"
    "ST*856*0001~"
    "BSN*00*ASN-1001*20260116*0900~"
    "HL*1**S~"
    "HL*2*1*O~"
    "PRF*PO-1001~"
    "HL*3*2*I~"
    "LIN*1*VP*SKU-100~"
    "SN1*1*10*EA~"
    "CTT*3~"
    "SE*10*0001~"
    "GE*1*2~"
    "IEA*1*000000002~"
)

SAMPLE_810 = (
    "ISA*00*          *00*          *ZZ*VENDOR456      *ZZ*BUYER123       "
    "*260117*1000*U*00401*000000003*0*P*:~"
    "GS*IN*VENDOR456*BUYER123*20260117*1000*3*X*004010~"
    "ST*810*0001~"
    "BIG*20260117*INV-1001*20260115*PO-1001~"
    "IT1*1*10*EA*25.00**VP*SKU-100~"
    "TDS*25000~"
    "CTT*1*10~"
    "SE*6*0001~"
    "GE*1*3~"
    "IEA*1*000000003~"
)

SAMPLE_204 = (
    "ISA*00*          *00*          *ZZ*SHIPPER1       *ZZ*CARRIER1       "
    "*260115*0800*U*00401*000000004*0*P*:~"
    "GS*SM*SHIPPER1*CARRIER1*20260115*0800*4*X*004010~"
    "ST*204*0001~"
    "B2**CAR1**BOL-2001**PP~"
    "B2A*00~"
    "L11*LOAD-2001*CR~"
    "N1*SH*Acme Shipper*92*SHIPPER1~"
    "N1*CN*Beta Receiver*92*CONSIG1~"
    "S5*1*CL*10000*L~"
    "L3*10000*G*125000~"
    "SE*9*0001~"
    "GE*1*4~"
    "IEA*1*000000004~"
)

SAMPLE_214 = (
    "ISA*00*          *00*          *ZZ*CARRIER1       *ZZ*SHIPPER1       "
    "*260118*1400*U*00401*000000005*0*P*:~"
    "GS*QM*CARRIER1*SHIPPER1*20260118*1400*5*X*004010~"
    "ST*214*0001~"
    "B10*PRO-2001*BOL-2001*CAR1~"
    "L11*LOAD-2001*CR~"
    "AT7*D1*NS***20260118*1400~"
    "SE*5*0001~"
    "GE*1*5~"
    "IEA*1*000000005~"
)

SAMPLE_210 = (
    "ISA*00*          *00*          *ZZ*CARRIER1       *ZZ*SHIPPER1       "
    "*260119*0900*U*00401*000000006*0*P*:~"
    "GS*IM*CARRIER1*SHIPPER1*20260119*0900*6*X*004010~"
    "ST*210*0001~"
    "B3**INV-2001*BOL-2001*PP**20260119*125000****20260119*CAR1~"
    "L11*LOAD-2001*CR~"
    "L0*1***10000*G~"
    "L1*1*1250.00*FR*125000****LHT~"
    "L3*10000*G*125000~"
    "SE*7*0001~"
    "GE*1*6~"
    "IEA*1*000000006~"
)


class TestAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_health_endpoints(self) -> None:
        for path in ("/health", "/v1/health"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["service"], "edi-match-gate")

    def test_parse_match_audit_ack_dispute_and_metrics(self) -> None:
        before = self.client.get("/v1/metrics").json()

        parse_resp = self.client.post("/v1/parse", json={"raw_x12": SAMPLE_850})
        self.assertEqual(parse_resp.status_code, 200, msg=parse_resp.text)
        self.assertIsInstance(parse_resp.json(), dict)

        match_resp = self.client.post(
            "/v1/match",
            json={
                "x12_850": SAMPLE_850,
                "x12_810": SAMPLE_810,
                "x12_856": SAMPLE_856,
            },
        )
        self.assertEqual(match_resp.status_code, 200, msg=match_resp.text)
        match_data = match_resp.json()
        self.assertIsInstance(match_data, dict)

        audit_resp = self.client.post(
            "/v1/audit-freight",
            json={
                "x12_210": SAMPLE_210,
                "x12_204": SAMPLE_204,
                "x12_214": SAMPLE_214,
            },
        )
        self.assertEqual(audit_resp.status_code, 200, msg=audit_resp.text)
        audit_data = audit_resp.json()
        self.assertIsInstance(audit_data, dict)

        ack_resp = self.client.post("/v1/ack-997", json={"raw_x12": SAMPLE_850})
        self.assertEqual(ack_resp.status_code, 200, msg=ack_resp.text)
        self.assertIsInstance(ack_resp.json(), dict)

        dispute_resp = self.client.post(
            "/v1/dispute-824",
            json={"audit_result": match_data, "original_control_number": "0001"},
        )
        self.assertEqual(dispute_resp.status_code, 200, msg=dispute_resp.text)
        self.assertIsInstance(dispute_resp.json(), dict)

        after = self.client.get("/v1/metrics").json()
        self.assertGreaterEqual(after["total_requests"], before["total_requests"] + 5)
        self.assertEqual(after["parses"], before["parses"] + 1)
        self.assertEqual(after["three_way_matches"], before["three_way_matches"] + 1)
        self.assertEqual(after["freight_audits"], before["freight_audits"] + 1)
        self.assertEqual(after["acks_generated"], before["acks_generated"] + 1)
        self.assertIn("disputes_flagged", after)
        self.assertIn("total_disputed_usd", after)

    def test_parse_invalid_x12_returns_400(self) -> None:
        resp = self.client.post("/v1/parse", json={"raw_x12": "NOT_A_VALID_X12"})
        self.assertIn(resp.status_code, (400, 422))


if __name__ == "__main__":
    unittest.main()
