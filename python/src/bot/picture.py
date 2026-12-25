"""The picture of a player's Legend day so far, at the bottom of an attack
alert, in /stats and for the website's copy of the Legend day card
(`clashlens.api_day_image`): its trophies, rank and net in raised figures over
a pixel-art lake with a castle, then its attacks and defences, newest first,
on two metal trays. The lake is in daylight unless the Clasher chose dark, for
Discord on the website's Discord alerts page, which shows it at night.

The Sundown look, drawn only when `draw` is asked for it, keeps that layout
and takes everything else from the website's Sundown look: its land, painted
with the website's land painter into the `sundown-` scenes, its signs, roofs,
posts, colours and flat stars, and its fonts, Tomorrow for titles, Saira for
figures and Reddit Sans for words, copied from the website into `fonts`.

Pillow draws with one font at a time, so text is split into the characters a
reader sees, each drawn with the first font that has it: the style's own font
(Rubik for names, Lilita One for everything else, both copied into `fonts`,
or Sundown's), then Noto for other scripts and symbols, then Noto's colour
emoji. The
container image carries Noto (see python/Containerfile); a Noto file that is
missing is skipped.
"""

from __future__ import annotations

import io
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import cache, lru_cache
from itertools import pairwise
from pathlib import Path
from typing import Any

import regex
from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont, features

_FONTS = Path(__file__).parent / "fonts"
# The design's scenes by theme and layout, 400 x 300 art pixels each 4 x 4 here.
_ART = Path(__file__).parent / "art"
_NOTO = Path("/usr/share/fonts/truetype/noto")
_CJK = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
_RUBIK = _FONTS / "rubik.woff2"
# Each font: its file, its place in a font collection, and the weight to use
# from a file that holds every weight.
_FACES: dict[str, tuple[Path, int, int | None]] = {
    "words": (_RUBIK, 0, 500),
    "bold": (_RUBIK, 0, 700),
    "score": (_FONTS / "LilitaOne-Regular.ttf", 0, None),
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
    "reddit": (_FONTS / "reddit-sans-latin.woff2", 0, 750),
    "reddit-heavy": (_FONTS / "reddit-sans-latin.woff2", 0, 800),
    "saira": (_FONTS / "saira-latin.woff2", 0, 800),
    "saira-mid": (_FONTS / "saira-latin.woff2", 0, 600),
    "tomorrow": (_FONTS / "tomorrow-700-latin.woff2", 0, None),
    "tomorrow-heavy": (_FONTS / "tomorrow-800-latin.woff2", 0, None),
}
_RUBIK_STYLES = ("words", "bold")
_OWN = (*_RUBIK_STYLES, "score", "reddit", "reddit-heavy", "saira", "saira-mid", "tomorrow",
        "tomorrow-heavy")
_FALLBACK = tuple(name for name in _FACES if name not in _OWN)
_EMOJI = _NOTO / "NotoColorEmoji.ttf"
_EMOJI_SIZE = 109  # the only size the colour emoji font draws at
# A character no font has, so a font draws its box for a missing one.
_MISSING = "\U0010fffd"
_INVISIBLE = frozenset("\u200d\ufe0f\ufe0e\u200b\u200c\u2060")
_FIGURES = ["tnum"] if features.check_feature("raqm") else None

_TRAY = {"title": "#fcfcf7", "count": "#c6dcef", "gain": "#97fa9a", "loss": "#ffac96",
         "none": "#bed3e4", "shadow": "#061629"}
_SKINS = {
    "trophy": ("#fff895", "#ffdc3d", "#ffb619", "#fa930c", "#cd5c08", "#793111", "#ffffdf"),
    "rank": ("#ffffff", "#f5fcff", "#dcecff", "#c5dcf5", "#8cb2d8", "#446497", "#ffffff"),
    "gain": ("#d1ff8b", "#a0ef66", "#65e570", "#40cc70", "#15975f", "#165844", "#f3ffcc"),
    "loss": ("#ffc2a0", "#ff937a", "#ff605a", "#ff5546", "#da3645", "#811831", "#ffe4b5"),
}
_DAY = {
    "look": "lake", "art": "light", "dark": False, "title": "#0f2c4a", "label": "#234160",
    "name": "#132840",
    "pct": "#455c72", "good": "#05703e", "bad": "#ba2932", "new": "#8a4604",
    "ink": "#132c47", "secondary": "#2f5168", "rise": "#005432", "fall": "#9c1726",
    "ground": "#f4f6f2", "shade": "#e2ecee", "rule": "#cddadd", "light": "#ffffff",
    "focus": ("#fff4c5", "#ffe394"), "socket": ("#d0dae0", "#a1b2bf", "#fefeff"),
    "head": ("#305778", "#122f4a"), "edge": "#102941", "rail": "#57748d",
    "ridge": ("#edfaff", "#8eabc0"), "star_drop": "#7f4211", "star_rim": "#7f4211",
    "bevel": ("#9dc4e0", "#88aabf", "#395d7a", "#244662", "#23405f", "#385a72", "#5d839b",
              "#85aec8"),
    "tray": _TRAY, "skins": _SKINS, "score_edge": "#0c1932", "roof": None, "rim": None,
    "figures": None, "stars": None, "defence": "Defence", "faces": {"title": "score", "label": "score",
                                                     "pct": "score"},
}
_NIGHT = {
    **_DAY, "art": "dark", "dark": True, "title": "#f5fbff", "label": "#c7dafa",
    "name": "#edf6ff",
    "pct": "#b5cce4", "good": "#7bebb1", "bad": "#ff958d", "new": "#ffda71",
    "ink": "#f1f6ff", "secondary": "#bacde6", "rise": "#7bebb1", "fall": "#ff958d",
    "ground": "#172d4b", "shade": "#142741", "rule": "#0d2036", "light": "#253e5b",
    "focus": ("#29445f", "#233d5a"), "socket": ("#0d1c32", "#091627", "#4b6380"),
    "head": ("#294462", "#172d4d"), "edge": "#040f24", "rail": "#365272",
    "ridge": ("#9ebdd9", "#516d92"), "star_drop": "#111a2e", "star_rim": "#ffe38c",
    "bevel": ("#6384a9", "#5681a9", "#274465", "#1c3958", "#1d3550", "#233f63", "#3a5c80",
              "#6383a4"),
}
_SUNDOWN_DAY = {
    **_DAY, "look": "sundown", "art": "sundown-light", "title": "#2a1708", "label": "#4a2a12",
    "rim": "#ffe6ae", "name": "#2a1708", "pct": "#6a4a2a", "good": "#17702f", "bad": "#b3261e",
    "new": "#9c3f08", "ink": "#ffe9c4", "secondary": "#ffe9c4", "rise": "#74e08c",
    "fall": "#ff9382", "sheet": "#fff3d6", "inset": "#fbe4ba", "raised": "#f3d09c",
    "edge": "#3a1710", "lip": "#8a3f24", "cast": (28, 60, 18, 87),
    "tray": {"title": "#2a1708", "count": "#6a4a2a", "gain": "#17702f", "loss": "#b3261e",
             "none": "#6a4a2a", "shadow": None},
    "figures": {"label": "#6a4a2a", "trophy": "#865000", "rank": "#2a1708",
                "gain": "#17702f", "loss": "#b3261e"},
    "stars": ("#d98200", "#6b3500", (42, 23, 8, 20), (42, 23, 8, 128)),
    "roof": ("#c7403d", "#8f2d3a", "#ff8f49", "#3a1710"), "defence": "Defense",
    "faces": {"score": "saira", "words": "reddit", "bold": "tomorrow-heavy", "title": "tomorrow",
              "label": "reddit-heavy", "pct": "saira-mid"},
}
_SUNDOWN_NIGHT = {
    **_SUNDOWN_DAY, "art": "sundown-dark", "dark": True, "title": "#fff1d6", "label": "#f0cdb8",
    "rim": "#1c0c14", "name": "#fff1d6", "pct": "#dcc09a", "good": "#74e08c", "bad": "#ff9382",
    "new": "#ffab5c", "ink": "#f3dcc0", "secondary": "#f3dcc0", "sheet": "#2a1712",
    "inset": "#361e17", "raised": "#47281d", "edge": "#0c0504", "lip": "#190b08",
    "cast": (4, 14, 9, 128),
    "tray": {"title": "#fff1d6", "count": "#dcc09a", "gain": "#74e08c", "loss": "#ff9382",
             "none": "#dcc09a", "shadow": None},
    "figures": {"label": "#dcc09a", "trophy": "#ffca4f", "rank": "#fff1d6",
                "gain": "#74e08c", "loss": "#ff9382"},
    "stars": ("#ffb52e", "#6b3500", (255, 240, 220, 20), (255, 240, 220, 128)),
    "roof": ("#c7403d", "#8f2d3a", "#ff8f49", "#0c0504"),
}
_LOOKS = {"lake": (_DAY, _NIGHT), "sundown": (_SUNDOWN_DAY, _SUNDOWN_NIGHT)}
_STAR = ((50, 6), (63, 32), (94, 37), (72, 59), (77, 89), (50, 75), (23, 89), (28, 59), (6, 37),
         (37, 32))
_FACETS = ("#ffd433", "#fff578", "#ffb00a", "#e96e09", "#ffcb15", "#ff8814", "#ffc526",
           "#ffad0b", "#fff373", "#fffabe")
_GLINTS = ((((49, 10), (52, 37), (50, 49), (43, 34)), "#ffffc6"),
           (((10, 38), (38, 34), (50, 49), (26, 41)), "#ffffe6"),
           (((50, 49), (62, 34), (92, 38)), "#ffed6a"),
           (((50, 49), (72, 59), (76, 85)), "#ff8c05"),
           (((50, 49), (24, 85), (34, 61)), "#fff99b"))
WIDTH, HEIGHT = 1600, 1200
# Drawn at twice the size, then shrunk, for smooth edges.
_SCALE = 2
_BATTLES_PER_SIDE = 8
_ROW = 68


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
    """Rubik's figures of one width, which Pillow sets only with raqm."""
    return _FIGURES if name in _RUBIK_STYLES else None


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


def _mix(a: str | tuple[int, ...], b: str | tuple[int, ...], share: float) -> tuple[int, ...]:
    """The colour `share` of the way from `a` to `b`."""
    first, second = (ImageColor.getrgb(c) if isinstance(c, str) else c for c in (a, b))
    return tuple(round(x * (1 - share) + y * share) for x, y in zip(first, second, strict=True))


def _ramp(width: int, height: int, stops: Sequence[tuple[float, Any]]) -> Image.Image:
    """`width` x `height` pixels shading from top to bottom through `stops`,
    each a fraction of the height, from 0 to 1, and its colour."""
    colours = []
    for y in range(height):
        at = y / max(1, height - 1)
        low, a, high, b = next((low, a, high, b) for (low, a), (high, b) in pairwise(stops)
                               if low <= at <= high)
        colours.append((*_mix(a, b, (at - low) / (high - low)), 255))
    strip = Image.new("RGBA", (1, height))
    strip.putdata(colours)
    return strip.resize((width, height), Image.Resampling.NEAREST)


def _moved(image: Image.Image, x: int, y: int) -> Image.Image:
    layer = Image.new(image.mode, image.size)
    layer.paste(image, (x, y))
    return layer


def _paint(image: Image.Image, mask: Image.Image, paint: Any) -> None:
    image.paste(paint, (0, 0, *image.size), mask)


def _at(points: Sequence[tuple[float, float]]) -> list[tuple[int, int]]:
    return [(round(x * _SCALE), round(y * _SCALE)) for x, y in points]


def _octagon(x: float, y: float, width: float, height: float,
             corner: float) -> list[tuple[float, float]]:
    """A box with its corners cut off `corner` along each side."""
    return [(x + corner, y), (x + width - corner, y), (x + width, y + corner),
            (x + width, y + height - corner), (x + width - corner, y + height),
            (x + corner, y + height), (x, y + height - corner), (x, y + corner)]


def _cut(image: Image.Image, x: float, y: float, width: float, height: float, corner: float,
         paint: Any) -> None:
    """An `_octagon` in one colour, or shading through `paint`'s stops."""
    if isinstance(paint, list):
        mask = Image.new("L", (round(width * _SCALE), round(height * _SCALE)))
        ImageDraw.Draw(mask).polygon(_at(_octagon(0, 0, width, height, corner)), 255)
        image.paste(_ramp(*mask.size, paint), (round(x * _SCALE), round(y * _SCALE)), mask)
    else:
        ImageDraw.Draw(image).polygon(_at(_octagon(x, y, width, height, corner)), paint)


def _bevel(image: Image.Image, x: float, y: float, width: float, height: float, corner: float,
           depth: float, colours: Sequence[str]) -> None:
    """The flat faces of an `_octagon`'s rim, `depth` wide, one colour each
    clockwise from the top: lit from above, shaded below."""
    outside = _at(_octagon(x, y, width, height, corner))
    inside = _at(_octagon(x + depth, y + depth, width - 2 * depth, height - 2 * depth,
                          max(1, corner - depth * 0.58)))
    draw = ImageDraw.Draw(image)
    for index, colour in enumerate(colours):
        after = (index + 1) % 8
        draw.polygon([outside[index], outside[after], inside[after], inside[index]], colour)


@cache
def _star(size: int, lit: bool, look: str, dark: bool) -> Image.Image:
    """A five-point star `size` across: gold with ten flat facets, glints
    and a rim, or an empty socket in the look and theme's colours; in
    Sundown flat, one colour with a thin edge, or hollow, as the website
    draws its stars. Drawn 6 times larger, then shrunk."""
    large = size * 6
    tile = Image.new("RGBA", (large, large))
    draw = ImageDraw.Draw(tile)

    def paint(points: Sequence[tuple[float, float]], colour: Any, stroke: float = 0,
              drop: float = 0) -> None:
        corners = [(round(x * large / 100), round((y + drop) * large / 100)) for x, y in points]
        draw.polygon(corners, colour)
        if stroke:
            reach = round(stroke * large / 100)
            draw.line([*corners, *corners[:2]], colour, width=reach * 2, joint="curve")
            for x, y in corners:
                draw.ellipse((x - reach, y - reach, x + reach, y + reach), colour)

    colours = _LOOKS[look][dark]
    if colours["stars"]:
        fill, edge, hollow, hollow_edge = colours["stars"]
        paint(_STAR, edge if lit else hollow_edge, 3 if lit else 4)
        paint(_STAR, fill if lit else hollow)
    elif not lit:
        face, shade, edge = colours["socket"]
        paint(_STAR, edge, 3, 4)
        paint(_STAR, shade, 3)
        paint(_STAR, face, 1, 2)
    else:
        paint(_STAR, colours["star_drop"], 5, 4)
        paint(_STAR, colours["star_rim"], 5)
        paint(_STAR, "#fda10c", 2, 2)
        paint(_STAR, "#fff377", 1)
        for index, colour in enumerate(_FACETS):
            paint([_STAR[index], _STAR[(index + 1) % 10], (50, 49)], colour)
        for points, colour in _GLINTS:
            paint(points, colour)
    return tile.resize((size * _SCALE, size * _SCALE), Image.Resampling.LANCZOS)


class _Canvas:
    """A picture at twice its size, drawn in picture coordinates."""

    def __init__(self, image: Image.Image, colours: Mapping[str, Any]) -> None:
        self.image = image
        self.colours = colours

    @staticmethod
    def s(value: float) -> int:
        return round(value * _SCALE)

    def face(self, style: str) -> str:
        """The font the look draws `style` in."""
        return self.colours["faces"].get(style, style)

    def width(self, text: str, size: float, style: str = "score") -> float:
        return _measure(text, self.s(size), self.face(style)) / _SCALE

    def text(
        self, x: float, y: float, text: str, size: float, colour: str, style: str = "words",
        anchor: str = "left", rim: bool = False,
    ) -> float:
        """Draw `text` with its baseline at `y`, starting, centred or ending
        at `x` by `anchor`, with `rim`, words on the land, outlined in the
        look's rim colour when it has one; returns its width."""
        outline = {"stroke_width": max(2, round(size * _SCALE * 0.06)),
                   "stroke_fill": self.colours["rim"]} if rim and self.colours["rim"] else {}
        size = self.s(size)
        runs = _runs(text, self.face(style))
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
                          anchor="ls", features=_features(name), **outline)
            left += _run_width(name, part, size)
        return total / _SCALE

    def centred(self, x: float, middle: float, text: str, size: float, colour: str,
                style: str = "score", anchor: str = "middle", depth: float = 0,
                rim: bool = False) -> float:
        """`text` in Lilita One with its figures' middle at `middle`, so text
        of every size shares one centre line. A leading minus sign ending at
        `x` sits higher, level with that middle; `depth` puts a dark copy
        that far below as a shadow where the look has one. Returns the width
        after any such sign."""
        baseline = middle + round(size * 0.35)
        depth = depth if self.colours["tray"]["shadow"] else 0
        if text.startswith("−") and anchor == "right":
            left = x - self.width(text[1:], size, style)
            raised = baseline - round(size * 0.10)
            if depth:
                self.text(left, raised + depth, "−", size, self.colours["tray"]["shadow"], style,
                          anchor)
            self.text(left, raised, "−", size, colour, style, anchor)
            text = text[1:]
        if depth:
            self.text(x, baseline + depth, text, size, self.colours["tray"]["shadow"], style,
                      anchor)
        return self.text(x, baseline, text, size, colour, style, anchor, rim)

    def name(self, x: float, middle: float, text: str, room: float, title: bool = False) -> float:
        """A name in the look's name font (Rubik, or Reddit Sans and the
        title in Tomorrow) with its middle at `middle`: a row's starting at
        `x`, the title's centred on it, shrunk to fit `room`, down to 36 or
        56, then cut short. In dark, the grey and black of symbols a font
        draws in its own colours, such as an emoji card suit, take the
        name's colour, so they stay visible; a rim, where the look has one,
        goes round the title afterwards, so it keeps its own colour.
        Returns its width."""
        style, size, least = ("bold", 72.0, 56) if title else ("words", 42.0, 36)
        while size > least and self.width(text, size, style) > room:
            size -= 0.5
        text = _fit(text, self.s(size), self.s(room), self.face(style))
        width, height = self.width(text, size, style), round(size * 1.8)
        colour = self.colours["title" if title else "name"]
        tile = _Canvas(Image.new("RGBA", (self.s(width + 24), self.s(height))), self.colours)
        tile.text(12, height * 0.5 + size * 0.35, text, size, colour, style)
        if self.colours["dark"]:
            red, green, blue, alpha = tile.image.split()
            high = ImageChops.lighter(red, ImageChops.lighter(green, blue))
            low = ImageChops.darker(red, ImageChops.darker(green, blue))
            grey = ImageChops.multiply(
                ImageChops.subtract(high, low).point(lambda value: 255 if value < 24 else 0),
                high.point(lambda value: 255 if value < 200 else 0))
            paint = Image.new("RGBA", tile.image.size, colour)
            paint.putalpha(alpha)
            tile.image.paste(paint, (0, 0), grey)
        if title and self.colours["rim"]:
            under = _Canvas(Image.new("RGBA", tile.image.size), self.colours)
            under.text(12, height * 0.5 + size * 0.35, text, size, self.colours["rim"], style,
                       rim=True)
            under.image.alpha_composite(tile.image)
            tile = under
        left = x - width / 2 if title else x
        self.image.alpha_composite(tile.image, (self.s(left - 12), self.s(middle - height * 0.5)))
        return width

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


def _number(value: int) -> str:
    return f"{value:,}"


def _signed(value: int) -> str:
    return f"+{value:,}" if value > 0 else f"−{-value:,}" if value < 0 else "0"


def _score(canvas: _Canvas, centre: float, baseline: float, text: str, size: float,
           skin: str) -> None:
    """`text` in raised letters centred on `centre`: a face shading through
    `skin`'s top, upper, lower and base colours with thin planed edges of
    its shine and middle colours, on a block shading from its middle to side
    colour that leans toward the picture's lower middle, with a dark outline
    round it all. A leading minus sign sits higher, level with the figures'
    middle. A look with flat figures, Sundown, draws them flat in
    Saira in `skin`'s figure colour instead."""
    if canvas.colours["figures"]:
        canvas.text(centre, baseline, text, size, canvas.colours["figures"][skin], "score",
                    "middle")
        return
    font = _face("score", canvas.s(size))
    edge, depth = max(3, round(size * 0.058)), round(size * 0.092)
    lean = round((WIDTH / 2 - centre) * 0.011)
    box = font.getbbox(text, anchor="ls")  # type: ignore[union-attr]
    margin = canvas.s(28)
    room = (box[2] - box[0] + margin * 2, box[3] - box[1] + margin * 2)
    face, outline = Image.new("L", room), Image.new("L", room)
    origin = (margin - box[0], margin - box[1])
    for target, stroke in ((face, 0), (outline, canvas.s(edge))):
        draw = ImageDraw.Draw(target)
        letters: dict[str, Any] = {"font": font, "anchor": "ls", "fill": 255,
                                   "stroke_width": stroke, "stroke_fill": 255}
        if text.startswith("−"):
            draw.text((origin[0], origin[1] - canvas.s(size * 0.10)), "−", **letters)
            draw.text((origin[0] + font.getlength("−"), origin[1]), text[1:], **letters)  # type: ignore[union-attr]
        else:
            draw.text(origin, text, **letters)
    top, upper, lower, base, middle, side, shine = canvas.colours["skins"][skin]
    block = Image.new("RGBA", room)
    steps = canvas.s(depth)
    for step in range(steps + 1, -1, -2):
        _paint(block, _moved(outline, round(lean * step / depth), step),
               canvas.colours["score_edge"])
    for step in range(steps, 0, -1):
        _paint(block, _moved(face, round(lean * step / depth), step),
               _mix(middle, side, step / steps))
    pigment = Image.new("RGBA", room, base)
    pigment.paste(_ramp(room[0], room[1] - 2 * margin,
                        [(0, top), (0.43, upper), (0.52, lower), (1, base)]), (0, margin))
    _paint(block, face, pigment)
    _paint(block, ImageChops.subtract(face, _moved(face, canvas.s(-0.5), canvas.s(3))), shine)
    _paint(block, ImageChops.subtract(face, _moved(face, canvas.s(0.5), canvas.s(-1))), middle)
    canvas.image.alpha_composite(block, (canvas.s(centre) - room[0] // 2,
                                         canvas.s(baseline) - origin[1]))


def _sky(canvas: _Canvas, day: Mapping[str, Any], compact: bool) -> None:
    """The Season day and the player, then trophies, rank and net now in
    raised figures, each unknown one as "pending"; the compact sky leaves
    room for 8 rows a side below. In Sundown the words are outlined in the
    rim colour, and the three figures sit on a sign, as on the website's
    Dashboard, a little lower in the compact sky to clear the name and a
    little narrower to keep apart."""
    colours = canvas.colours
    drop = 16 if colours["figures"] and compact else 0
    if colours["figures"]:
        _sign(canvas, 240, 144 if compact else 180, 1120, 184 if compact else 204)
    labels = colours["figures"]["label"] if colours["figures"] else colours["label"]
    canvas.centred(WIDTH / 2, 36 if compact else 48, f"Day {day['day_number']}", 40,
                   colours["label"], "label", rim=True)
    canvas.name(WIDTH / 2, 96 if compact else 132, day["name"], 976, title=True)
    start, now, rank = day["start_trophies"], day["trophies"], day["rank"]
    net = day.get("net", None if start is None or now is None else now - start)
    values = (
        ("Trophies", None if now is None else _number(now), "trophy"),
        ("Rank", None if rank is None else f"#{_number(rank)}", "rank"),
        ("Net", None if net is None else _signed(net),
         "gain" if net and net > 0 else "loss" if net else "rank"),
    )
    centres = (464, 800, 1136) if compact else (432, 800, 1168)
    for centre, (label, value, skin) in zip(centres, values, strict=True):
        canvas.centred(centre, (160 if compact else 224) + drop, label, 40, labels, "label")
        size, baseline = (100, 276 + drop) if compact else (108, 352)
        if value is None:
            canvas.centred(centre, baseline - round(size * 0.35), "pending", 48, labels, "label")
            continue
        room = (360, 290) if colours["figures"] else (396, 308)
        while canvas.width(value, size) > (room[0] if centre == 800 else room[1]):
            size -= 1
        _score(canvas, centre, baseline, value, size, skin)


def _tray(canvas: _Canvas, x: float, y: float, rows: int, marked: int | None) -> None:
    """A die-cast metal tray: its rim, a planed top edge facing the sun and
    a header band, then `rows` rows, row `marked` lit up. In Sundown it is
    the website's sign under a tiled roof instead, its rows planks, every
    other one a shade deeper, on two posts where the grass shows below."""
    image, colours = canvas.image, canvas.colours
    width, height, corner = 776, 96 + _ROW * rows + (16 if rows else 0), 24
    if colours["figures"]:
        if y + height + 40 <= 1100:
            for left in (x + round(width * 0.12), x + width - round(width * 0.12) - 24):
                _cut(image, left, y + height + 12, 24, 28, 0, colours["edge"])
                _cut(image, left + 4, y + height + 12, 16, 28, 0, colours["lip"])
        _sign(canvas, x, y, width, height)
        for index in range(rows):
            shade = "raised" if index == marked else "sheet" if index % 2 else "inset"
            _cut(image, x, y + 96 + _ROW * index, width, _ROW, 0, colours[shade])
        _roof(canvas, x - 4, y - 24, width + 8)
        return
    _cut(image, x, y + 8, width, height, corner, colours["edge"])
    _cut(image, x, y, width, height + 4, corner, colours["edge"])
    _cut(image, x + 5, y + 5, width - 10, height - 8, 21, colours["rail"])
    _bevel(image, x + 5, y + 5, width - 10, height - 8, 21, 8, colours["bevel"])
    lit, dim = colours["ridge"]
    ridge = _ramp(canvas.s(2), canvas.s(width - 52),
                  [(0, dim), (0.25, lit), (0.45, dim), (0.81, lit), (1, dim)])
    image.paste(ridge.transpose(Image.Transpose.ROTATE_90), (canvas.s(x + 26), canvas.s(y + 5)))
    band, (high, low) = height - 20, colours["head"]
    _cut(image, x + 10, y + 10, width - 20, band, 17,
         [(0, high), (34 / band, _mix(high, low, 0.30)), (40 / band, _mix(high, low, 0.57)),
          (76 / band, low), (1, low)])
    if not rows:
        return
    _cut(image, x + 10, y + 88, width - 20, rows * _ROW + 14, 12, colours["edge"])
    inner = width - 28
    block = Image.new("RGBA", (canvas.s(inner), canvas.s(rows * _ROW + 6)), colours["ground"])
    mask = Image.new("L", block.size)
    ImageDraw.Draw(mask).polygon(_at(_octagon(0, 0, inner, rows * _ROW + 6, 10)), 255)
    for index in range(rows):
        first = 0 if index == 0 else 4 + index * _ROW
        last = 4 + (index + 1) * _ROW + (2 if index == rows - 1 else 0)
        top, bottom = (colours["focus"] if index == marked
                       else (colours["ground"], colours["shade"]))
        _cut(block, 0, first, inner, last - first, 0, [(0, top), (1, bottom)])
        if index:
            _cut(block, 0, first - 2, inner, 2, 0, colours["rule"])
            _cut(block, 0, first, inner, 2, 0, colours["light"])
    image.paste(block, (canvas.s(x + 14), canvas.s(y + 92)), mask)


def _roof(canvas: _Canvas, x: float, y: float, width: float) -> None:
    """A sign's tiled roof as the website draws it, 7 art pixels of 4 tall:
    an edge round it with its top corners notched 2 pixels, inside it red
    tiles 5 pixels wide with a dark seam between each, and a lit top row."""
    tile, seam, lit, edge = canvas.colours["roof"]
    image = canvas.image
    for box in ((x, y + 8, width, 20), (x + 8, y, width - 16, 4)):
        _cut(image, *box, 0, edge)
    for box in ((x + 4, y + 8, width - 8, 16), (x + 8, y + 4, width - 16, 4)):
        _cut(image, *box, 0, tile)
    for left in range(round(x) + 24, round(x + width) - 4, 24):
        _cut(image, left, y + 8, 4, 16, 0, seam)
    _cut(image, x + 8, y + 4, width - 16, 4, 0, lit)


def _sign(canvas: _Canvas, x: float, y: float, width: float, height: float) -> None:
    """A sign as the website draws it, in art pixels 4 wide: a sheet with an
    edge round it, its corners notched, then under it a lip a pixel wider
    each side, another edge and its shadow on the land."""
    image, colours = canvas.image, canvas.colours
    shadow = Image.new("RGBA", (canvas.s(width), canvas.s(8)), colours["cast"])
    image.alpha_composite(shadow, (canvas.s(x), canvas.s(y + height + 12)))
    _cut(image, x - 4, y + height, width + 8, 8, 0, colours["lip"])
    for box in ((x, y + height, width, 4), (x, y + height + 8, width, 4),
                (x - 4, y, width + 8, height), (x, y - 4, width, 4)):
        _cut(image, *box, 0, colours["edge"])
    _cut(image, x, y, width, height, 0, colours["sheet"])


def _side(canvas: _Canvas, x: float, top: float, battles: Sequence[Mapping[str, Any]],
          attack: bool, count: int | None, total: int | None) -> None:
    """A tray of attacks or defences: its count, a dash when not known, and
    its total when known, then each battle, newest first, the one marked new lit up."""
    shown = list(reversed(battles[-_BATTLES_PER_SIDE:]))
    _tray(canvas, x, top, len(shown),
          next((index for index, battle in enumerate(shown) if battle["new"]), None))
    middle, tray = top + 48, canvas.colours["tray"]
    defences = f"{canvas.colours['defence']}s"
    title = canvas.centred(x + 36, middle, "Attacks" if attack else defences, 52,
                           tray["title"], "title", anchor="left", depth=3)
    canvas.centred(x + 36 + title + 16, middle,
                   f"{'–' if count is None else count}/{_BATTLES_PER_SIDE}", 40,
                   tray["count"], anchor="left", depth=2)
    if count == 0:
        canvas.centred(x + 744, middle, f"No {'attacks' if attack else defences.lower()} yet",
                       40, tray["none"], "label", anchor="right", depth=2)
    elif total is not None:
        canvas.centred(x + 744, middle, _signed(total), 56, tray["gain" if attack else "loss"],
                       anchor="right", depth=3)
    for index, battle in enumerate(shown):
        _row(canvas, x, top + 130 + _ROW * index, battle, attack)


def _row(canvas: _Canvas, x: float, middle: float, battle: Mapping[str, Any],
         attack: bool) -> None:
    colours = canvas.colours
    new = battle["new"]
    room = 356 - (canvas.width("New", 36) + 14 if new else 0)
    named = canvas.name(x + 32, middle, battle["name"], room)
    if new:
        canvas.centred(x + 32 + named + 14, middle, "New", 36, colours["new"], "label",
                       anchor="left")
    for index in range(3):
        canvas.image.alpha_composite(_star(38, index < battle["stars"], colours["look"],
                                           colours["dark"]),
                                     (canvas.s(x + 400 + 42 * index), canvas.s(middle - 19)))
    canvas.centred(x + 636, middle, f"{battle['destruction']}%", 38, colours["pct"], "pct",
                   anchor="right")
    canvas.centred(x + 744, middle, _signed(battle["trophies"]), 44,
                   colours["good" if attack else "bad"], anchor="right")


def _foot(canvas: _Canvas, day: Mapping[str, Any]) -> None:
    """Where the day started, how far the rank has moved since, and the
    Clash Lens logo with its address."""
    colours = canvas.colours
    middle, size, x = 1156, 52, 44
    start, rank, now = day["start_trophies"], day["start_rank"], day["rank"]
    if start is not None:
        x += canvas.centred(x, middle, "Start", size, colours["secondary"], "label",
                            anchor="left") + 16
        x += canvas.centred(x, middle, _number(start), size, colours["ink"], anchor="left") + 32
    if rank is not None:
        x += canvas.centred(x, middle, f"#{_number(rank)}", size, colours["ink"],
                            anchor="left") + 12
        if now is not None and now != rank:
            colour = colours["rise" if now < rank else "fall"]
            x += canvas.arrow(x, middle + size * 0.35, size, now < rank, colour) + 8
            canvas.centred(x, middle, _number(abs(now - rank)), size, colour, anchor="left")
    site = canvas.centred(1556, middle, "clashlens.net", size, colours["ink"], "label",
                          anchor="right")
    canvas.mark(1556 - site - 80, middle - 36, 72)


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
# takes about 70 MB, and memory freed on a thread stays kept for it, so drawing
# on the bot's other threads in turn took the bot past its 384 MiB. Each process
# draws or holds waiting at most `_MOST_DRAWING`: attack alerts any of them,
# /stats at most `_MOST_BESIDE_ALERTS`, so alerts always have the rest, and the
# private API, a process of its own without alerts, as many for the website.
_DRAWER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="picture")
_MOST_DRAWING = 6
_MOST_BESIDE_ALERTS = 4
_DRAWING = threading.BoundedSemaphore(_MOST_DRAWING)
_BESIDE_ALERTS = threading.BoundedSemaphore(_MOST_BESIDE_ALERTS)


class Busy(Exception):
    """Too many pictures are being drawn or waiting already, or this one's
    turn came after its time was up."""


def place(*, alert: bool = False) -> Callable[[], None]:
    """Take a place for one picture, for an attack alert or else for /stats
    or the website, raising Busy when none is free; returns what gives the
    place back."""
    taken: list[threading.BoundedSemaphore] = []

    def give_back() -> None:
        for semaphore in taken:
            semaphore.release()

    for semaphore in [_DRAWING] if alert else [_BESIDE_ALERTS, _DRAWING]:
        if not semaphore.acquire(blocking=False):
            give_back()
            raise Busy
        taken.append(semaphore)
    return give_back


def drawing(day: Mapping[str, Any], dark: bool, *, alert: bool = False,
            held: Callable[[], None] | None = None, until: float = math.inf) -> Future[bytes]:
    """`draw(day, dark)` on the drawing thread, in the place `held` gives
    back, or else in one taken here as `place` does, given back once the
    drawing ends. A picture cancelled before it starts, or whose turn comes
    after `until` on the monotonic clock, is not drawn; the latter is Busy."""
    give_back = place(alert=alert) if held is None else held

    def drawn() -> bytes:
        if time.monotonic() >= until:
            raise Busy
        return draw(day, dark)

    try:
        future = _DRAWER.submit(drawn)
    except BaseException:
        give_back()
        raise
    future.add_done_callback(lambda _done: give_back())
    return future


def draw(day: Mapping[str, Any], dark: bool, look: str = "lake") -> bytes:
    """The PNG picture of `day` (`legend_day`): its Season day, the player,
    trophies, rank and net now, then each attack and defence, newest first
    with the new defence marked, and where the day started. The net and each
    side's count and total come from its battles unless `day` gives `net`,
    `attack_head` or `defense_head`, a (count, total) either of which may be
    None. The bot and the private API draw only through `drawing`, in the
    lake look; `look` "sundown" draws the website's Sundown look instead."""
    out = io.BytesIO()
    _drawn(day, dark, look).convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def _drawn(day: Mapping[str, Any], dark: bool, look: str) -> Image.Image:
    """The scene with room for the day's rows: the lake for at most 4 rows a
    side, its castle above the trays; the harbor for 8 defences and no
    attacks, its castle lower, beside the empty attack tray; otherwise the
    vista, its castle high up, under a shorter sky. Sundown's scenes of the
    same names leave the same room."""
    attacks, defences = day["attacks"], day["defenses"]
    rows = min(_BATTLES_PER_SIDE, max(len(attacks), len(defences)))
    layout = ("lake" if rows <= 4 else "harbor" if not attacks and rows == _BATTLES_PER_SIDE
              else "vista")
    colours = _LOOKS[look][dark]
    with Image.open(_ART / f"{colours['art']}-{layout}.png") as art:
        image = art.convert("RGBA").resize((WIDTH * _SCALE, HEIGHT * _SCALE),
                                           Image.Resampling.NEAREST)
    canvas = _Canvas(image, colours)
    _sky(canvas, day, compact=layout == "vista")
    top = 992 - _ROW * rows
    for x, battles, attack, head in ((16, attacks, True, "attack_head"),
                                     (WIDTH / 2 + 8, defences, False, "defense_head")):
        listed = (len(battles), sum(battle["trophies"] for battle in battles))
        _side(canvas, x, top, battles, attack, *day.get(head, listed))
    _foot(canvas, day)
    # Halving by averaging each 2 x 2 keeps every art pixel exactly its colour.
    return canvas.image.reduce(_SCALE)
