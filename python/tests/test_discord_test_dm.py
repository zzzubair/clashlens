"""The owner's test DM command takes a picture to try only when it is a PNG
small enough to upload, refusing anything else before it connects to the
database or Discord: its review asked that a mistaken path never send a
private file or use up the bot's memory."""

from __future__ import annotations

import argparse
from importlib.resources import files

import pytest

from bot import test_dm

DAY_PICTURE = files("bot") / "fonts" / "mark.png"


def test_a_picture_to_try_must_be_a_png_no_bigger_than_the_limit(tmp_path) -> None:
    parser = argparse.ArgumentParser()
    test_dm.add_arguments(parser)
    named = ["alert", "#2PP", "--account", "1", "--discord", "100000000000000009", "--picture"]
    png = DAY_PICTURE.read_bytes()
    notes = tmp_path / "notes.txt"
    notes.write_text("a private note")
    too_big = tmp_path / "too-big.png"
    too_big.write_bytes(png + bytes(test_dm.PICTURE_BYTES))

    assert parser.parse_args([*named, str(DAY_PICTURE)]).picture == png
    for refused in (notes, too_big):
        with pytest.raises(SystemExit):
            parser.parse_args([*named, str(refused)])
