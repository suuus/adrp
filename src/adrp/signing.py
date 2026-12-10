"""Detached JWS signatures for ratified ADRP records.

Signing happens in Azure Key Vault so the private key never leaves the vault.
Verification is offline and deterministic: RS256 over a canonical signing input,
checked against public JWKs pinned in the active meta-spine registry.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any, Callable

ALGORITHM = "RS256"
PREFIX = "jws:"
# DER prefix of the PKCS#1 v1.5 DigestInfo for SHA-256.
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


class SignatureError(RuntimeError):
    """Raised when a signature cannot be created or does not verify."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + padding)
    except (ValueError, TypeError) as exc:
        raise SignatureError("invalid base64url value") from exc


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def signing_input(record_fingerprint: str, ratification: dict[str, Any]) -> bytes:
    """Bind the decision payload and the full ratification envelope, except the signature itself."""
    envelope = {key: value for key, value in ratification.items() if key != "signature_ref"}
    return canonical({"record_fingerprint": record_fingerprint, "ratification": envelope})


def protected_header(kid: str) -> str:
    return b64url(canonical({"alg": ALGORITHM, "kid": kid}))


def jws_input(header: str, payload: bytes) -> bytes:
    return f"{header}.{b64url(payload)}".encode("ascii")


def sign(payload: bytes, kid: str, signer: Callable[[str, bytes], bytes]) -> str:
    """Return `jws:<header>..<signature>`; `signer(kid, sha256_digest)` returns raw RSA signature bytes."""
    header = protected_header(kid)
    digest = hashlib.sha256(jws_input(header, payload)).digest()
    signature = signer(kid, digest)
    return f"{PREFIX}{header}..{b64url(signature)}"


def parse(signature_ref: str) -> tuple[dict[str, Any], str, bytes]:
    if not isinstance(signature_ref, str) or not signature_ref.startswith(PREFIX):
        raise SignatureError("signature_ref is not a detached JWS")
    parts = signature_ref[len(PREFIX):].split(".")
    if len(parts) != 3 or parts[1] != "":
        raise SignatureError("signature_ref must be a detached compact JWS")
    try:
        header = json.loads(b64url_decode(parts[0]))
    except (ValueError, UnicodeDecodeError) as exc:
        raise SignatureError("invalid JWS header") from exc
    if not isinstance(header, dict) or header.get("alg") != ALGORITHM or not isinstance(header.get("kid"), str):
        raise SignatureError("JWS header must declare alg RS256 and a kid")
    return header, parts[0], b64url_decode(parts[2])


def rsa_verify(jwk: dict[str, Any], message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256, implemented with integer arithmetic only."""
    if jwk.get("kty") not in {"RSA", "RSA-HSM"}:
        raise SignatureError("only RSA keys are supported")
    n = int.from_bytes(b64url_decode(jwk["n"]), "big")
    e = int.from_bytes(b64url_decode(jwk["e"]), "big")
    size = (n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    encoded = pow(int.from_bytes(signature, "big"), e, n).to_bytes(size, "big")
    suffix = SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    padding = size - len(suffix) - 3
    if padding < 8:
        return False
    expected = b"\x00\x01" + b"\xff" * padding + b"\x00" + suffix
    return encoded == expected


def verify(signature_ref: str, payload: bytes, keys: list[dict[str, Any]]) -> str:
    """Verify a detached JWS against pinned keys; returns the kid that verified."""
    header, encoded_header, signature = parse(signature_ref)
    candidates = [key for key in keys if key.get("kid") == header["kid"]]
    if not candidates:
        raise SignatureError(f"signing key {header['kid']} is not pinned in the registry")
    if not rsa_verify(candidates[0], jws_input(encoded_header, payload), signature):
        raise SignatureError("signature does not verify")
    return header["kid"]


def public_jwk(key: dict[str, Any]) -> dict[str, Any]:
    """Reduce a Key Vault key bundle's JWK to the public members ADRP pins."""
    material = key.get("key", key)
    for member in ("kid", "n", "e"):
        if not isinstance(material.get(member), str):
            raise SignatureError(f"key is missing {member}")
    return {"kid": material["kid"], "kty": "RSA", "n": material["n"], "e": material["e"]}
