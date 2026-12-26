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
    gigabytes. A cut-off stream, trailing bytes or corrupt data raise ValueError.
    Each member is fed in pieces that start at 256 bytes and double, so the
    input left over when a member ends, which zlib copies, stays in line with
    that member's size, and many tiny members cost time in line with the body."""
    view = memoryview(body)
    parts: list[bytes] = []
    size = position = 0
    while True:
        unpacker = zlib.decompressobj(wbits=31)
        piece_size = 256
        while not unpacker.eof:
            if position >= len(view):
                raise ValueError("incomplete gzip body")
            piece = view[position:position + piece_size]
            position += len(piece)
            piece_size = min(piece_size * 2, 1 << 16)
            try:
                part = unpacker.decompress(piece, limit - size + 1)
            except zlib.error as error:
                raise ValueError("invalid gzip body") from error
            size += len(part)
            if size > limit:
                raise UnpackedTooLarge("unpacked body is over the size cap")
            parts.append(part)
        position -= len(unpacker.unused_data)
        if position == len(view):
            return b"".join(parts)
