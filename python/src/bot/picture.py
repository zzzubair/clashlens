"""The picture of a player's Legend day so far, at the bottom of an attack
alert and in /stats: its trophies, rank and net over a pixel-art lake, then
its attacks and defenses, newest first. The lake is in daylight above a sandy
shore unless the Clasher chose dark on the website's Discord alerts page,
which shows it at night above dark water.

Pillow draws with one font at a time, so text is split into the characters a
reader sees, each drawn with the first font that has it: Rubik (copied into
`fonts`), then Noto for other scripts and symbols, then Noto's colour emoji.
The container image carries Noto (see python/Containerfile); a Noto file that
is missing is skipped.
"""

from __future__ import annotations

import io
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import regex
from PIL import Image, ImageChops, ImageDraw, ImageFont, features

_FONTS = Path(__file__).parent / "fonts"
# The design's lake by theme and layout, 400 x 300 art pixels each 4 x 4 here.
_ART = Path(__file__).parent / "art"
_NOTO = Path("/usr/share/fonts/truetype/noto")
_CJK = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
_RUBIK = _FONTS / "rubik.woff2"
# Each font: its file, its place in a font collection, and the weight to use
# from a file that holds every weight.
_FACES: dict[str, tuple[Path, int, int | None]] = {
    "words": (_RUBIK, 0, 500),
    "strong": (_RUBIK, 0, 600),
    "bold": (_RUBIK, 0, 700),
    "noto": (_NOTO / "NotoSans-Bold.ttf", 0, None),
    "korean": (_CJK, 1, None),
    "chinese": (_CJK, 2, None),
    **{
        script: (_NOTO / f"NotoSans{script}-Bold.ttf", 0, None)
        for script in ("Khmer", "Arabic", "Thai", "Devanagari", "Hebrew", "Bengali",
                       "Tamil", "Myanmar", "Georgian", "Armenian", "Javanese", "Symbols")
    },
    "Tibetan": (_NOTO / "NotoSerifTibetan-Bold.ttf", 0, None),
    "Symbols2": (_NOTO / "NotoSansSymbols2-Regular.ttf", 0, None),
    "Math": (_NOTO / "NotoSansMath-Regular.ttf", 0, None),
}
_OWN = ("words", "strong", "bold")
_FALLBACK = tuple(name for name in _FACES if name not in _OWN)
_EMOJI = _NOTO / "NotoColorEmoji.ttf"
_EMOJI_SIZE = 109  # the only size the colour emoji font draws at
# A character no font has, so a font draws its box for a missing one.
_MISSING = "\U0010fffd"
_INVISIBLE = frozenset("\u200d\ufe0f\ufe0e\u200b\u200c\u2060")
# Figures of one width line up in columns; Pillow needs raqm to set them.
_FIGURES = ["tnum"] if features.check_feature("raqm") else None

# The design's star on a 24 x 24 grid: its outline, lit facets, shaded facets.
_STAR = ((12, 1.6), (15.18, 8.3), (22.62, 9.15), (17.1, 14.5), (18.55, 22), (12, 18.36),
         (5.45, 22), (6.9, 14.5), (1.38, 9.15), (8.82, 8.3))
_LIT = (((1.38, 9.15), (12, 12.46), (8.82, 8.3)), ((8.82, 8.3), (12, 1.6), (12, 12.46)),
        ((15.18, 8.3), (12, 12.46), (22.62, 9.15)), ((12, 12.46), (6.9, 14.5), (5.45, 22)))
_SHADED = (((5.45, 22), (12, 12.46), (12, 18.36)), ((18.55, 22), (12, 12.46), (17.1, 14.5)),
           ((17.1, 14.5), (22.62, 9.15), (12, 12.46)))
_GOLD = {"fill": "#ffdb78", "edge": "#ffe8a2", "lit": "#fff5c2", "shade": "#ef9e41"}

_DAY = {
    "art": "day", "title": "#0b2340", "sky": "#1d4467", "trophies": "#6b4300",
    "sky_gain": "#0b6631", "sky_loss": "#a8141f", "head": "#0f2a45", "muted": "#5b6d80",
    "name": "#0f2a45", "figure": "#43586d", "gain": "#13793d", "loss": "#c0262b",
    "new": "#9a5200", "band": "#ffc95c78", "stripe": "#ffffff38", "rule": "#b48a5444",
    "line": "#a87b4270", "unlit": ("#ecdab8", "#c8a777"), "rim": "#b8731f",
}
_NIGHT = {
    "art": "night", "title": "#f5f8ff", "sky": "#c9d7ef", "trophies": "#fff0c5",
    "sky_gain": "#7adeb7", "sky_loss": "#ff9ea7", "head": "#f8faff", "muted": "#aec5ee",
    "name": "#f0f6ff", "figure": "#c2d5f4", "gain": "#7adeb7", "loss": "#ff9ea7",
    "new": "#ffe7a3", "band": "#6489e35c", "stripe": "#90bdf80d", "rule": "#9fbeed35",
    "line": "#8fb3ec70", "unlit": ("#091633", "#4d6691"), "rim": None,
}
WIDTH, HEIGHT = 1600, 1200
# Drawn at twice the size, then shrunk, for smooth edges.
_SCALE = 2
_BATTLES_PER_SIDE = 8
_PAD = 40
_ROW = 73


@cache
def _face(name: str, size: int) -> ImageFont.FreeTypeFont | None:
    path, index, weight = _FACES[name]
    if not path.exists():
        return None
    font = ImageFont.truetype(path, size, index=index)
    if weight:
        font.set_variation_by_axes([weight])
    return font


@cache
def _emoji() -> ImageFont.FreeTypeFont | None:
    return ImageFont.truetype(_EMOJI, _EMOJI_SIZE) if _EMOJI.exists() else None


def _ink(font: ImageFont.FreeTypeFont, text: str) -> bytes:
    image = Image.new("RGBA", (160, 160))
    ImageDraw.Draw(image).text((4, 4), text, font=font, fill="white", embedded_color=True)
    return image.tobytes()


# Names bring any characters, so only the most recently checked are kept.
@lru_cache(maxsize=16384)
def _draws(name: str, text: str) -> bool:
    """Whether font `name` ("emoji" for colour emoji) draws `text` itself,
    not its box for a missing character."""
    if text.isspace():
        return True
    font = _emoji() if name == "emoji" else _face(name, 48)
    return font is not None and _ink(font, text) != _ink(font, _MISSING)


def _runs(text: str, style: str) -> list[tuple[str, str]]:
    """`text` as (font, text) runs: each character a reader sees in the first
    font that draws it, starting with `style`. Arabic words, and the spaces
    between them, go to the first font that draws them all, as one run:
    Pillow joins letters and sets them right to left only within a run."""
    runs: list[tuple[str, str]] = []
    for cluster in regex.findall(r"\p{scx=Arabic}+(?:\s+\p{scx=Arabic}+)*|\X", text):
        emoji = any(ord(char) >= 0x1F000 or char in "\u200d\ufe0f" for char in cluster)
        visible = "".join(char for char in cluster if char not in _INVISIBLE)
        if emoji and _draws("emoji", cluster):
            name = "emoji"
        else:
            found = next(
                (name for name in (style, *_FALLBACK)
                 if all(_draws(name, char) for char in visible)),
                None,
            )
            name = found or ("emoji" if _draws("emoji", cluster) else style)
            cluster = cluster if name == "emoji" else visible
        if runs and runs[-1][0] == name:
            runs[-1] = (name, runs[-1][1] + cluster)
        else:
            runs.append((name, cluster))
    return runs


def _features(name: str) -> list[str] | None:
    return _FIGURES if name in _OWN else None


def _run_width(name: str, text: str, size: int) -> float:
    if name == "emoji":
        return _emoji().getlength(text) * size * 1.05 / _EMOJI_SIZE  # type: ignore[union-attr]
    return _face(name, size).getlength(text, features=_features(name))  # type: ignore[union-attr]


def _measure(text: str, size: int, style: str) -> float:
    return sum(_run_width(name, part, size) for name, part in _runs(text, style))


def _fit(text: str, size: int, width: float, style: str) -> str:
    """`text`, cut short with an ellipsis to fit `width`."""
    if _measure(text, size, style) <= width:
        return text
    clusters = regex.findall(r"\X", text)
    while clusters and _measure("".join(clusters) + "…", size, style) > width:
        clusters.pop()
    return "".join(clusters).rstrip() + "…"


def _fade(colour: str, length: int, thickness: int, edge: float) -> Image.Image:
    """A strip of `colour` that fades in over its first `edge` of its length
    and out over its last."""
    ramp = max(1, round(length * edge))
    mask = Image.new("L", (length, 1))
    mask.putdata([min(255, round(255 * min(i, length - 1 - i) / ramp)) for i in range(length)])
    strip = Image.new("RGBA", (length, 1), colour)
    strip.putalpha(ImageChops.multiply(strip.getchannel("A"), mask))
    return strip.resize((length, thickness))


@cache
def _star(size: int, lit: bool, unlit: tuple[str, str], rim: str | None) -> Image.Image:
    """The design's gold star, set in a `rim` when given, or its empty
    outline in `unlit` (fill, edge), `size` pixels across: drawn 8 times
    larger, then shrunk."""
    scale = size * 8 / 24
    tile = Image.new("RGBA", (size * 8, size * 8))
    draw = ImageDraw.Draw(tile)

    def at(points: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        return [(x * scale, y * scale) for x, y in points]

    outline = at(_STAR)
    fill, edge, width = (_GOLD["fill"], _GOLD["edge"], 1.55) if lit else (*unlit, 1.2)
    if lit and rim:
        draw.line([*outline, outline[0], outline[1]], fill=rim, width=round(3.1 * scale),
                  joint="curve")
    draw.polygon(outline, fill=fill)
    draw.line([*outline, outline[0], outline[1]], fill=edge, width=round(width * scale),
              joint="curve")
    if lit:
        for colour, facets in ((_GOLD["lit"], _LIT), (_GOLD["shade"], _SHADED)):
            for facet in facets:
                draw.polygon(at(facet), fill=colour)
    return tile.resize((size, size), Image.Resampling.LANCZOS)


class _Canvas:
    """The picture at twice its size, drawn in picture coordinates."""

    def __init__(self, colours: Mapping[str, Any], early: bool) -> None:
        self.colours = colours
        with Image.open(_ART / f"{colours['art']}{'-early' if early else ''}.png") as art:
            self.image = art.convert("RGBA").resize(
                (WIDTH * _SCALE, HEIGHT * _SCALE), Image.Resampling.NEAREST)

    @staticmethod
    def s(value: float) -> int:
        return round(value * _SCALE)

    def text(
        self, x: float, y: float, text: str, size: float, colour: str, style: str = "words",
        anchor: str = "left", width: float | None = None,
    ) -> float:
        """Draw `text` with its baseline at `y`, starting, centred or ending
        at `x` by `anchor`, cut short to `width`; returns its width."""
        size = self.s(size)
        if width is not None:
            text = _fit(text, size, self.s(width), style)
        runs = _runs(text, style)
        total = sum(_run_width(name, part, size) for name, part in runs)
        left = self.s(x) - {"left": 0, "middle": total / 2, "right": total}[anchor]
        draw = ImageDraw.Draw(self.image)
        for name, part in runs:
            if name == "emoji":
                font = _emoji()
                tile = Image.new("RGBA", (int(font.getlength(part)) + 8, int(_EMOJI_SIZE * 1.3)))  # type: ignore[union-attr]
                ImageDraw.Draw(tile).text((0, 0), part, font=font, embedded_color=True)
                scale = size * 1.05 / _EMOJI_SIZE
                tile = tile.resize((max(1, int(tile.width * scale)), max(1, int(tile.height * scale))),
                                   Image.Resampling.LANCZOS)
                self.image.alpha_composite(tile, (int(left), int(self.s(y) - size * 0.98)))
            else:
                draw.text((left, self.s(y)), part, font=_face(name, size), fill=colour,
                          anchor="ls", features=_features(name))
            left += _run_width(name, part, size)
        return total / _SCALE

    def fitted(self, x: float, y: float, text: str, size: float, colour: str, width: float,
               style: str = "words", anchor: str = "left", least: float = 6 / 7) -> float:
        """`text` in `width`: smaller, down to `least` of `size`, then cut short."""
        least *= size
        while size > least and _measure(text, self.s(size), style) > self.s(width):
            size -= 0.5
        return self.text(x, y, text, size, colour, style, anchor, width)

    def strip(self, box: Sequence[float], colour: str, edge: float = 0.06) -> None:
        x0, y0, x1, y1 = (self.s(value) for value in box)
        self.image.alpha_composite(_fade(colour, x1 - x0, y1 - y0, edge), (x0, y0))

    def divider(self, x: float, y0: float, y1: float, colour: str) -> None:
        strip = _fade(colour, self.s(y1 - y0), self.s(2), 0.1).rotate(90, expand=True)
        self.image.alpha_composite(strip, (self.s(x - 1), self.s(y0)))

    def stars(self, x: float, middle: float, size: int, count: int) -> None:
        """Three stars from `x`, `count` of them gold, centred on `middle`."""
        for index in range(3):
            tile = _star(self.s(size - 2), index < count, self.colours["unlit"],
                         self.colours["rim"])
            self.image.alpha_composite(tile, (self.s(x + index * size + 1),
                                              self.s(middle) - tile.height // 2))

    def arrow(self, x: float, baseline: float, size: float, up: bool, colour: str) -> float:
        """A triangle pointing up or down, as tall as a figure of `size`;
        returns its width."""
        width, height = size * 0.5, size * 0.46
        top, bottom = baseline - size * 0.6, baseline - size * 0.6 + height
        tip, base = (top, bottom) if up else (bottom, top)
        ImageDraw.Draw(self.image).polygon(
            [(self.s(x), self.s(base)), (self.s(x + width), self.s(base)),
             (self.s(x + width / 2), self.s(tip))], fill=colour)
        return width

    def mark(self, x: float, y: float, size: float) -> None:
        with Image.open(_FONTS / "mark.png") as mark:
            self.image.alpha_composite(
                mark.convert("RGBA").resize((self.s(size), self.s(size)), Image.Resampling.LANCZOS),
                (self.s(x), self.s(y)))


def _number(value: int | None) -> str:
    return "–" if value is None else f"{value:,}"


def _signed(value: int) -> str:
    return f"+{value:,}" if value > 0 else f"−{-value:,}" if value < 0 else "0"


def _tone(colours: Mapping[str, Any], value: int | None, sky: bool = False) -> str:
    key = "gain" if value and value > 0 else "loss" if value and value < 0 else None
    if key is None:
        return colours["sky" if sky else "muted"]
    return colours[f"sky_{key}" if sky else key]


def _sky(canvas: _Canvas, day: Mapping[str, Any], early: bool) -> None:
    """The day, the player and the date, then trophies, rank and net now. In
    the large layout the sun sits level with the name, so a long name gets
    less room there, smaller sooner, to keep the date off the sun."""
    colours = canvas.colours
    big, small, title_line, label_line, value_line, centres, room, least = (
        (104, 52, 166, 292, 394, (396, 800, 1204), 600, 2 / 3) if early
        else (84, 46, 102, 176, 260, (428, 800, 1172), 880, 3 / 4)
    )
    title = canvas.fitted(WIDTH / 2, title_line, day["name"], big, colours["title"], room, "bold",
                          "middle", least=least)
    canvas.text(WIDTH / 2 - title / 2 - 64, title_line - 6, f"Day {_number(day['day_number'])}",
                small, colours["sky"], "words", "right")
    canvas.text(WIDTH / 2 + title / 2 + 64, title_line - 6, f"{day['date']:%-d %b}",
                small, colours["sky"])
    start, now = day["start_trophies"], day["trophies"]
    net = now - start if start is not None and now is not None else None
    for centre, label, value, colour in zip(centres, ("Trophies", "Rank", "Net"), (
        _number(now), f"#{_number(day['rank'])}", "–" if net is None else _signed(net),
    ), (colours["trophies"], colours["title"], _tone(colours, net, sky=True)), strict=True):
        canvas.text(centre, label_line, label, small, colours["sky"], "words", "middle")
        canvas.text(centre, value_line, value, big, colour, "bold", "middle")


def _side(canvas: _Canvas, x0: float, battles: Sequence[Mapping[str, Any]], attack: bool,
          early: bool) -> None:
    """A column of attacks or defenses: its count and total, then each
    battle, newest first."""
    colours = canvas.colours
    x1, top = x0 + WIDTH / 2, 728 if early else 408
    title = "Attacks" if attack else "Defenses"
    head = top + 76
    width = canvas.text(x0 + _PAD, head, title, 52, colours["head"], "bold")
    canvas.text(x0 + _PAD + width + 16, head, f"{len(battles)}/{_BATTLES_PER_SIDE}", 44,
                colours["muted"], "strong")
    if len(battles) > 1:
        total = sum(battle["trophies"] for battle in battles)
        canvas.text(x1 - _PAD, head + 2, _signed(total), 64, _tone(colours, total), "bold", "right")
    canvas.strip((x0 + 24, top + 103, x1 - 24, top + 105), colours["line"])
    shown = list(reversed(battles[-_BATTLES_PER_SIDE:]))
    if early:
        if shown:
            _solo(canvas, x0, top + 104, shown[0], attack)
        return
    for index, battle in enumerate(shown):
        _row(canvas, x0, top + 104 + index * _ROW, battle, attack, last=index == len(shown) - 1)


def _figures(canvas: _Canvas, right: float, baseline: float, battle: Mapping[str, Any],
             attack: bool, size: float, gap: float, widest: str = "100") -> float:
    """The trophies a battle moved, then its destruction as wide as
    `widest`, ending at `right`; returns where the destruction starts."""
    colours = canvas.colours
    swing = size * 1.2
    canvas.text(right, baseline, _signed(battle["trophies"]), swing,
                colours["gain" if attack else "loss"], "bold", "right")
    right -= _measure("−40", canvas.s(swing), "bold") / _SCALE + gap
    per = canvas.text(right, baseline, "%", size * 0.8, colours["figure"], "words", "right")
    canvas.text(right - per - 1, baseline, str(battle["destruction"]), size, colours["figure"],
                "words", "right")
    return right - _measure(widest, canvas.s(size), "words") / _SCALE - per - 1


def _row(canvas: _Canvas, x0: float, y0: float, battle: Mapping[str, Any], attack: bool,
         last: bool) -> None:
    colours = canvas.colours
    x1, middle = x0 + WIDTH / 2, y0 + _ROW / 2
    new = battle["new"]
    if new:
        canvas.strip((x0 + 16, y0, x1 - 16, y0 + _ROW), colours["band"], 0.07)
    if not last:
        canvas.strip((x0 + 24, y0 + _ROW - 1, x1 - 24, y0 + _ROW + 1), colours["rule"])
    baseline, star, gap = middle + 16, 50, 16
    stars = _figures(canvas, x1 - _PAD, baseline, battle, attack, 42, gap) - gap - 3 * star
    canvas.stars(stars, middle, star, battle["stars"])
    room = stars - gap - (x0 + _PAD)
    if new:
        room -= _measure("New", canvas.s(36), "strong") / _SCALE + 16
    named = canvas.fitted(x0 + _PAD, baseline, battle["name"], 46, colours["name"], room)
    if new:
        canvas.text(x0 + _PAD + named + 16, baseline - 1, "New", 36, colours["new"], "strong")


def _solo(canvas: _Canvas, x0: float, y0: float, battle: Mapping[str, Any], attack: bool) -> None:
    """The day's only battle on a side, large: its opponent over its result."""
    colours = canvas.colours
    centre = x0 + WIDTH / 4
    tag = _measure("New", canvas.s(44), "strong") / _SCALE + 24 if battle["new"] else 0
    room = WIDTH / 2 - 2 * _PAD - tag
    size = 64.0
    while size > 55 and _measure(battle["name"], canvas.s(size), "words") > canvas.s(room):
        size -= 0.5
    name = min(_measure(battle["name"], canvas.s(size), "words") / _SCALE, room)
    left = centre - (name + tag) / 2
    canvas.text(left, y0 + 104, battle["name"], size, colours["name"], "words", width=room)
    if battle["new"]:
        canvas.text(left + name + 24, y0 + 102, "New", 44, colours["new"], "strong")
    star, gap, destruction = 64, 32, str(battle["destruction"])
    widths = (3 * star, _measure(destruction, canvas.s(64), "words") / _SCALE + _measure(
        "%", canvas.s(64 * 0.8), "words") / _SCALE + 1,
        _measure("−40", canvas.s(64 * 1.2), "bold") / _SCALE)
    right = centre + (sum(widths) + 2 * gap) / 2
    stars = _figures(canvas, right, y0 + 206, battle, attack, 64, gap, destruction) - gap
    canvas.stars(stars - 3 * star, y0 + 184, star, battle["stars"])


def _foot(canvas: _Canvas, day: Mapping[str, Any]) -> None:
    """Where the day started, how far the rank has moved since, and the
    Clash Lens logo with its address."""
    colours = canvas.colours
    canvas.strip((0, 1100, WIDTH, 1102), colours["line"], 0.08)
    baseline, size = 1168, 52
    x = _PAD
    x += canvas.text(x, baseline, "Start", size, colours["muted"]) + 16
    x += canvas.text(x, baseline, _number(day["start_trophies"]), size, colours["head"], "strong")
    start, now = day["start_rank"], day["rank"]
    if start is not None:
        x += 48
        x += canvas.text(x, baseline, f"#{_number(start)}", size, colours["head"], "strong") + 16
        if now is not None and now != start:
            colour = colours["gain" if now < start else "loss"]
            x += canvas.arrow(x, baseline, size, now < start, colour) + 8
            canvas.text(x, baseline, f"{abs(now - start):,}", size, colour, "strong")
    site = canvas.text(WIDTH - _PAD, baseline, "clashlens.net", size, colours["head"], "strong",
                       "right")
    canvas.mark(WIDTH - _PAD - site - 16 - 76, 1112, 76)


def legend_day(
    page: Mapping[str, Any], start: datetime, battle: str | None = None
) -> dict[str, Any] | None:
    """The player's Legend day from the Reset `start`, from the player page
    read, as `draw` takes it, with `battle` marked new; None when the page
    does not have that day. Its trophies go from the start to the start plus
    every battle listed, as the picture totals them, or are not known when
    the day may be missing battles, and its rank from the
    place on the board frozen at its Reset, the day before's closing place,
    to the live place now."""
    days = {
        datetime.fromisoformat(day["ranked_day_start"]): day
        for day in (page.get("screen_ready") or {}).get("days", ())
    }
    day = days.get(start)
    if day is None:
        return None
    before = days.get(start - timedelta(days=1)) or {}
    trophies = day["start_trophies"]

    def battles(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "name": event["opponent"]["name"] or event["opponent"]["tag"],
                "stars": event["stars"],
                "destruction": event["destruction_percentage"],
                "trophies": event["trophy_change"],
                "new": event["battle_id"] == battle,
            }
            for event in events
        ]

    attacks, defenses = battles(day["offense_events"]), battles(day["defense_events"])
    complete = day["battles_complete"]
    return {
        "name": page["name"] or page["tag"],
        "day_number": day["season_day_number"],
        "date": start,
        "complete": complete,
        "start_trophies": trophies,
        "trophies": None if trophies is None or not complete else trophies + sum(
            battle["trophies"] for battle in (*attacks, *defenses)
        ),
        "start_rank": before.get("reset_rank"),
        "rank": page["rank"],
        "attacks": attacks,
        "defenses": defenses,
    }


# Every picture is drawn on one thread kept for drawing, one at a time: each
# takes about 60 MB while it is drawn, and memory freed on a thread stays
# kept for that thread, so drawing on the bot's other threads in turn took
# the bot past the 384 MiB it may use. At most `_MOST_DRAWING` pictures are
# being drawn or waiting at once, and /stats takes at most `_MOST_FOR_STATS`
# of them, so attack alerts always have the rest; another is not drawn.
_DRAWER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="picture")
_MOST_DRAWING = 6
_MOST_FOR_STATS = 4
_DRAWING = threading.BoundedSemaphore(_MOST_DRAWING)
_FOR_STATS = threading.BoundedSemaphore(_MOST_FOR_STATS)


class Busy(Exception):
    """Too many pictures are being drawn or waiting already."""


def drawing(day: Mapping[str, Any], dark: bool, *, alert: bool = False) -> Future[bytes]:
    """`draw(day, dark)` on the drawing thread, for an attack alert or else
    for /stats, raising Busy when too many pictures wait for it. A picture
    cancelled before it starts is not drawn."""
    held = [_DRAWING] if alert else [_FOR_STATS, _DRAWING]
    taken: list[threading.BoundedSemaphore] = []
    try:
        for semaphore in held:
            if not semaphore.acquire(blocking=False):
                raise Busy
            taken.append(semaphore)
        future = _DRAWER.submit(lambda: draw(day, dark))
    except BaseException:
        for semaphore in taken:
            semaphore.release()
        raise

    def release(_done: Future[bytes]) -> None:
        for semaphore in taken:
            semaphore.release()

    future.add_done_callback(release)
    return future


def draw(day: Mapping[str, Any], dark: bool) -> bytes:
    """The PNG picture of `day` (`legend_day`): its Season day, the player,
    trophies, rank and net now over the lake, then each attack and defense,
    newest first with the new defense marked, and where the day started. A
    day with at most one battle on each side shows them large. The bot draws
    only through `drawing`."""
    out = io.BytesIO()
    _drawn(day, dark).convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def _drawn(day: Mapping[str, Any], dark: bool) -> Image.Image:
    early = len(day["attacks"]) <= 1 and len(day["defenses"]) <= 1
    canvas = _Canvas(_NIGHT if dark else _DAY, early)
    _sky(canvas, day, early)
    _side(canvas, 0, day["attacks"], True, early)
    _side(canvas, WIDTH / 2, day["defenses"], False, early)
    canvas.divider(WIDTH / 2, (728 if early else 408) + 20, 1096, canvas.colours["line"])
    _foot(canvas, day)
    # Halving by averaging each 2 x 2 keeps every art pixel exactly its colour.
    return canvas.image.reduce(_SCALE)
