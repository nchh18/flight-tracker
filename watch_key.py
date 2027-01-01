"""Provision a public encryption key for private watch settings on trusted main.

The runner uses a purpose-specific derivation of an existing high-entropy
secret. Only the public key and a libsodium sealed box belong in Git.
"""
import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from nacl.public import PrivateKey, PublicKey, SealedBox


def _key():
    source = os.getenv("TRACKER_WATCH_SECRET") or os.getenv("TELEGRAM_BOT_TOKEN")
    if not source or len(source) < 32:
        raise ValueError("A high-entropy watch secret or configured bot is required.")
    return PrivateKey(HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                           info=b"sin-tracker/watch-config/sealed-box/v1").derive(source.encode()))


def provision(root):
    public = bytes(_key().public_key)
    path = Path(root) / "data" / "watch.pub"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(base64.b64encode(public) + b"\n")


def seal(root, config):
    data = Path(root) / "data"
    recipient = PublicKey(base64.b64decode((data / "watch.pub").read_bytes().strip(), validate=True))
    box = SealedBox(recipient).encrypt(json.dumps(config, separators=(",", ":")).encode())
    (data / "watches.sealed").write_bytes(base64.b64encode(box) + b"\n")


def configure(root):
    path = Path(root) / "data" / "watches.sealed"
    if os.getenv("TRACKER_TRIPS") or not path.exists():
        return
    # Local dashboards, offline tests and pull requests never require credentials.
    if not (os.getenv("TRACKER_WATCH_SECRET") or os.getenv("TELEGRAM_BOT_TOKEN")):
        if os.getenv("GITHUB_ACTIONS") == "true":
            raise ValueError("The watch secret is unavailable.")
        return
    try:
        sealed = base64.b64decode(path.read_bytes().strip(), validate=True)
        os.environ["TRACKER_TRIPS"] = SealedBox(_key()).decrypt(sealed).decode()
    except Exception:
        raise ValueError("Watch could not be opened. Check secret rotation.") from None


if __name__ == "__main__":
    provision(Path(__file__).resolve().parent)
