"""Standards-based Web Push for payment alerts."""

import base64
import json
import re
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from pywebpush import WebPushException, webpush


DEVICE_COOKIE = "split_ledger_push_device"
PAYMENT_ALERTS = {
    "request": "Someone requested a payment. Open Split Ledger to see it.",
    "payment": "Someone recorded a payment to you. Open Split Ledger to see it.",
}

# Subscription endpoints are supplied by browsers, not trusted URL destinations.
PUSH_ENDPOINT = re.compile(
    r"https://(?:fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|"
    r"(?:[a-z0-9-]+\.)*push\.apple\.com|[a-z0-9-]+\.notify\.windows\.com)"
    r"/[!-~]{1,2048}"
)


class PushSession(requests.Session):
    def post(self, url, **kwargs):
        return super().post(url, allow_redirects=False, **kwargs)


def valid_subscription(endpoint, public_key, auth):
    if not PUSH_ENDPOINT.fullmatch(endpoint) or "\\" in endpoint or urlsplit(endpoint).fragment:
        return False
    if not re.fullmatch(r"[A-Za-z0-9_-]{87}", public_key) or not re.fullmatch(r"[A-Za-z0-9_-]{22}", auth):
        return False
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.urlsafe_b64decode(public_key + "="))
    except ValueError:
        return False
    return True


def vapid_key(connection):
    row = connection.execute("SELECT value FROM app_settings WHERE name = 'push_vapid_key'").fetchone()
    if row is not None:
        return Vapid.from_der(row["value"].encode())

    key = Vapid()
    key.generate_keys()
    private = key.private_key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with connection:
        connection.execute("INSERT OR IGNORE INTO app_settings VALUES ('push_vapid_key', ?)",
                           (base64.urlsafe_b64encode(private).decode(),))
    # Concurrent workers use the same winner.
    return vapid_key(connection)


def application_server_key(connection):
    public = vapid_key(connection).public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return base64.urlsafe_b64encode(public).decode().rstrip("=")


def deliver(connection, user_id, kind, logger):
    devices = connection.execute(
        "SELECT * FROM push_subscriptions WHERE user_id = ?", (user_id,)
    ).fetchall()
    if not devices:
        return
    # The RFC allows an HTTPS contact URI. py-vapid's default validator only
    # accepts bare origins, but our contact is the project's GitHub page.
    key = Vapid(private_key=vapid_key(connection).private_key, conf={"no-strict": True})
    with PushSession() as client:
        for device in devices:
            if not valid_subscription(device["endpoint"], device["p256dh"], device["auth"]):
                continue
            try:
                webpush(
                    subscription_info={"endpoint": device["endpoint"],
                                       "keys": {"p256dh": device["p256dh"], "auth": device["auth"]}},
                    data=json.dumps({"body": PAYMENT_ALERTS[kind]}),
                    vapid_private_key=key,
                    vapid_claims={"sub": "https://github.com/robilika2007/pclpAPP"},
                    ttl=3600,
                    timeout=2,
                    requests_session=client,
                )
            except WebPushException as error:
                status = error.response.status_code if error.response is not None else None
                if status in {404, 410}:
                    with connection:
                        connection.execute(
                            "DELETE FROM push_subscriptions WHERE device_id = ? AND user_id = ? "
                            "AND endpoint = ? AND p256dh = ? AND auth = ?",
                            (device["device_id"], user_id, device["endpoint"], device["p256dh"], device["auth"]),
                        )
                else:
                    logger.warning("Web Push delivery failed (status %s).", status)
            except requests.RequestException:
                logger.warning("Web Push service could not be reached.")
