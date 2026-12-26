"""Offline tests for dual A2A discovery cards, llms.txt, robots.txt, and x402 gating."""

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import app

SAMPLE_850 = (
    "ISA*00*          *00*          *ZZ*BUYER123       *ZZ*VENDOR456      "
    "*260115*1200*U*00401*000000001*0*P*:~"
    "GS*PO*BUYER123*VENDOR456*20260115*1200*1*X*004010~"
    "ST*850*0001~"
    "BEG*00*SA*PO-1001**20260115~"
    "PO1*1*10*EA*25.00**VP*SKU-100~"
    "CTT*1*10~"
    "SE*5*0001~"
    "GE*1*1~"
    "IEA*1*000000001~"
)


class TestDiscoveryAndX402(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_discovery_cards_schema_and_public_under_x402(self) -> None:
        with patch.dict(os.environ, {"X402_ENABLED": "true", "X402_TEST_TOKEN": "tok123"}):
            v1_resp = self.client.get("/.well-known/agent-card.json")
            self.assertEqual(v1_resp.status_code, 200)
            v1 = v1_resp.json()
            for field in (
                "supportedInterfaces",
                "capabilities",
                "defaultInputModes",
                "defaultOutputModes",
                "securitySchemes",
                "skills",
            ):
                self.assertIn(field, v1)
            self.assertIn("x402", v1["securitySchemes"])
            self.assertEqual(len(v1["skills"]), 5)

            v03_resp = self.client.get("/.well-known/agent.json")
            self.assertEqual(v03_resp.status_code, 200)
            v03 = v03_resp.json()
            self.assertEqual(v03["protocolVersion"], "0.3.0")
            self.assertIn("url", v03)
            self.assertIn("authentication", v03)
            self.assertIn("x402", v03["authentication"]["schemes"])
            self.assertEqual(len(v03["skills"]), 5)

            self.assertEqual(self.client.get("/llms.txt").status_code, 200)
            self.assertEqual(self.client.get("/robots.txt").status_code, 200)
            self.assertEqual(self.client.get("/health").status_code, 200)
            self.assertEqual(self.client.get("/v1/health").status_code, 200)

            blocked = self.client.post("/v1/parse", json={"raw_x12": SAMPLE_850})
            self.assertEqual(blocked.status_code, 402)
            self.assertEqual(blocked.headers.get("WWW-Authenticate"), "X402")

            allowed = self.client.post(
                "/v1/parse",
                json={"raw_x12": SAMPLE_850},
                headers={"X-PAYMENT": "tok123"},
            )
            self.assertEqual(allowed.status_code, 200)

    def test_x402_disabled_by_default(self) -> None:
        with patch.dict(os.environ, {"X402_ENABLED": "false"}):
            resp = self.client.post("/v1/parse", json={"raw_x12": SAMPLE_850})
            self.assertEqual(resp.status_code, 200)
            v1 = self.client.get("/.well-known/agent-card.json").json()
            self.assertEqual(v1["securitySchemes"], {})
            v03 = self.client.get("/.well-known/agent.json").json()
            self.assertEqual(v03["authentication"]["schemes"], ["none"])


if __name__ == "__main__":
    unittest.main()
