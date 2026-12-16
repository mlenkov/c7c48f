"""Зашифрованное хранение секретов.

Секреты не пишутся в plaintext, не возвращаются в MCP и не логируются.
Bootstrap-ключ задаётся только через env `MAIS_MCP_TOKEN_ENCRYPTION_KEY`.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken


def resolve_key() -> str:
    key = os.environ.get("MAIS_MCP_TOKEN_ENCRYPTION_KEY", "")
    if key:
        return key
    try:
        from storage import app_config
        cfg = app_config.load()
        key = str(cfg.get("token_encryption_key") or "").strip()
        if key:
            return key
    except Exception:
        pass
    raise ValueError("MAIS_MCP_TOKEN_ENCRYPTION_KEY is not set")


def encrypt_value(key: str, value: str) -> str:
    return Fernet(key.encode("utf-8")).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_value(key: str, token: str) -> str:
    try:
        return Fernet(key.encode("utf-8")).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Cannot decrypt secret") from exc


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class SecretStore:
    """DB-backed encrypted key/value store.

    `ref` is a stable secret record id (for example connection token ref).
    Values are encrypted individually inside a JSON payload.
    """

    def __init__(self, ref: str, key: str | None = None):
        self.ref = str(ref)
        self._key = key

    @property
    def key(self) -> str:
        if not self._key:
            self._key = resolve_key()
        return self._key

    def put(self, name: str, value: str) -> None:
        from storage import db

        data = self._load()
        data[name] = encrypt_value(self.key, value)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        db.execute(
            "INSERT INTO secrets(ref, payload_enc, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(ref) DO UPDATE SET payload_enc=excluded.payload_enc, updated_at=excluded.updated_at",
            (self.ref, payload, _now()),
        )

    def get(self, name: str) -> str | None:
        data = self._load()
        raw = data.get(name)
        if raw is None:
            return None
        return decrypt_value(self.key, raw)

    def delete(self) -> None:
        from storage import db

        db.execute("DELETE FROM secrets WHERE ref=?", (self.ref,))

    def _load(self) -> dict:
        from storage import db

        row = db.query_one("SELECT payload_enc FROM secrets WHERE ref=?", (self.ref,))
        if row is None or not row["payload_enc"]:
            return {}
        try:
            data = json.loads(row["payload_enc"])
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


def generate_key() -> str:
    return Fernet.generate_key().decode("ascii")
