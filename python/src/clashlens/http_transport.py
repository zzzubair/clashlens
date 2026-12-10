"""HTTP transport policy shared by outside-service clients."""

from __future__ import annotations

import urllib.request
import zlib


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class GzipDecodeError(Exception):
    """Base error raised when a gzip HTTP response body cannot be decoded."""


class ResponseTooLargeError(GzipDecodeError):
    """Decompressed HTTP response body exceeded the configured size limit."""


class InvalidCompressedBodyError(GzipDecodeError):
    """HTTP response body was not a valid, complete gzip stream."""


def is_gzip_encoding(header_value: str | None) -> bool:
    if not header_value:
        return False
    return header_value.strip().lower() in {"gzip", "x-gzip"}


def decode_gzip_body(raw: bytes, max_body_bytes: int) -> bytes:
    """Decompress a gzip HTTP body with a strict upper bound on output bytes."""
    if max_body_bytes < 0:
        raise ValueError("max_body_bytes must be non-negative")
    if not raw:
        raise InvalidCompressedBodyError("empty gzip response body")
    chunks: list[bytes] = []
    total = 0
    remaining = raw
    while remaining:
        decompressor = zlib.decompressobj(wbits=31)
        data = remaining
        try:
            while True:
                budget = max_body_bytes - total + 1
                chunk = decompressor.decompress(data, budget)
                if chunk:
                    total += len(chunk)
                    if total > max_body_bytes:
                        raise ResponseTooLargeError("decompressed response is too large")
                    chunks.append(chunk)
                tail_data = decompressor.unconsumed_tail
                if tail_data:
                    if not chunk and len(tail_data) == len(data):
                        raise InvalidCompressedBodyError("stalled gzip response body")
                    data = tail_data
                    continue
                break
            if not decompressor.eof:
                raise InvalidCompressedBodyError("truncated gzip response body")
            flushed = decompressor.flush()
            if flushed:
                total += len(flushed)
                if total > max_body_bytes:
                    raise ResponseTooLargeError("decompressed response is too large")
                chunks.append(flushed)
        except zlib.error as error:
            raise InvalidCompressedBodyError("invalid gzip response body") from error
        remaining = decompressor.unused_data
    return b"".join(chunks)
