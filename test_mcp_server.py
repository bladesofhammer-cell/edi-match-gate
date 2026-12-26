"""Self-contained offline unit tests for the zero-dep stdio MCP server."""

import json
import unittest

from mcp_server import handle_message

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

SAMPLE_204 = (
    "ISA*00*          *00*          *ZZ*SHIPPER1       *ZZ*CARRIER1       "
    "*260115*0800*U*00401*000000004*0*P*:~"
    "GS*SM*SHIPPER1*CARRIER1*20260115*0800*4*X*004010~"
    "ST*204*0001~"
    "B2**CAR1**BOL-2001**PP~"
    "B2A*00~"
    "L11*LOAD-2001*CR~"
    "S5*1*CL*10000*L~"
    "L3*10000*G*125000~"
    "SE*7*0001~"
    "GE*1*4~"
    "IEA*1*000000004~"
)


class TestMCPServer(unittest.TestCase):
    def test_mcp_lifecycle_and_all_tools(self) -> None:
        init = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init["result"]["serverInfo"]["name"], "edi-match-gate")
        self.assertIsNone(handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))

        ping = handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})

        listed = handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "parse_x12",
                "match_po_asn_invoice",
                "audit_freight_bill",
                "generate_ack_997",
                "generate_dispute_824",
            ],
        )

        parse_call = handle_message({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "parse_x12", "arguments": {"raw_x12": SAMPLE_850}},
        })
        self.assertFalse(parse_call["result"]["isError"])
        self.assertIsInstance(json.loads(parse_call["result"]["content"][0]["text"]), dict)

        match_call = handle_message({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "match_po_asn_invoice",
                "arguments": {
                    "x12_850": SAMPLE_850,
                    "x12_810": SAMPLE_810,
                    "x12_856": SAMPLE_856,
                },
            },
        })
        self.assertFalse(match_call["result"]["isError"])
        match_data = json.loads(match_call["result"]["content"][0]["text"])
        self.assertIsInstance(match_data, dict)

        audit_call = handle_message({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "audit_freight_bill",
                "arguments": {"x12_210": SAMPLE_210, "x12_204": SAMPLE_204},
            },
        })
        self.assertFalse(audit_call["result"]["isError"])
        self.assertIsInstance(json.loads(audit_call["result"]["content"][0]["text"]), dict)

        ack_call = handle_message({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "generate_ack_997", "arguments": {"raw_x12": SAMPLE_850}},
        })
        self.assertFalse(ack_call["result"]["isError"])
        self.assertIsInstance(json.loads(ack_call["result"]["content"][0]["text"]), dict)

        dispute_call = handle_message({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "generate_dispute_824",
                "arguments": {"audit_result": match_data, "original_control_number": "0001"},
            },
        })
        self.assertFalse(dispute_call["result"]["isError"])
        self.assertIsInstance(json.loads(dispute_call["result"]["content"][0]["text"]), dict)

    def test_unknown_tool_and_method(self) -> None:
        unknown_tool = handle_message({
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "does_not_exist", "arguments": {}},
        })
        self.assertTrue(unknown_tool["result"]["isError"])

        unknown_method = handle_message({"jsonrpc": "2.0", "id": 10, "method": "nope/foo"})
        self.assertEqual(unknown_method["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
