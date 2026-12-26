import unittest
from fastapi.testclient import TestClient
from api import app


class TestA2AProtocol(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_get_task_returns_32001(self):
        r = self.client.get("/tasks/does-not-exist")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["error"]["code"], -32001)

    def test_message_send_rejects_invalid_x12(self):
        r = self.client.post("/message:send", json={"message": {"role": "ROLE_USER", "parts": [{"text": "NOT_VALID_X12"}]}})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["code"], -32602)

    def test_message_send_ack_997_missing(self):
        r = self.client.post("/message:send", json={"message": {"role": "ROLE_USER", "parts": [{"data": {}}]}})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main()
