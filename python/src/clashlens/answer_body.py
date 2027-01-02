"""A game answer's bytes, whose JSON is decoded once for all of its readers.

The collector reads each answer for its change test and a player's details,
then, once it is saved, for the battle-log schedule. Each reader decoded the
same 23 KB again. What it decodes to takes several times that, so it is let
go before an answer waits for the database (``forget_json``): with dozens
waiting at once, keeping it cost the collector 10 MB.
"""

from __future__ import annotations

import json
from typing import Any


class AnswerBody(bytes):
    """The raw bytes, unchanged; ``read_json`` keeps what they decode to."""

    decoded: Any


def read_json(body: bytes) -> Any:
    """``json.loads(body)``. Readers share an ``AnswerBody``'s value, so none
    may change it."""
    if not isinstance(body, AnswerBody):
        return json.loads(body)
    try:
        return body.decoded
    except AttributeError:
        body.decoded = json.loads(body)
        return body.decoded


def forget_json(body: bytes) -> None:
    if isinstance(body, AnswerBody):
        vars(body).pop("decoded", None)
