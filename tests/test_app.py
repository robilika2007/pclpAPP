import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app import app, initialize_app
from createDB import open_database


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_config = app.config.copy()
        app.config.update(TESTING=True, DATABASE=Path(self.temp.name) / "test.db", SESSION_COOKIE_SECURE=False)
        initialize_app()
        self.alice = app.test_client()
        self.bob = app.test_client()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(app.config.update, self.old_config)

    def post(self, client, path, **data):
        with client.session_transaction() as session:
            data["csrf_token"] = session["csrf_token"]
        return client.post(path, data=data)

    def register(self, client, username):
        self.assertEqual(client.get("/register").status_code, 200)
        response = self.post(client, "/register", username=username, password="test-password-123")
        self.assertEqual(response.status_code, 302)
        with client.session_transaction() as session:
            user_id = session["user_id"]
        self.assertEqual(client.get(response.location).status_code, 200)
        return user_id

    def assert_balance_card(self, client, user_id, group_id, state, amount, label):
        response = client.get(f"/index.html/id={user_id}?group={group_id}")
        self.assertEqual(response.status_code, 200)
        self.assertRegex(response.get_data(as_text=True),
                         rf'<div class="balance-card balance-card--{state}">\s*'
                         rf'<p>Your net balance</p>\s*<strong>{re.escape(amount)}</strong>\s*'
                         rf'<span>{re.escape(label)}</span>')

    def test_health_and_authentication(self):
        self.assertEqual(self.alice.get("/health").get_json(), {"status": "ok"})
        self.assertEqual(self.alice.get("/").status_code, 302)
        self.assertEqual(self.alice.post("/register", data={}).status_code, 400)
        user = self.register(self.alice, "alice")
        with closing(open_database(app.config["DATABASE"])) as db:
            stored = db.execute("SELECT password_hash FROM users WHERE id = ?", (user,)).fetchone()[0]
            self.assertNotEqual(stored, "test-password-123")
        self.assertEqual(self.post(self.alice, "/logout").status_code, 302)
        self.alice.get("/login")
        self.assertEqual(self.post(self.alice, "/login", username="alice", password="incorrect").status_code, 401)
        self.assertEqual(self.post(self.alice, "/login", username="alice", password="test-password-123").status_code, 302)

    def test_expense_and_repayment(self):
        alice_id = self.register(self.alice, "alice")
        bob_id = self.register(self.bob, "bob")
        self.assertEqual(self.post(self.alice, "/groups", name="Trip").status_code, 302)
        with closing(open_database(app.config["DATABASE"])) as db:
            group_id = db.execute("SELECT id FROM groups").fetchone()[0]
        self.assertEqual(self.bob.get(f"/index.html/id={bob_id}?group={group_id}").status_code, 404)
        self.assertEqual(self.post(self.alice, f"/groups/{group_id}/members", username="bob").status_code, 302)
        self.assertEqual(self.alice.get(f"/index.html/id={alice_id}?group={group_id}").status_code, 200)
        self.assertEqual(self.bob.get(f"/index.html/id={bob_id}?group={group_id}").status_code, 200)
        self.assert_balance_card(self.alice, alice_id, group_id, "settled", "0.00 RON", "Settled up")
        self.assert_balance_card(self.bob, bob_id, group_id, "settled", "0.00 RON", "Settled up")

        expense = dict(name="Dinner", amount="90", payer_id=alice_id, split_mode="exact", submission="a" * 32)
        expense.update({f"share_{alice_id}": "30", f"share_{bob_id}": "60"})
        for _ in range(2):
            self.assertEqual(self.post(self.alice, f"/groups/{group_id}/expenses", **expense).status_code, 302)
        with closing(open_database(app.config["DATABASE"])) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM expenses").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT SUM(amount) FROM expense_shares").fetchone()[0], 9000)
        self.assert_balance_card(self.alice, alice_id, group_id, "owed", "60.00 RON", "You are owed")
        self.assert_balance_card(self.bob, bob_id, group_id, "debt", "60.00 RON", "You owe")
        for _ in range(2):
            self.assertEqual(self.post(self.bob, f"/groups/{group_id}/payments", recipient_id=alice_id, amount=6000).status_code, 302)
        with closing(open_database(app.config["DATABASE"])) as db:
            self.assertEqual(db.execute("SELECT amount FROM payments").fetchall()[0][0], 6000)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM payments").fetchone()[0], 1)
        self.assert_balance_card(self.alice, alice_id, group_id, "settled", "0.00 RON", "Settled up")
        self.assert_balance_card(self.bob, bob_id, group_id, "settled", "0.00 RON", "Settled up")

    def test_profile_and_payment_details(self):
        alice_id = self.register(self.alice, "alice")
        bob_id = self.register(self.bob, "bob")
        self.assertEqual(self.post(self.alice, "/groups", name="Trip").status_code, 302)
        with closing(open_database(app.config["DATABASE"])) as db:
            group_id = db.execute("SELECT id FROM groups").fetchone()[0]
        self.assertEqual(self.post(self.alice, f"/groups/{group_id}/members", username="bob").status_code, 302)
        response = self.post(
            self.bob, "/profile", display_name="Bobby", full_name="Bob Șerban",
            email="bob+trip@example.com", phone="+40 (712) 345-678", iban="ro49 aaaa 1b31 0075 9384 0000",
            revolut_username="@bobby",
        )
        self.assertEqual(response.status_code, 302)
        dashboard = f"/index.html/id={alice_id}?group={group_id}"
        self.assertNotIn("RO49AAAA1B31007593840000", self.alice.get(dashboard).get_data(as_text=True))
        expense = dict(name="Dinner", amount="90", payer_id=bob_id, split_mode="exact")
        expense.update({f"share_{alice_id}": "60", f"share_{bob_id}": "30"})
        self.assertEqual(self.post(self.alice, f"/groups/{group_id}/expenses", **expense).status_code, 302)
        page = self.alice.get(dashboard).get_data(as_text=True)
        self.assertIn("Bobby", page)
        self.assertIn("Payment details", page)
        self.assertIn("RO49AAAA1B31007593840000", page)
        self.assertIn("https://revolut.me/bobby", page)
        self.assertEqual(self.post(
            self.bob, "/profile", revolut_username="bobby2", revolut_link="https://revolut.me/bob-custom",
        ).status_code, 302)
        page = self.alice.get(dashboard).get_data(as_text=True)
        self.assertIn('href="https://revolut.me/bob-custom"', page)
        self.assertNotIn('href="https://revolut.me/bobby2"', page)
        self.assertEqual(self.post(self.bob, "/profile", revolut_username="bobby2").status_code, 302)
        self.assertIn('href="https://revolut.me/bobby2"', self.alice.get(dashboard).get_data(as_text=True))
        self.assertEqual(self.post(self.bob, "/profile", display_name="").status_code, 302)
        self.assertNotIn("Bobby", self.alice.get(dashboard).get_data(as_text=True))

    def test_invalid_profile_fields_do_not_update_profile(self):
        self.register(self.alice, "alice")
        self.assertEqual(self.post(self.alice, "/profile", email="alice@example.com").status_code, 302)
        invalid = {
            "email": "alice..trip@-example.com",
            "phone": "+40 CALL NOW",
            "full_name": "123",
            "display_name": "a" * 81,
            "iban": "RO49AAAA1B31007593840001",
            "revolut_username": "@alice trip",
            "revolut_link": "https://revolut.me.example.com/alice",
        }
        response = self.post(self.alice, "/profile", **invalid)
        self.assertEqual(response.status_code, 422)
        for field in invalid:
            self.assertIn(f'aria-describedby="error-{field}"', response.get_data(as_text=True))
        with closing(open_database(app.config["DATABASE"])) as db:
            saved = db.execute("SELECT email, display_name FROM users WHERE username = 'alice'").fetchone()
            self.assertEqual(tuple(saved), ("alice@example.com", "alice"))


if __name__ == "__main__":
    unittest.main()
