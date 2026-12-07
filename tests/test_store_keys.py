"""Keys derived from the store's key: the cookie key and the index keys.

They are derived from the 32 bytes of the Fernet key itself. Fernet's private
attributes are never read: cryptography 51 moved Fernet to Rust and dropped
them, which stopped the gateway from starting.
"""

from __future__ import annotations

import base64
import hashlib
import hmac

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from mail_mcp.fulltext import KEY_PURPOSE
from mail_mcp.store import ConnectionStore


def _hkdf(material: bytes, purpose: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=purpose).derive(material)


def test_derived_keys_come_from_the_key_bytes(tmp_path, monkeypatch):
    key = Fernet.generate_key()
    monkeypatch.setenv("MAIL_SECRET_KEY", key.decode())
    store = ConnectionStore(tmp_path / "store.json")
    raw = base64.urlsafe_b64decode(key)
    # The same derivation as before the fix, so existing index snapshots and
    # browser sessions stay valid.
    assert store.derived_keys(KEY_PURPOSE) == [_hkdf(raw, KEY_PURPOSE)]
    assert store.session_secret() == hmac.new(
        raw, b"mail-mcp session cookie", hashlib.sha256
    ).hexdigest()


def test_older_keys_are_derived_too(tmp_path, monkeypatch):
    """A passphrase also brings the key earlier releases derived from it."""
    monkeypatch.setenv("MAIL_SECRET_KEY", "correct horse battery staple")
    store = ConnectionStore(tmp_path / "store.json")
    keys = store.derived_keys(b"purpose")
    old = hashlib.sha256(b"correct horse battery staple").digest()
    assert len(keys) == 2
    assert keys[1] == _hkdf(old, b"purpose")
    assert keys[0] != keys[1]


def test_a_key_file_is_read_and_derived(tmp_path, monkeypatch):
    path = tmp_path / "keys" / "secret.key"
    monkeypatch.delenv("MAIL_SECRET_KEY", raising=False)
    monkeypatch.setenv("MAIL_SECRET_KEY_FILE", str(path))
    first = ConnectionStore(tmp_path / "store.json").derived_keys(b"x")
    raw = base64.urlsafe_b64decode(path.read_bytes().strip())
    assert first == [_hkdf(raw, b"x")]
    assert ConnectionStore(tmp_path / "store.json").derived_keys(b"x") == first
