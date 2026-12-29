"""Signature format, key id and signed messages, checked against published values and foreign code."""
import base64
import json

import jwt
import pytest

from edge_agent.jws import b64url, compact_jws, der_to_raw, key_id, ticket_payload
from edge_agent.keystore import SoftwareSigner

# RFC 6979, appendix A.2.5: the P-256 example key (public half only) and its published SHA-256 signatures.
RFC_PUBLIC = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEYP7UuiVanTHJYet0xjVtaMBJuJI7
Yfps5mliLmDyn7Z5A/4QCLi8maQa6elWKLxk8vGyDC1+n1F3o8KU1EYimQ==
-----END PUBLIC KEY-----
"""
# openssl pkey -pubin -outform DER | openssl dgst -sha256 -binary | openssl base64 -A | tr '+/' '-_' | tr -d '='
RFC_KID = "Wnp4zKSg9CDZvGK7Zpw8J1njn3I9OuENy-DwgVoH7NQ"
RFC_SIGNATURES = {
    b"sample": ("EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716",
                "F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8",
                # both numbers start with a high bit, so DER puts a zero byte in front of each
                "3046022100EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716"
                "022100F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8"),
    b"test": ("F1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367",
              "019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083",
              "3045022100F1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367"
              "0220019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083"),
}


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@pytest.mark.parametrize("message", RFC_SIGNATURES)
def test_known_der_and_raw_pair(message):
    r, s, der = RFC_SIGNATURES[message]
    raw = der_to_raw(bytes.fromhex(der))
    assert raw == bytes.fromhex(r + s)
    # PyJWT reads raw r || s: the published values are a valid signature for the published key
    es256 = jwt.get_algorithm_by_name("ES256")
    assert es256.verify(message, es256.prepare_key(RFC_PUBLIC), raw)


def test_short_numbers_are_padded_to_32_bytes():
    # DER drops leading zeros: r = 1 (one byte), s = 0x80 (two bytes, 00 80)
    assert der_to_raw(bytes.fromhex("30070201010202" "0080")) == bytes(31) + b"\x01" + bytes(31) + b"\x80"


@pytest.mark.parametrize("bad", [
    "", "00" * 64,                                              # nothing; already raw, not DER
    RFC_SIGNATURES[b"sample"][2][:-2],                          # cut off
    RFC_SIGNATURES[b"sample"][2] + "00",                        # something after the end
    "3006020100020101",                                         # r = 0
    "30060201FF020101",                                         # r negative
    "3026022101" + "00" * 32 + "020101",                        # r does not fit in 32 bytes
])
def test_what_is_not_a_p256_signature_is_refused(bad):
    with pytest.raises(ValueError):
        der_to_raw(bytes.fromhex(bad))


def test_key_id_matches_openssl():
    assert key_id(RFC_PUBLIC) == RFC_KID
    assert key_id(RFC_PUBLIC.replace("\n", "\r\n")) == RFC_KID      # only the bytes inside count


@pytest.mark.parametrize("bad", ["", "abc", RFC_PUBLIC.replace("PUBLIC", "PRIVATE"), RFC_PUBLIC.replace("MFkw", "MF!w")])
def test_key_id_refuses_anything_but_a_public_key(bad):
    with pytest.raises(ValueError):
        key_id(bad)


def test_signed_ticket_request():
    signer = SoftwareSigner.generate()
    token = compact_jws(signer, ticket_payload("test-gateway", 1_800_000_000.9))
    head, body, signature = token.split(".")
    assert "=" not in token
    assert json.loads(unb64(head)) == {"alg": "ES256", "typ": "JWT", "kid": signer.kid}
    payload = json.loads(unb64(body))
    assert len(unb64(payload.pop("nonce"))) == 16
    assert payload == {"iss": "test-gateway", "aud": "vivo-rails", "purpose": "ticket", "iat": 1_800_000_000}
    assert len(unb64(signature)) == 64
    options = {"verify_iat": False}
    jwt.decode(token, signer.public_pem, algorithms=["ES256"], audience="vivo-rails", options=options)
    with pytest.raises(jwt.InvalidSignatureError):              # the check really checks
        jwt.decode(token, SoftwareSigner.generate().public_pem, algorithms=["ES256"], audience="vivo-rails",
                   options=options)


def test_many_signatures_are_all_valid():
    """About 1 signature in 128 has a short r or s. 2000 of them would show a padding mistake."""
    signer = SoftwareSigner.generate()
    es256 = jwt.get_algorithm_by_name("ES256")
    public = es256.prepare_key(signer.public_pem)
    short = 0
    for i in range(2000):
        message = str(i).encode()
        raw = signer.sign(message)
        short += raw[0] == 0 or raw[32] == 0
        assert len(raw) == 64 and es256.verify(message, public, raw)
    assert short, "no short number seen: the test did not test the padding"


def test_every_request_has_its_own_nonce():
    assert len({ticket_payload("g", 0)["nonce"] for _ in range(1000)}) == 1000


def test_b64url_has_no_padding_and_is_url_safe():
    assert b64url(b"\xfb\xff\xfe\xff") == "-__-_w"
