from django.test import TestCase


class MobileLoginTests(TestCase):
    def test_start_creates_pending_session(self):
        resp = self.client.get("/api/wallet/mobile/start/")
        self.assertEqual(resp.status_code, 200)
        code = resp.json()["code"]
        self.assertIn("/wallet/mobile/", resp.json()["url"])
        status = self.client.get(f"/api/wallet/mobile/{code}/status/").json()
        self.assertEqual(status["status"], "pending")

    def test_challenge_returns_message(self):
        code = self.client.get("/api/wallet/mobile/start/").json()["code"]
        resp = self.client.get(f"/api/wallet/mobile/challenge/{code}/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("message", resp.json())

    def test_unknown_code_404(self):
        self.assertEqual(self.client.get("/api/wallet/mobile/unknown/status/").status_code, 404)
        self.assertEqual(self.client.get("/api/wallet/mobile/challenge/unknown/").status_code, 404)

    def test_mobile_page_renders(self):
        code = self.client.get("/api/wallet/mobile/start/").json()["code"]
        resp = self.client.get(f"/wallet/mobile/{code}/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, code)
