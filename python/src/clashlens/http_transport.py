"""HTTP transport policy shared by outside-service clients."""

import urllib.request
import zlib


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class UnpackedTooLarge(ValueError):
    pass


def gunzip_capped(body: bytes, limit: int) -> bytes:
    """Every gzip member in turn, unpacked to at most ``limit`` bytes in all.
    The cap holds on the unpacked size too: a few KB of gzip can unpack to
    gigabytes. A cut-off stream, trailing bytes or corrupt data raise ValueError."""
    unpacked = b""
    while True:
        unpacker = zlib.decompressobj(wbits=31)
        try:
            unpacked += unpacker.decompress(body, limit - len(unpacked) + 1)
        except zlib.error as error:
            raise ValueError("invalid gzip body") from error
        if len(unpacked) > limit:
            raise UnpackedTooLarge("unpacked body is over the size cap")
        if not unpacker.eof:
            raise ValueError("incomplete gzip body")
        body = unpacker.unused_data
        if not body:
            return unpacked
