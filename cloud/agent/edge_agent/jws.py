"""Key id, signature format and signed messages (compact JWS, ES256)."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import secrets
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from . import protocol

if TYPE_CHECKING:
    from .keystore import Signer

PEM_BEGIN, PEM_END = "-----BEGIN PUBLIC KEY-----", "-----END PUBLIC KEY-----"


def b64url(data: bytes) -> str:
    """base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def key_id(public_pem: str) -> str:
    """The `kid`: base64url(SHA-256(DER)), where DER is the decoded body of the public key PEM.

    This is the exact recipe confirmed by the Rails side.
    """
    text = public_pem.strip()
    if not (text.startswith(PEM_BEGIN) and text.endswith(PEM_END)):
        raise ValueError("not a public key in PEM (SubjectPublicKeyInfo) format")
    try:
        der = base64.b64decode("".join(text[len(PEM_BEGIN):-len(PEM_END)].split()), validate=True)
    except binascii.Error:
        raise ValueError("the PEM body is not valid base64") from None
    return b64url(hashlib.sha256(der).digest())


def der_to_raw(der: bytes) -> bytes:
    """An ECDSA P-256 signature as r || s, 32 bytes each, from the DER form that OpenSSL gives.

    DER drops leading zeros and adds one before a high bit, so r and s are 1 to 33 bytes long there.
    """
    r, s = decode_dss_signature(der)            # ValueError when it is not a DER signature
    if not (0 < r < 1 << 256 and 0 < s < 1 << 256):
        raise ValueError("not a P-256 signature: r or s is out of range")
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def compact_jws(signer: "Signer", payload: dict) -> str:
    header = {"alg": protocol.ALG, "typ": protocol.TYP, "kid": signer.kid}
    signing_input = ".".join(b64url(json.dumps(part, separators=(",", ":")).encode()) for part in (header, payload))
    return f"{signing_input}.{b64url(signer.sign(signing_input.encode('ascii')))}"


def _payload(gateway_id: str, purpose: str, now: float) -> dict:
    """Make a new one for every request: Rails refuses a nonce it has seen."""
    return {"iss": gateway_id, "aud": protocol.AUDIENCE, "purpose": purpose, "iat": int(now),
            "nonce": b64url(secrets.token_bytes(protocol.NONCE_BYTES))}


def ticket_payload(gateway_id: str, now: float) -> dict:
    return _payload(gateway_id, protocol.PURPOSE_TICKET, now)


def rotate_payload(gateway_id: str, new_public_pem: str, now: float) -> dict:
    return {**_payload(gateway_id, protocol.PURPOSE_ROTATE, now), protocol.ROTATE_NEW_KEY: new_public_pem}
