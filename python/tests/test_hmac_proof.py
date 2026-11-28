from __future__ import annotations

import base64
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from bot.__main__ import ConfigError, read_token
from clashlens.hmac_proof import (
    InvalidProof,
    SigningInput,
    build_signing_bytes,
    load_secret_file,
    request_headers,
    sign,
    verify_proof,
)
from clashlens.runtime import file_value
from clashlens.verification import load_official_api_key_file

VECTORS_PATH = (
    Path(__file__).resolve().parents[2] / "testdata" / "private-api-hmac-v1.json"
)


def signing_input(vector: dict[str, object]) -> SigningInput:
    return SigningInput(
        proof_version=str(vector["proof_version"]),
        caller_b64url=str(vector["caller_b64url"]),
        key_id_b64url=str(vector["key_id_b64url"]),
        audience=str(vector["audience"]),
        method=str(vector["method"]),
        target_b64url=str(vector["target_b64url"]),
        body_sha256=str(vector["body_sha256"]),
        issued_at=str(vector["issued_at"]),
        expires_at=str(vector["expires_at"]),
        request_id=str(vector["request_id"]),
        provider_b64url=str(vector["provider_b64url"]),
        provider_subject_b64url=str(vector["provider_subject_b64url"]),
    )


def raw_headers(value: SigningInput, signature: str) -> list[tuple[bytes, bytes]]:
    return [
        (b"x-clashlens-proof-version", value.proof_version.encode("ascii")),
        (b"x-clashlens-caller", value.caller_b64url.encode("ascii")),
        (b"x-clashlens-key-id", value.key_id_b64url.encode("ascii")),
        (b"x-clashlens-issued-at", value.issued_at.encode("ascii")),
        (b"x-clashlens-expires-at", value.expires_at.encode("ascii")),
        (b"x-clashlens-request-id", value.request_id.encode("ascii")),
        (b"x-clashlens-provider", value.provider_b64url.encode("ascii")),
        (
            b"x-clashlens-provider-subject",
            value.provider_subject_b64url.encode("ascii"),
        ),
        (b"x-clashlens-signature", signature.encode("ascii")),
    ]


def _verify_headers(vector, headers):
    return verify_proof(
        headers=headers, method=vector["method"], raw_target=vector["target"].encode("ascii"),
        body=bytes.fromhex(vector["body_hex"]),
        keys={(vector["caller"], vector["key_id"]): bytes.fromhex(vector["key_hex"])},
        now=vector["verification_time"],
    )


@pytest.mark.parametrize("vector", json.loads(VECTORS_PATH.read_text())["vectors"])
def test_golden_vectors_match_signing_and_verification_contract(vector):
    value = signing_input(vector)
    assert build_signing_bytes(value).hex() == vector["signing_bytes_hex"]
    assert sign(bytes.fromhex(vector["key_hex"]), value) == vector["signature_b64url"]
    verified = _verify_headers(vector, raw_headers(value, vector["signature_b64url"]))
    assert verified.caller == vector["caller"]
    assert verified.key_id == vector["key_id"]
    assert verified.provider == vector["provider"]
    assert verified.provider_subject == vector["provider_subject"]
    assert verified.request_id == vector["request_id"]


@pytest.mark.parametrize("changes", [
    pytest.param({"proof_version": "clashlens-hmac-v2"}, id="unknown-version"),
    pytest.param({"expires_at": "1800000031"}, id="lifetime-over-30-seconds"),
    pytest.param({"provider_b64url": "ZGlzY29yZA"}, id="provider-without-subject"),
])
def test_verifier_rejects_invalid_fields_even_with_a_valid_signature(changes):
    vector = json.loads(VECTORS_PATH.read_text())["vectors"][0]
    value = replace(signing_input(vector), **changes)
    headers = raw_headers(value, sign(bytes.fromhex(vector["key_hex"]), value))
    with pytest.raises(InvalidProof):
        _verify_headers(vector, headers)


def test_an_unbounded_issued_at_header_is_an_invalid_proof():
    vector = json.loads(VECTORS_PATH.read_text())["vectors"][0]
    value = replace(signing_input(vector), issued_at="1" * 5000)
    with pytest.raises(InvalidProof):
        _verify_headers(vector, raw_headers(value, vector["signature_b64url"]))


def test_request_headers_verify_against_shared_vectors() -> None:
    def decode(value):
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    for vector in json.loads(VECTORS_PATH.read_text())["vectors"]:
        caller = decode(vector["caller_b64url"]).decode()
        key_id = decode(vector["key_id_b64url"]).decode()
        key = bytes.fromhex(vector["key_hex"])
        headers = request_headers(
            key, caller=caller, key_id=key_id, method=vector["method"],
            raw_target=decode(vector["target_b64url"]), body=bytes.fromhex(vector["body_hex"]),
            issued_at=int(vector["issued_at"]), request_id=vector["request_id"],
            lifetime_seconds=int(vector["expires_at"]) - int(vector["issued_at"]),
            provider=decode(vector["provider_b64url"]).decode(),
            provider_subject=decode(vector["provider_subject_b64url"]).decode(),
        )
        assert headers["x-clashlens-signature"] == vector["signature_b64url"]
        proof = verify_proof(
            headers=[(name.encode(), value.encode()) for name, value in headers.items()],
            method=vector["method"], raw_target=decode(vector["target_b64url"]),
            body=bytes.fromhex(vector["body_hex"]), keys={(caller, key_id): key},
            now=int(vector["issued_at"]),
        )
        assert proof.caller == caller


def test_secret_files_are_read_only_as_short_regular_files(tmp_path: Path) -> None:
    secret = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=") + b"\n"
    readers = {
        "hmac": (load_secret_file, secret, ValueError),
        "official": (load_official_api_key_file, b"official-key\n", ValueError),
        "url": (lambda path: file_value(str(path), "", "database URL"),
                b"postgresql://db/clashlens\n", ValueError),
        "token": (read_token, b"bot-token\n", ConfigError),
    }
    for name, (read, value, refused) in readers.items():
        real = tmp_path / f"{name}.real"
        real.write_bytes(value)
        assert read(str(real))
        link = tmp_path / f"{name}.link"
        link.symlink_to(real)
        with pytest.raises(refused):
            read(str(link))
        long = tmp_path / f"{name}.long"
        long.write_bytes(value + b"#" * 8192)
        with pytest.raises(refused):
            read(str(long))
        with pytest.raises(refused):
            read(str(tmp_path))
        # A pipe nothing writes to is refused at once, not waited on.
        pipe = tmp_path / f"{name}.pipe"
        os.mkfifo(pipe)
        with pytest.raises(refused):
            read(str(pipe))


@pytest.mark.parametrize("suffix", [b"", b"\n"])
def test_secret_file_accepts_one_unpadded_base64url_key(
    tmp_path: Path,
    suffix: bytes,
) -> None:
    key = bytes(range(32))
    encoded = base64.urlsafe_b64encode(key).rstrip(b"=")
    secret_file = tmp_path / "caller.key"
    secret_file.write_bytes(encoded + suffix)

    assert load_secret_file(secret_file) == key


@pytest.mark.parametrize(
    "content",
    [
        base64.urlsafe_b64encode(bytes(range(32))),
        base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=") + b"\r\n",
        b" " + base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"="),
        base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=") + b" ",
        base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=") + b"\n\n",
        base64.urlsafe_b64encode(bytes(range(31))).rstrip(b"="),
        b"\xff",
    ],
)
def test_secret_file_rejects_noncanonical_or_wrong_length_key(
    tmp_path: Path,
    content: bytes,
) -> None:
    secret_file = tmp_path / "caller.key"
    secret_file.write_bytes(content)

    with pytest.raises(ValueError, match="secret file"):
        load_secret_file(secret_file)
