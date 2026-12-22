"""HTTP transport policy shared by outside-service clients."""

import urllib.request
import zlib


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class UnpackedTooLarge(ValueError):
    pass


def gunzip_capped(body: bytes, limit: int) -> bytes:
    """One gzip member unpacked to at most ``limit`` bytes. The cap holds on
    the unpacked size too: a few KB of gzip can unpack to gigabytes. A cut-off
    stream, trailing bytes or corrupt data raise ValueError."""
    unpacker = zlib.decompressobj(wbits=31)
    try:
        unpacked = unpacker.decompress(body, limit + 1)
    except zlib.error as error:
        raise ValueError("invalid gzip body") from error
    if len(unpacked) > limit:
        raise UnpackedTooLarge("unpacked body is over the size cap")
    if not unpacker.eof or unpacker.unused_data:
        raise ValueError("incomplete gzip body")
    return unpacked
