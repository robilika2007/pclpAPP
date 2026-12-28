import re
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

from requests import Response

from app import app, initialize_app
from createDB import create_database, open_database
from phone_push import application_server_key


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
        response = self.post(client, "/register", username=username, email=f"{username}@example.com",
                             password="test-password-123")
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

    def test_group_invite_survives_registration_and_requires_confirmation(self):
        self.register(self.alice, "alice")
        created = self.post(self.alice, "/groups", name="Trip", theme="blue")
        group_id = int(created.location.split("group=")[1])
        share_path = f"/groups/{group_id}/invite"
        share = self.alice.get(share_path).get_data(as_text=True)
        self.assertIn("<svg", share)
        path = re.search(r'value="http://localhost(/invite/[^"]+)"', share)[1]
        self.assertEqual(self.bob.get(path).location, "/login")
        self.bob.get("/register")
        registered = self.post(self.bob, "/register", username="bob", email="bob@example.com",
                               password="test-password-123")
        self.assertEqual(registered.location, path)
        self.assertIn(b"Join Trip?", self.bob.get(path).data)
        self.assertEqual(self.bob.get(share_path).status_code, 404)
        self.assertEqual(self.bob.post(path).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.post(self.bob, path).location, f"/index.html/id=2?group={group_id}")
        self.assertEqual(self.alice.get("/notifications").data.count(b"bob joined the group"), 1)
        self.assertEqual(self.bob.get(share_path).status_code, 403)
        self.assertEqual(self.bob.get(path + "invalid").status_code, 404)

    def test_promote_leave_and_rejoin(self):
        alice, bob, group = self.group_with_bob()
        base = f"/groups/{group}"
        self.assertEqual(self.post(self.bob, f"{base}/members/{bob}/admin").status_code, 403)
        promoted = self.post(self.alice, f"{base}/members/{bob}/admin")
        self.assertEqual(promoted.status_code, 302)
        self.assertIn(b"bob is now a group admin.", self.alice.get(promoted.location).data)
        self.assertIn(b"Copy invite link", self.bob.get(base + "/invite").data)
        self.post(self.bob, base + "/leave")
        self.assertEqual(self.bob.get(base + "/invite").status_code, 404)
        self.post(self.alice, base + "/members", username="bob")
        self.assertEqual(self.bob.get(base + "/invite").status_code, 403)
        self.post(self.alice, base + "/leave")
        self.assertEqual(self.bob.get(base + "/invite").status_code, 200)

    def test_group_order_is_personal_and_requires_current_memberships(self):
        alice, bob, trip = self.group_with_bob()
        created = self.post(self.alice, "/groups", name="Weekend", theme="blue")
        weekend = int(created.location.split("group=")[1])
        self.post(self.alice, f"/groups/{weekend}/members", username="bob")
        self.post(self.alice, "/groups/order", group_id=[str(trip), str(weekend)])
        self.post(self.alice, "/groups/order", group_id=[str(weekend), "999"])
        for client, user, first, second in (
            (self.alice, alice, trip, weekend), (self.bob, bob, weekend, trip),
        ):
            page = client.get(f"/index.html/id={user}").get_data(as_text=True)
            self.assertLess(page.index(f"?group={first}"), page.index(f"?group={second}"))

    def test_owner_can_leave_with_credit_and_pending_shopping(self):
        alice, bob, group = self.group_with_bob()
        base = f"/groups/{group}"
        self.post(self.alice, base + "/expenses", name="Train", payer_id=alice, amount="12", split_mode="equal")
        self.post(self.alice, base + "/shopping", name="Groceries")
        self.post(self.alice, base + "/shopping/1/items", name="Milk", requester_id=alice)
        self.assertEqual(self.post(self.alice, base + "/leave").location, "/index.html")
        self.assertNotIn(b"Trip", self.alice.get(f"/index.html/id={alice}").data)
        self.assertEqual(self.alice.get(f"/index.html/id={alice}?group={group}").status_code, 404)
        self.assertEqual(self.alice.get(base + "/shopping/1/checkout").status_code, 404)
        dashboard = f"/index.html/id={bob}?group={group}"
        page = self.bob.get(dashboard)
        self.assertIn(b"alice (former member)", page.data)
        self.assertIn(b"Payment details", page.data)
        self.assertEqual(self.bob.get(base + "/invite").status_code, 200)
        self.assert_balance_card(self.bob, bob, group, "debt", "6.00 RON", "You owe")
        result = self.post(self.bob, base + "/shopping/1/checkout", payer_id=bob, price_1="2")
        self.assertEqual(result.status_code, 422)
        self.assertIn(b"The requester left the group", result.data)
        self.post(self.bob, base + "/payments", recipient_id=alice, amount=600)
        self.assert_balance_card(self.bob, bob, group, "settled", "0.00 RON", "Settled up")
        self.assertNotIn(b"alice (former member)", self.bob.get(dashboard).data)

    def test_admin_removal_retains_debt_and_blocks_access_until_readded(self):
        alice, bob, group = self.group_with_bob()
        charlie = app.test_client()
        admin = self.register(charlie, "charlie")
        base = f"/groups/{group}"
        self.post(self.alice, base + "/members", username="charlie")
        self.post(self.alice, base + f"/members/{admin}/admin")
        invite = re.search(r'value="http://localhost(/invite/[^"]+)"',
                           self.alice.get(base + "/invite").get_data(as_text=True))[1]
        self.post(self.alice, base + "/expenses", name="Dinner", payer_id=alice, amount="10",
                  split_mode="exact", **{f"share_{bob}": "10"})
        remove = base + f"/members/{bob}/remove"
        self.assertEqual(self.post(self.bob, base + f"/members/{admin}/remove").status_code, 403)
        self.assertEqual(self.post(charlie, base + f"/members/{alice}/remove").status_code, 403)
        self.assertEqual(charlie.post(remove).status_code, 400)
        self.assertEqual(self.post(charlie, remove).status_code, 302)
        self.assertEqual(self.post(charlie, remove).status_code, 404)
        self.assertEqual(self.post(self.bob, invite).status_code, 404)
        self.assertNotIn(b"Trip", self.bob.get(f"/index.html/id={bob}").data)
        self.assertEqual(self.post(self.bob, base + "/payments", recipient_id=alice, amount=1000).status_code, 404)
        self.assert_balance_card(self.alice, alice, group, "owed", "10.00 RON", "You are owed")
        page = self.alice.get(f"/index.html/id={alice}?group={group}")
        self.assertIn(b"Mark as received", page.data)
        for _ in range(2):
            self.post(self.alice, base + "/payments", former_sender_id=bob, paid_amount="4", payment_version=0)
        self.assert_balance_card(self.alice, alice, group, "owed", "6.00 RON", "You are owed")
        self.post(charlie, base + "/members", username="bob")
        self.assert_balance_card(self.bob, bob, group, "debt", "6.00 RON", "You owe")

    def group_with_bob(self):
        alice_id = self.register(self.alice, "alice")
        bob_id = self.register(self.bob, "bob")
        response = self.post(self.alice, "/groups", name="Trip", theme="blue")
        group_id = int(response.location.split("group=")[1])
        self.assertEqual(self.post(self.alice, f"/groups/{group_id}/members", username="bob").status_code, 302)
        return alice_id, bob_id, group_id

    def test_notification_inbox_is_private_date_grouped_and_ordered(self):
        alice, bob, group = self.group_with_bob()
        charlie = app.test_client()
        self.register(charlie, "charlie")
        base = f"/groups/{group}"
        self.post(self.alice, base + "/members", username="charlie")
        self.post(charlie, base + "/leave")

        with closing(open_database(app.config["DATABASE"])) as connection, connection:
            connection.execute("UPDATE notifications SET created_at = 946728000")
        expense = dict(name="Dinner <special>", amount="30", payer_id=alice, split_mode="exact",
                       submission="a" * 32, **{f"share_{bob}": "30"})
        for _ in range(2):
            self.post(self.alice, base + "/expenses", **expense)

        page = self.bob.get("/notifications").get_data(as_text=True)
        self.assertIn("Notifications, 4 unread", page)
        self.assertEqual(page.count('class="inbox-day"'), 2)
        self.assertEqual(page.count("Dinner &lt;special&gt;"), 1)
        self.assertLess(page.index("Dinner"), page.index("charlie left the group"))
        self.assertLess(page.index("charlie left the group"), page.index("alice added charlie"))
        self.assertIn("alice added you to the group", page)
        self.assertNotIn(b"Dinner", self.alice.get("/notifications").data)
        self.assertNotIn(b"Dinner", charlie.get("/notifications").data)
        self.assertEqual(app.test_client().get("/notifications").location, "/login")

        expense_notice = re.search(r'action="(/notifications/\d+/open)"', page)[1]
        self.assertEqual(self.post(charlie, expense_notice).status_code, 404)
        self.assertEqual(self.bob.post(expense_notice).status_code, 400)
        self.assertTrue(self.post(self.bob, expense_notice).location.endswith("#expense-calendar"))
        page = self.bob.get("/notifications").get_data(as_text=True)
        self.assertIn("Notifications, 3 unread", page)
        through = re.search(r'name="through" value="(\d+)"', page)[1]
        self.post(self.bob, "/notifications/read", through=through)
        self.assertNotIn(b" unread", self.bob.get("/notifications").data)
        self.assertIn(b"alice added you", charlie.get("/notifications").data)

    def test_payment_requests_and_settlements_notify_only_the_other_party(self):
        alice, bob, group = self.group_with_bob()
        base = f"/groups/{group}"
        requests_path = base + "/payment-requests"
        self.post(self.alice, base + "/expenses", name="Dinner", payer_id=alice, amount="30",
                  split_mode="exact", **{f"share_{bob}": "30"})
        self.assertIn(b"Request payment", self.alice.get(f"/index.html/id={alice}?group={group}").data)
        self.assertNotIn(b"Request payment", self.bob.get(f"/index.html/id={bob}?group={group}").data)
        with patch("app.deliver") as deliver_push:
            self.post(self.bob, requests_path, debtor_id=alice, amount=3000)
            self.post(self.alice, requests_path, debtor_id=bob, amount=3100)
            deliver_push.assert_not_called()
            for _ in range(2):
                self.post(self.alice, requests_path, debtor_id=bob, amount=3000)
            self.assertEqual([(call.args[1], call.args[2]) for call in deliver_push.call_args_list], [(bob, "request")])
            page = self.bob.get("/notifications").get_data(as_text=True)
            self.assertEqual(page.count("alice requested 30.00 RON"), 1)
            notice = re.search(r'action="(/notifications/\d+/open)"', page)[1]
            opened = self.post(self.bob, notice)
            self.assertIn(b"data-show-on-load", self.bob.get(opened.location).data)
            self.assert_balance_card(self.bob, bob, group, "debt", "30.00 RON", "You owe")

            for _ in range(2):
                self.post(self.bob, base + "/payments", recipient_id=alice, paid_amount="10", payment_version=0)
            self.post(self.alice, requests_path, debtor_id=bob, amount=3000)
            self.assertEqual([(call.args[1], call.args[2]) for call in deliver_push.call_args_list],
                             [(bob, "request"), (alice, "payment")])
            self.assertEqual(self.alice.get("/notifications").data.count(b"bob recorded a payment of 10.00 RON"), 1)
            self.assertNotIn(b"recorded a payment", self.bob.get("/notifications").data)

    def test_push_opt_in_sends_encrypted_alert_and_expires_invalid_device(self):
        alice, bob, group = self.group_with_bob()
        self.post(self.alice, f"/groups/{group}/expenses", name="Dinner", payer_id=alice, amount="30",
                  split_mode="exact", **{f"share_{bob}": "30"})
        endpoint = "https://fcm.googleapis.com/fcm/send/test-only"
        with app.test_client().get("/push-worker.js") as worker:
            self.assertEqual(worker.status_code, 200)
        self.assertEqual(app.test_client().get("/notifications/push/key").location, "/login")
        key = self.bob.get("/notifications/push/key").get_json()["key"]
        initialize_app()
        self.assertEqual(self.bob.get("/notifications/push/key").get_json()["key"], key)
        with closing(open_database(app.config["DATABASE"])) as connection:
            public = application_server_key(connection)
        options = dict(action="enable", endpoint=endpoint, p256dh=public, auth="A" * 22)
        self.assertEqual(self.bob.post("/notifications/push", data=options).status_code, 400)
        self.assertEqual(self.post(self.bob, "/notifications/push", **dict(options, endpoint="https://127.0.0.1/x"))
                         .status_code, 400)
        self.assertEqual(self.post(self.bob, "/notifications/push", **options).status_code, 204)

        gone = Response()
        gone.status_code = 410
        gone._content = b""
        with patch("requests.Session.post", return_value=gone) as transport:
            self.post(self.alice, f"/groups/{group}/payment-requests", debtor_id=bob, amount=3000)
        transport.assert_called_once()
        args, kwargs = transport.call_args
        self.assertEqual(args, (endpoint,))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["headers"]["content-encoding"], "aes128gcm")
        self.assertNotIn(b"requested a payment", kwargs["data"])
        self.assertIn(b'data-enabled="no"', self.bob.get("/notifications").data)
        self.assertIn(b"alice requested 30.00 RON", self.bob.get("/notifications").data)
        self.assertEqual(self.post(self.bob, "/notifications/push", **options).status_code, 204)
        self.post(self.bob, "/logout")
        with closing(open_database(app.config["DATABASE"])) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0], 0)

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

    def test_registration_requires_email_and_profile_cannot_change_it(self):
        registration = self.alice.get("/register").data
        self.assertIn(b'name="email" type="email"', registration)
        self.assertNotIn(b'name="email"', self.alice.get("/login").data)
        credentials = dict(username="alice", password="test-password-123")
        self.assertEqual(self.post(self.alice, "/register", **credentials).status_code, 422)
        for invalid in ("alice..trip@-example.com", "a" * 64 + "@" + ("b" * 63 + ".") * 3 + "com"):
            self.assertEqual(self.post(self.alice, "/register", email=invalid, **credentials).status_code, 422)
        email = "alice+trip@example.com"
        self.assertEqual(self.post(self.alice, "/register", email=f" {email} ", **credentials).status_code, 302)
        self.assertEqual(self.alice.get("/profile").status_code, 200)
        self.assertEqual(self.post(self.alice, "/profile", email="different@example.com",
                                   display_name="Ally").status_code, 302)
        profile = self.alice.get("/profile").get_data(as_text=True)
        self.assertIn(f'value="{email}" placeholder="Not provided" readonly', profile)
        with closing(open_database(app.config["DATABASE"])) as connection, connection:
            saved = connection.execute("SELECT email, display_name FROM users WHERE username = 'alice'").fetchone()
            self.assertEqual(tuple(saved), (email, "Ally"))
            # Accounts from before email was required can still edit the rest of their profile.
            connection.execute("UPDATE users SET email = '' WHERE username = 'alice'")
        self.assertEqual(self.post(self.alice, "/profile", phone="0712345678").status_code, 302)
        self.assertIn(b'value="" placeholder="Not provided" readonly', self.alice.get("/profile").data)

    def test_password_reset_requires_a_matching_account_and_a_single_use_code(self):
        user = self.register(self.alice, "alice")
        recovery = app.test_client()
        self.assertIn(b"Forgot password?", recovery.get("/login").data)
        recovery.get("/forgot-password")
        reset_form = dict(password="new-password-123", confirm_password="new-password-123")
        with patch.dict(app.config, SMTP_USERNAME="sender@example.com", SMTP_PASSWORD="fixture"), \
                patch("app.send_account_codes") as send:
            no_match = self.post(recovery, "/forgot-password", username="alice", email="wrong@example.com")
            self.assertEqual(no_match.location, "/account/verify")
            self.assertIn(b"If the username and email match", recovery.get(no_match.location).data)
            send.assert_not_called()
            started = self.post(recovery, "/forgot-password", username="alice", email="ALICE@example.com")
            self.assertEqual(started.location, no_match.location)
            recipient, subject, code = send.call_args.args[2][0]
            self.assertEqual((recipient, subject), ("alice@example.com", "Reset password"))
            self.assertRegex(code, r"^[0-9]{8}$")
        with closing(open_database(app.config["DATABASE"])) as connection:
            stored = connection.execute("SELECT old_code FROM account_challenges WHERE user_id = ?", (user,)).fetchone()
            self.assertEqual(len(stored["old_code"]), 32)
        self.assertEqual(self.post(recovery, "/account/verify", old_code="wrong", **reset_form).status_code, 422)
        with recovery.session_transaction() as browser_session:
            before_reset = dict(browser_session)
        self.assertEqual(self.post(recovery, "/account/verify", old_code=code, **reset_form).location, "/login")
        self.assertEqual(self.alice.get("/profile").location, "/login")
        with recovery.session_transaction() as browser_session:
            browser_session.update(before_reset)
        self.assertEqual(self.post(recovery, "/account/verify", old_code=code, **reset_form).status_code, 422)
        recovery.get("/login")
        self.assertEqual(self.post(recovery, "/login", username="alice", password="test-password-123").status_code, 401)
        self.assertEqual(self.post(recovery, "/login", username="alice", password=reset_form["password"]).status_code, 302)

    def test_email_change_verifies_both_addresses_and_password_change_uses_new_address(self):
        self.register(self.alice, "alice")
        credentials = dict(current_password="test-password-123")
        path = "/profile/change/email"
        with patch.dict(app.config, SMTP_USERNAME="sender@example.com", SMTP_PASSWORD="fixture"), \
                patch("app.send_account_codes") as send:
            self.assertEqual(self.post(self.alice, path, email="new@example.com",
                                       current_password="incorrect").status_code, 422)
            send.assert_not_called()
            self.assertEqual(self.post(self.alice, path, email="new@example.com", **credentials).location,
                             "/account/verify")
            old_delivery, new_delivery = send.call_args.args[2]
            self.assertEqual((old_delivery[0], new_delivery[0]), ("alice@example.com", "new@example.com"))
            self.bob.get("/login")
            self.assertEqual(self.post(self.bob, "/account/verify", old_code=old_delivery[2],
                                       new_code=new_delivery[2]).location, "/login")
            self.assertEqual(self.post(self.alice, "/account/verify", old_code=old_delivery[2]).status_code, 422)
            self.assertEqual(self.post(self.alice, "/account/verify", old_code=old_delivery[2],
                                       new_code=new_delivery[2]).location, "/login")
            self.alice.get("/login")
            response = self.post(self.alice, "/login", username="alice", password=credentials["current_password"])
            self.alice.get(response.location)
            self.assertIn(b'value="new@example.com"', self.alice.get("/profile").data)
            self.assertEqual(self.post(self.alice, "/profile/change/password", **credentials).location,
                             "/account/verify")
            recipient, subject, code = send.call_args.args[2][0]
            self.assertEqual((recipient, subject), ("new@example.com", "Change password"))
            self.assertEqual(self.post(self.alice, "/account/verify", old_code=code, password="updated-password-123",
                                       confirm_password="updated-password-123").location, "/login")

    def test_account_codes_expire_and_stop_working_after_five_failures(self):
        self.register(self.alice, "alice")
        reset_form = dict(password="new-password-123", confirm_password="new-password-123")
        recovery = app.test_client()
        recovery.get("/forgot-password")
        with patch.dict(app.config, SMTP_USERNAME="sender@example.com", SMTP_PASSWORD="fixture"), \
                patch("app.send_account_codes") as send:
            for expired in (True, False):
                self.post(recovery, "/forgot-password", username="alice", email="alice@example.com")
                code = send.call_args.args[2][0][2]
                if expired:
                    with closing(open_database(app.config["DATABASE"])) as connection, connection:
                        connection.execute("UPDATE account_challenges SET expires_at = 0")
                else:
                    wrong = "00000000" if code != "00000000" else "11111111"
                    for _ in range(5):
                        self.assertEqual(self.post(recovery, "/account/verify", old_code=wrong,
                                                   **reset_form).status_code, 422)
                self.assertEqual(self.post(recovery, "/account/verify", old_code=code, **reset_form).status_code, 422)

    def test_group_theme_requires_a_choice_and_only_managers_can_change_it(self):
        self.register(self.alice, "alice")
        bob = self.register(self.bob, "bob")
        self.post(self.alice, "/groups", name="Missing theme")
        self.post(self.alice, "/groups", name="Invalid theme", theme="invalid")
        with closing(open_database(app.config["DATABASE"])) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM groups").fetchone()[0], 0)

        created = self.post(self.alice, "/groups", name="Trip", theme="violet")
        group = int(created.location.split("group=")[1])
        other = self.post(self.alice, "/groups", name="Weekend", theme="teal").location
        other_group = int(other.split("group=")[1])
        theme_path = f"/groups/{group}/theme"
        owner_page = self.alice.get(created.location).data
        self.assertIn(b'<main class="dashboard" data-group-theme="violet">', owner_page)
        editor = owner_page.split(b'<ol id="group-editor">', 1)[1].split(b"</ol>", 1)[0]
        self.assertIn(b'<li data-group-theme="violet">', editor)
        self.assertIn(b'<li data-group-theme="teal">', editor)
        self.assertIn(b"Change theme for Trip", editor)
        self.assertIn(b"Change theme for Weekend", editor)
        self.assertEqual(self.post(self.bob, theme_path, theme="rose").status_code, 404)
        self.post(self.alice, f"/groups/{group}/members", username="bob")
        bob_page = f"/index.html/id={bob}?group={group}"
        self.assertNotIn(b"Change theme for Trip", self.bob.get(bob_page).data)
        self.assertEqual(self.post(self.bob, theme_path, theme="rose").status_code, 403)
        self.assertEqual(self.bob.post(theme_path, data={"theme": "rose"}).status_code, 400)
        self.post(self.alice, theme_path, theme="invalid")
        self.assertIn(b'<main class="dashboard" data-group-theme="violet">', self.bob.get(bob_page).data)
        self.post(self.alice, theme_path, theme="amber")
        self.assertIn(b'<main class="dashboard" data-group-theme="amber">', self.bob.get(bob_page).data)
        self.post(self.alice, f"/groups/{group}/members/{bob}/admin")
        self.post(self.alice, f"/groups/{other_group}/members", username="bob")
        bob_other_page = self.bob.get(f"/index.html/id={bob}?group={other_group}").data
        self.assertIn(b"Change theme for Trip", bob_other_page)
        self.assertNotIn(b"Change theme for Weekend", bob_other_page)
        updated = self.post(self.bob, theme_path, theme="rose")
        self.assertIn(b'id="edit-groups" open', self.bob.get(updated.location).data)
        initialize_app()
        self.assertIn(b'<main class="dashboard" data-group-theme="rose">', self.alice.get(created.location).data)
        self.assertIn(b'<main class="dashboard" data-group-theme="teal">', self.alice.get(other).data)

    def test_existing_groups_keep_the_blue_theme_after_migration(self):
        legacy = Path(self.temp.name) / "legacy.db"
        with closing(open_database(legacy)) as db:
            db.executescript("""
                CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT);
                CREATE TABLE groups (id INTEGER PRIMARY KEY, name TEXT, owner_id INTEGER REFERENCES users(id));
                INSERT INTO users VALUES (1, 'alice', 'unused');
                INSERT INTO groups VALUES (1, 'Legacy trip', 1);
            """)
        create_database(legacy)
        with closing(open_database(legacy)) as db:
            row = db.execute("SELECT name, owner_id, theme FROM groups WHERE id = 1").fetchone()
            self.assertEqual(tuple(row), ("Legacy trip", 1, "blue"))

    def test_dashboard_assets_are_served(self):
        alice_id, _, group_id = self.group_with_bob()
        page = self.alice.get(f"/index.html/id={alice_id}?group={group_id}")
        self.assertEqual(page.status_code, 200)
        assets = set(re.findall(r'(?:src|href)="(/static/[^"]+)"', page.get_data(as_text=True)))
        self.assertTrue(any(url.endswith(".css") for url in assets))
        self.assertTrue(any(url.endswith(".js") for url in assets))
        for url in assets:
            with self.subTest(asset=url), self.alice.get(url) as response:
                self.assertEqual(response.status_code, 200)
                self.assertNotEqual(response.mimetype, "text/html")
                self.assertTrue(response.data.strip())

    def test_reinitializing_database_preserves_group_expenses(self):
        alice_id, bob_id, group_id = self.group_with_bob()
        response = self.post(self.alice, f"/groups/{group_id}/expenses", name="Train tickets",
                             payer_id=alice_id, amount="18.50", split_mode="equal")
        self.assertEqual(response.status_code, 302)
        initialize_app()
        self.assert_balance_card(self.alice, alice_id, group_id, "owed", "9.25 RON", "You are owed")
        self.assert_balance_card(self.bob, bob_id, group_id, "debt", "9.25 RON", "You owe")

    def test_shopping_checkout_is_itemized_atomic_and_not_repeatable(self):
        alice, bob, group = self.group_with_bob()
        lists = f"/groups/{group}/shopping"
        self.post(self.bob, lists, name="Groceries")
        for item, requester in [("Milk", bob), ("Bread", alice), ("Apples", bob)]:
            self.post(self.alice, lists + "/1/items", name=item, requester_id=requester)
        initialize_app()
        page = self.bob.get(f"/index.html/id={bob}?group={group}").get_data(as_text=True)
        self.assertIn("Groceries", page)
        self.assertIn("<li>Milk</li>", page)
        checkout = lists + "/1/checkout"
        self.assertIn("Milk — bob", self.alice.get(checkout).get_data(as_text=True))
        prices = dict(payer_id=alice, price_1="2.01", price_2="3.99")
        self.assertEqual(self.post(self.alice, checkout, **prices).status_code, 422)
        prices["price_3"] = "0.99"
        self.assertEqual(self.post(self.alice, checkout, **prices).status_code, 302)
        self.assertEqual(self.post(self.alice, checkout, **prices).status_code, 404)
        self.assert_balance_card(self.alice, alice, group, "owed", "3.00 RON", "You are owed")
        with closing(open_database(app.config["DATABASE"])) as connection:
            expenses = connection.execute("SELECT amount, description FROM expenses").fetchall()
            self.assertEqual(len(expenses), 1)
            self.assertEqual(expenses[0]["amount"], 699)
            self.assertEqual(expenses[0]["description"].splitlines(),
                             ["Milk — bob: 2.01 RON", "Bread — alice: 3.99 RON", "Apples — bob: 0.99 RON"])
            for table in ("shopping_lists", "shopping_items"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        page = self.bob.get(f"/index.html/id={bob}?group={group}").get_data(as_text=True)
        self.assertNotIn("Finish shopping", page)
        self.assertEqual(self.bob.get("/notifications").data.count(b"alice added \xe2\x80\x9cGroceries"), 1)
        self.post(self.alice, f"/groups/{group}/expenses/1/delete")
        self.assert_balance_card(self.bob, bob, group, "settled", "0.00 RON", "Settled up")
        self.assertNotIn(b"Finish shopping", self.bob.get(f"/index.html/id={bob}?group={group}").data)
        self.post(self.alice, lists, name="New groceries")
        self.assertEqual(self.post(self.alice, checkout, **prices).status_code, 404)
        self.assertIn(b"New groceries", self.alice.get(lists + "/2/checkout").data)

    def test_checkout_edits_do_not_change_list_until_expense_is_saved(self):
        alice, bob, group = self.group_with_bob()
        lists = f"/groups/{group}/shopping"
        checkout = lists + "/1/checkout"
        self.post(self.alice, lists, name="Groceries")
        self.post(self.alice, lists + "/1/items", name="Milk", requester_id=bob)
        self.post(self.alice, lists + "/1/items", name="Bread", requester_id=alice)
        result = self.post(self.alice, checkout, edit_checkout="remove:1", payer_id=alice, price_2="2.50")
        self.assertEqual(result.status_code, 200)
        self.assertNotIn(b"Milk", result.data)
        self.assertIn(b'name="removed_item" value="1"', result.data)
        self.assertIn(b'value="2.50"', result.data)
        result = self.post(self.alice, checkout, edit_checkout="add", removed_item=1, price_2="2.50")
        self.assertIn(b'name="new_item" value="-1"', result.data)
        self.assertIn(b"Milk", self.alice.get(checkout).data)
        fields = {"payer_id": alice, "removed_item": 1, "new_item": -1, "price_2": "2.50",
                  "name_-1": "Rice", "requester_-1": bob, "price_-1": "invalid"}
        invalid = self.post(self.alice, checkout, **fields)
        self.assertEqual(invalid.status_code, 422)
        self.assertIn(b'value="Rice"', invalid.data)
        self.assertNotIn(b"Milk", invalid.data)
        fields["price_-1"] = "3.12"
        self.assertEqual(self.post(self.alice, checkout, **fields).status_code, 302)
        with closing(open_database(app.config["DATABASE"])) as connection:
            expense, = connection.execute("SELECT amount, description FROM expenses")
            self.assertEqual(expense["amount"], 562)
            self.assertEqual(expense["description"].splitlines(), ["Bread — alice: 2.50 RON", "Rice — bob: 3.12 RON"])

    def test_deleting_a_legacy_shopping_expense_does_not_restore_the_list(self):
        alice, _, group = self.group_with_bob()
        base = f"/groups/{group}"
        self.post(self.alice, base + "/expenses", name="Groceries", payer_id=alice, amount="10", split_mode="equal")
        with closing(open_database(app.config["DATABASE"])) as connection, connection:
            connection.execute("INSERT INTO shopping_lists VALUES (1, ?, 'Groceries', 1)", (group,))
            connection.execute("INSERT INTO shopping_items VALUES (1, 1, ?, 'Milk')", (alice,))
            # A legacy reopened list could still be referenced by an older correction.
            connection.execute(
                """INSERT INTO expenses (id, group_id, payer_id, amount, name, description, expense_date)
                   SELECT 2, group_id, payer_id, amount, name, description, expense_date FROM expenses WHERE id = 1"""
            )
            connection.execute("INSERT INTO expense_deletions VALUES (2, ?, 0, 1)", (alice,))
        self.assertEqual(self.post(self.alice, base + "/expenses/1/delete").status_code, 302)
        self.assertEqual(self.alice.get(base + "/shopping/1/checkout").status_code, 404)
        with closing(open_database(app.config["DATABASE"])) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM expense_deletions").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM shopping_items").fetchone()[0], 0)
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())

    def test_admin_can_revert_payment_and_delete_expense_without_replaying_old_forms(self):
        alice, bob, group = self.group_with_bob()
        base = f"/groups/{group}"
        expense = dict(name="Dinner", payer_id=alice, amount="30", split_mode="exact",
                       submission="c" * 32, **{f"share_{bob}": "30"})
        self.post(self.alice, base + "/expenses", **expense)
        old_payment = dict(recipient_id=alice, paid_amount="30", payment_version=0)
        self.post(self.bob, base + "/payments", **old_payment)
        delete = base + "/expenses/1/delete"
        revert = base + "/payments/1/revert"
        self.assertNotIn(b"Revert payment", self.bob.get(f"/index.html/id={bob}?group={group}").data)
        self.assertEqual(self.post(self.bob, delete).status_code, 403)
        self.assertEqual(self.post(self.bob, revert).status_code, 403)
        self.assertEqual(self.alice.post(revert).status_code, 400)
        other = self.post(self.alice, "/groups", name="Another group", theme="blue").location.split("group=")[1]
        self.assertEqual(self.post(self.alice, f"/groups/{other}/expenses/1/delete").status_code, 404)
        self.assertEqual(self.post(self.alice, f"/groups/{other}/payments/1/revert").status_code, 404)

        self.post(self.alice, base + f"/members/{bob}/admin")
        for _ in range(2):
            self.assertEqual(self.post(self.bob, revert).status_code, 302)
        self.post(self.bob, base + "/payments", **old_payment)
        self.post(self.bob, base + "/payments", recipient_id=alice, amount=3000)
        self.assert_balance_card(self.bob, bob, group, "debt", "30.00 RON", "You owe")
        self.assertIn(b"Reverted", self.alice.get(f"/index.html/id={alice}?group={group}").data)
        self.assertEqual(self.alice.get("/notifications").data.count(b"reverted a recorded payment"), 1)

        for _ in range(2):
            self.assertEqual(self.post(self.bob, delete).status_code, 302)
        self.post(self.alice, base + "/expenses", **expense)
        self.assert_balance_card(self.alice, alice, group, "settled", "0.00 RON", "Settled up")
        page = self.alice.get(f"/index.html/id={alice}?group={group}").data
        self.assertNotIn(b"<strong>Dinner</strong>", page)
        self.assertNotIn(b'id="calendar-expense-1"', page)
        self.assertEqual(self.alice.get("/notifications").data.count(b"deleted"), 1)
        with closing(open_database(app.config["DATABASE"])) as connection:
            for table in ("expenses", "payments", "expense_deletions", "payment_reversals"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1)

    def test_corrections_do_not_create_balances_for_former_group_members(self):
        alice, bob, group = self.group_with_bob()
        base = f"/groups/{group}"
        self.post(self.alice, base + "/expenses", name="Dinner", payer_id=alice, amount="30",
                  split_mode="exact", **{f"share_{bob}": "30"})
        self.post(self.bob, base + "/payments", recipient_id=alice, amount=3000)
        self.post(self.bob, base + "/leave")
        for path in (base + "/expenses/1/delete", base + "/payments/1/revert"):
            result = self.post(self.alice, path)
            self.assertIn(b"former members rejoin", self.alice.get(result.location).data)
        self.assert_balance_card(self.alice, alice, group, "settled", "0.00 RON", "Settled up")

    def test_shopping_mixed_item_splits(self):
        alice, bob, group = self.group_with_bob()
        lists = f"/groups/{group}/shopping"
        self.post(self.alice, lists, name="Dinner")
        for item in ["Bread", "Pizza", "Drinks", "Dessert", "Coffee"]:
            self.post(self.bob, lists + "/1/items", name=item, requester_id=bob)
        checkout = lists + "/1/checkout"
        fields = {"payer_id": alice, "price_1": "1", "price_2": "1.01", "price_3": "2",
                  "price_4": "3", "price_5": "4", "item_2_mode": "equal",
                  "item_3_mode": "exact", f"item_3_share_{alice}": "0.75", f"item_3_share_{bob}": "1.25",
                  "item_4_mode": "weighted", f"item_4_weight_{alice}": "1", f"item_4_weight_{bob}": "2",
                  "item_5_mode": "percent", f"item_5_percent_{alice}": "25", f"item_5_percent_{bob}": "70"}
        invalid = self.post(self.bob, checkout, **fields)
        self.assertEqual(invalid.status_code, 422)
        self.assertIn("Coffee: Percentages must add up", invalid.get_data(as_text=True))
        fields[f"item_5_percent_{bob}"] = "75"
        self.assertEqual(self.post(self.bob, checkout, **fields).status_code, 302)
        self.assert_balance_card(self.alice, alice, group, "owed", "7.75 RON", "You are owed")
        with closing(open_database(app.config["DATABASE"])) as connection:
            expense, = connection.execute("SELECT amount, description FROM expenses")
            self.assertEqual(expense["amount"], 1101)
            self.assertIn("split: equal — alice 0.51 RON, bob 0.50 RON", expense["description"])
            self.assertIn("split: percent — alice 1.00 RON, bob 3.00 RON", expense["description"])

    def test_invalid_split_leaves_ledger_unchanged(self):
        alice_id, bob_id, group_id = self.group_with_bob()
        response = self.post(self.alice, f"/groups/{group_id}/expenses", name="Dinner",
                             payer_id=alice_id, amount="30", split_mode="exact",
                             **{f"share_{alice_id}": "10", f"share_{bob_id}": "15"})
        self.assertEqual(response.status_code, 422)
        self.assertRegex(response.get_data(as_text=True), r'<dialog[^>]+id="add-expense"[^>]+data-show-on-load')
        self.assertIn(b'id="expense-error"', response.data)
        with closing(open_database(app.config["DATABASE"])) as db:
            for table in ("expenses", "expense_shares", "expense_submissions"):
                with self.subTest(table=table):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_expense_and_repayment(self):
        alice_id = self.register(self.alice, "alice")
        bob_id = self.register(self.bob, "bob")
        self.assertEqual(self.post(self.alice, "/groups", name="Trip", theme="blue").status_code, 302)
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
        self.assertEqual(self.post(self.alice, "/groups", name="Trip", theme="blue").status_code, 302)
        with closing(open_database(app.config["DATABASE"])) as db:
            group_id = db.execute("SELECT id FROM groups").fetchone()[0]
        self.assertEqual(self.post(self.alice, f"/groups/{group_id}/members", username="bob").status_code, 302)
        response = self.post(
            self.bob, "/profile", display_name="Bobby", full_name="Bob Șerban",
            phone="+40 (712) 345-678", iban="ro49 aaaa 1b31 0075 9384 0000",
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
        self.assertIn("mailto:bob@example.com", page)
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
        invalid = {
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

    def test_partial_repayment_keeps_remainder_and_rejects_repeated_submission(self):
        alice_id, bob_id, group_id = self.group_with_bob()
        self.post(self.alice, f"/groups/{group_id}/expenses", name="Dinner", payer_id=alice_id,
                  amount="50", split_mode="exact", **{f"share_{bob_id}": "50"})
        path = f"/groups/{group_id}/payments"
        for invalid in ("0", "50.01", "-1", "5.555"):
            self.post(self.bob, path, recipient_id=alice_id, paid_amount=invalid, payment_version=0)
        for _ in range(2):
            self.assertEqual(self.post(self.bob, path, recipient_id=alice_id, paid_amount="20,00",
                                       payment_version=0).status_code, 302)
        self.assert_balance_card(self.bob, bob_id, group_id, "debt", "30.00 RON", "You owe")
        with closing(open_database(app.config["DATABASE"])) as db:
            payments = db.execute("SELECT id, amount FROM payments").fetchall()
            self.assertEqual([payment["amount"] for payment in payments], [2000])
        self.post(self.bob, path, recipient_id=alice_id, paid_amount="30", payment_version=payments[0]["id"])
        self.assert_balance_card(self.bob, bob_id, group_id, "settled", "0.00 RON", "Settled up")

    def test_creditor_can_record_partial_and_full_repayments(self):
        alice, bob, group = self.group_with_bob()
        outsider = app.test_client()
        charlie = self.register(outsider, "charlie")
        base = f"/groups/{group}"
        self.post(self.alice, base + "/expenses", name="Dinner", payer_id=alice, amount="30",
                  split_mode="exact", **{f"share_{bob}": "30"})
        page = self.alice.get(f"/index.html/id={alice}?group={group}").data
        self.assertIn(b"Mark as received", page)
        self.assertIn(b"Request payment", page)
        self.assertNotIn(b"Mark as received", self.bob.get(f"/index.html/id={bob}?group={group}").data)
        path = base + "/payments"
        self.assertEqual(self.post(self.alice, path, sender_id=charlie, paid_amount="10",
                                   payment_version=0).status_code, 404)
        self.assertEqual(self.post(outsider, path, sender_id=bob, paid_amount="10",
                                   payment_version=0).status_code, 404)
        self.post(self.bob, path, sender_id=alice, paid_amount="10", payment_version=0)
        self.post(self.alice, path, sender_id=bob, paid_amount="30.01", payment_version=0)
        self.post(self.alice, path, sender_id=bob, paid_amount="10")
        with patch("app.deliver") as deliver_push:
            self.post(self.alice, path, sender_id=bob, paid_amount="10", payment_version=0)
            self.post(self.bob, path, recipient_id=alice, paid_amount="10", payment_version=0)
            self.post(self.alice, path, sender_id=bob, paid_amount="10", payment_version=0)
            deliver_push.assert_called_once()
            self.assertEqual(deliver_push.call_args.args[1:3], (bob, "payment"))
        with closing(open_database(app.config["DATABASE"])) as connection:
            payments = connection.execute("SELECT id, sender_id, recipient_id, amount FROM payments").fetchall()
            self.assertEqual([tuple(row)[1:] for row in payments], [(bob, alice, 1000)])
        self.assertIn(b"alice recorded receiving 10.00 RON from you", self.bob.get("/notifications").data)
        self.assert_balance_card(self.alice, alice, group, "owed", "20.00 RON", "You are owed")
        self.post(self.alice, path, sender_id=bob, paid_amount="20", payment_version=payments[0]["id"])
        self.assert_balance_card(self.alice, alice, group, "settled", "0.00 RON", "Settled up")
        self.assert_balance_card(self.bob, bob, group, "settled", "0.00 RON", "Settled up")

    def test_weighted_and_percentage_splits_allocate_every_ban(self):
        alice_id, bob_id, group_id = self.group_with_bob()
        path = f"/groups/{group_id}/expenses"
        for mode, field, first, second in (
            ("weighted", "weight", "1.5", "2"),
            ("weighted", "weight", "0", "0"),
            ("percent", "percent", "25", "74.99"),
        ):
            with self.subTest(mode=mode, first=first, second=second):
                response = self.post(self.alice, path, name="Invalid", payer_id=alice_id, amount="10.01",
                                     split_mode=mode, **{f"{field}_{alice_id}": first, f"{field}_{bob_id}": second})
                self.assertEqual(response.status_code, 422)
        for mode, field, first, second in (
            ("weighted", "weight", "1", "2"),
            ("percent", "percent", "33,33", "66.67"),
        ):
            response = self.post(self.alice, path, name=mode, payer_id=alice_id, amount="10.01",
                                 split_mode=mode, **{f"{field}_{alice_id}": first, f"{field}_{bob_id}": second})
            self.assertEqual(response.status_code, 302)
        with closing(open_database(app.config["DATABASE"])) as db:
            rows = db.execute("SELECT amount FROM expense_shares ORDER BY expense_id, user_id").fetchall()
            self.assertEqual([row["amount"] for row in rows], [334, 667, 334, 667])

    def test_calendar_month_and_owner_member_shortcut(self):
        alice_id, bob_id, group_id = self.group_with_bob()
        with patch("app.today", return_value=date(2025, 1, 31)):
            self.post(self.alice, f"/groups/{group_id}/expenses", name="January dinner", payer_id=alice_id,
                      description="Calendar detail", amount="50", split_mode="equal")
        with patch("app.today", return_value=date(2025, 1, 27)):
            self.post(self.alice, f"/groups/{group_id}/expenses", name="Earlier expense", payer_id=alice_id,
                      amount="10", split_mode="equal")
        with patch("app.today", return_value=date(2025, 2, 1)):
            dashboard = f"/index.html/id={alice_id}?group={group_id}"
            february = self.alice.get(dashboard).get_data(as_text=True)
            self.assertIn("February 2025", february)
            self.assertIn('href="#add-member"', february)
            self.assertIn('<details class="calendar-month-view">', february)
            self.assertEqual(re.findall(r'<time datetime="([^"]+)"', february), [
                "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31", "2025-02-01",
            ])
            self.assertIn('data-open-dialog="calendar-expense-1"', february)
            self.assertNotIn('data-open-dialog="calendar-expense-2"', february)
            january = self.alice.get(f"{dashboard}&month=2025-01").get_data(as_text=True)
            self.assertIn("January 2025", january)
            self.assertIn('<details class="calendar-month-view" open>', january)
            self.assertEqual(january.count('data-open-dialog="calendar-expense-1"'), 3)
            self.assertEqual(january.count('id="day-2025-01-31"'), 1)
            self.assertEqual(january.count('data-open-dialog="day-2025-01-31"'), 2)
            self.assertIn('id="day-2025-02-01"', january)
            self.assertEqual(january.count('id="calendar-expense-1"'), 1)
            self.assertIn('data-open-dialog="calendar-expense-2"', january)
            self.assertIn('aria-labelledby="calendar-title-1"', january)
            self.assertIn("Calendar detail", january)
            self.assertIn("February 2025", self.alice.get(f"{dashboard}&month=invalid").get_data(as_text=True))
            bob_page = self.bob.get(f"/index.html/id={bob_id}?group={group_id}").get_data(as_text=True)
            self.assertNotIn('href="#add-member"', bob_page)
            self.assertEqual(self.post(self.bob, f"/groups/{group_id}/members", username="alice").status_code, 403)
            private_group = self.post(self.alice, "/groups", name="Private trip", theme="blue").location
            isolated = self.alice.get(f"{private_group}&month=2025-01").get_data(as_text=True)
            self.assertNotIn("January dinner", isolated)

    def test_calendar_shows_each_users_net_expenses_for_the_day(self):
        alice_id, bob_id, group_id = self.group_with_bob()
        expenses = f"/groups/{group_id}/expenses"
        with patch("app.today", return_value=date(2025, 2, 1)):
            self.post(self.alice, expenses, name="Dinner", payer_id=alice_id, amount="50", split_mode="equal")
            self.post(self.bob, expenses, name="Taxi", payer_id=bob_id, amount="20", split_mode="equal")
            self.post(self.bob, f"/groups/{group_id}/payments", recipient_id=alice_id, amount=1500)
        with patch("app.today", return_value=date(2025, 2, 2)):
            self.post(self.bob, expenses, name="Tickets", payer_id=bob_id, amount="24", split_mode="equal")
            alice = self.alice.get(f"/index.html/id={alice_id}?group={group_id}").get_data(as_text=True)
            bob = self.bob.get(f"/index.html/id={bob_id}?group={group_id}").get_data(as_text=True)

        # Both views show the same expense-only amount, even after repayment.
        self.assertEqual(alice.count('title="You are owed 15.00 RON from expenses on 2025-02-01"'), 2)
        self.assertEqual(bob.count('title="You owe 15.00 RON from expenses on 2025-02-01"'), 2)
        self.assertIn('title="You owe 12.00 RON from expenses on 2025-02-02"', alice)
        self.assertIn('title="No net expense balance from expenses on 2025-01-31"', alice)


if __name__ == "__main__":
    unittest.main()
