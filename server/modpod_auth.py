"""Persistent password verifier and signed, expiring browser sessions."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time

COOKIE = "__Host-modpod_session"
SESSION_SECONDS = 30 * 24 * 60 * 60
ITERATIONS = 600_000


def config_path():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise ValueError("LOCALAPPDATA ontbreekt. Start als je eigen Windows-gebruiker.")
    return Path(local) / "modPod" / "auth.json"


def verifier(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)


class Auth:
    def __init__(self, path):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != 1:
            raise ValueError("Onbekend wachtwoordbestand")
        self.salt = bytes.fromhex(data["salt"])
        self.expected = bytes.fromhex(data["verifier"])
        self.secret = bytes.fromhex(data["session_key"])
        if (len(self.salt), len(self.expected), len(self.secret)) != (16, 32, 32):
            raise ValueError("Ongeldig wachtwoordbestand")
        self.lock = threading.Lock()
        self.attempts = []

    @classmethod
    def create(cls, path, password):
        if not 12 <= len(password) <= 256 or not password.strip():
            raise ValueError("Gebruik minstens 12 tekens, bijvoorbeeld een wachtwoordzin.")
        salt = secrets.token_bytes(16)
        data = dict(version=1, salt=salt.hex(), verifier=verifier(password, salt).hex(),
                    session_key=secrets.token_hex(32))
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as out:
            tmp = Path(out.name)
            json.dump(data, out)
        try:
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return cls(path)

    def check_password(self, username, password):
        # Shared limiter: the fixed reverse proxy is our only trusted peer.
        now = time.monotonic()
        with self.lock:
            self.attempts = [x for x in self.attempts if now - x < 60]
            if len(self.attempts) >= 5:
                return None
            self.attempts.append(now)
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            return False
        return hmac.compare_digest(verifier(password, self.salt), self.expected) and username == "ej"

    def issue(self):
        payload = f"{int(time.time()) + SESSION_SECONDS}.{secrets.token_hex(16)}"
        signature = hmac.new(self.secret, payload.encode("ascii"), hashlib.sha256).hexdigest()
        return payload + "." + signature

    def valid(self, token):
        if not isinstance(token, str) or len(token) > 160:
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        expiry, nonce, signature = parts
        if not expiry.isascii() or not expiry.isdigit() or len(expiry) > 12:
            return False
        if len(nonce) != 32 or len(signature) != 64:
            return False
        try:
            expected = hmac.new(self.secret, f"{expiry}.{nonce}".encode("ascii"),
                                hashlib.sha256).hexdigest()
            return (int(time.time()) < int(expiry) <= int(time.time()) + SESSION_SECONDS
                    and hmac.compare_digest(signature, expected))
        except (UnicodeError, ValueError, TypeError):
            return False


def session_cookie(token="", logout=False):
    age = 0 if logout else SESSION_SECONDS
    return f"{COOKIE}={token}; Path=/; Max-Age={age}; Secure; HttpOnly; SameSite=Lax"
