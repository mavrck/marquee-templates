"""PNG previews of each layout, filled with its example content, pixel for pixel.

Uses the Adafruit GFX font bitmaps the firmware draws with, and the same row and column
splitting as the generated C++, so text sizes, positions and clipping match the panels.
The components here are reference drawings of what each one is meant to do; the firmware
has its own implementations, and its desktop test checks they draw the same pixels (from
each preview's .json).

Each PNG has the display as LEDs on top and the layout's regions underneath.
"""

from __future__ import annotations

import base64
import os
import re
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .check import flatten_colors
from .layout import PLACEMENT, PLACEHOLDER, REF, SEGMENT, Rect, cell, parse_padding, parse_size, select, split
from .load import Contract, Repo
from .sine import icos, isin, rdiv

ARDUINO_GFX = Path.home() / "Documents" / "Arduino" / "libraries" / "Adafruit_GFX_Library"

# Previews show the moment this long after the item started: where scrolling text is
# then. The firmware's components work out positions from the same elapsed time.
PREVIEW_ELAPSED_MS = 6000
# ...at this time: 2026-11-28 02:42:05 UTC, 9:42 PM the evening before in Cincinnati.
PREVIEW_NOW = 1795833725
# ...on a screen in this time zone, with a 12-hour clock.
PREVIEW_SCREEN = {"clock_24h": False, "timezone_posix": "EST5EDT,M3.2.0,M11.1.0"}

BLACK = "#000000"
EVERYWHERE = Rect(-16384, -16384, 32767, 32767)


def hex_color(r: int, g: int, b: int) -> str:
    return f"#{r:02X}{g:02X}{b:02X}"


def color565(v: int) -> str:
    """An RGB565 value as #RRGGBB that converts back to the same RGB565."""
    r, g, b = (v >> 11) & 0x1F, (v >> 5) & 0x3F, v & 0x1F
    return hex_color((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))


def tdiv(a: int, b: int) -> int:
    """Division truncating toward zero, as C's / does."""
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def f32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


# ---- Fonts ----------------------------------------------------------------------------

class GfxFont:
    """An Adafruit GFX font (Fonts/*.h): glyph bitmaps drawn from the baseline."""

    builtin = False

    def __init__(self, path: Path):
        text = path.read_text(encoding="latin-1")
        bitmap_src = text[text.index("Bitmaps[]"):text.index("};", text.index("Bitmaps[]"))]
        self.bitmap = [int(h, 16) for h in re.findall(r"0x([0-9A-Fa-f]{2})\b", bitmap_src)]
        glyph_src = text[text.index("Glyphs[]"):text.index("};", text.index("Glyphs[]"))]
        self.glyphs = [tuple(int(v) for v in g) for g in re.findall(
            r"\{\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(-?\d+),\s*(-?\d+)\s*\}", glyph_src)]
        first, last, y_advance = re.search(r"0x([0-9A-Fa-f]+),\s*0x([0-9A-Fa-f]+),\s*(\d+)\s*\}\s*;", text).groups()
        self.first, self.last, self.line_height = int(first, 16), int(last, 16), int(y_advance)
        self.cap_height = self.glyph("H")[2]
        # How far glyphs reach below the baseline (the tails of g, p, y).
        self.descent = max(0, max(dy + h for _, _, h, _, _, dy in self.glyphs))

    def glyph(self, ch: str) -> tuple[int, ...]:
        code = ord(ch)
        if not self.first <= code <= self.last:
            code = ord("?")
        return self.glyphs[code - self.first]

    def width(self, text: str) -> int:
        return sum(self.glyph(ch)[3] for ch in text)

    def draw(self, canvas: Canvas, x: int, cap_top: int, text: str, color: str, clip: Rect) -> None:
        baseline = cap_top + self.cap_height
        for ch in text:
            offset, w, h, advance, dx, dy = self.glyph(ch)
            bits = 0
            n = 0
            for yy in range(h):
                for xx in range(w):
                    if n % 8 == 0:
                        bits = self.bitmap[offset + n // 8]
                    if bits & 0x80:
                        canvas.set(x + dx + xx, baseline + dy + yy, color, clip)
                    bits = (bits << 1) & 0xFF
                    n += 1
            x += advance


class BuiltinFont:
    """The Adafruit GFX built-in 5 x 7 font (glcdfont.c): 6 px per character."""

    builtin = True
    line_height = 8
    cap_height = 7
    descent = 1

    def __init__(self, path: Path):
        text = path.read_text(encoding="latin-1")
        body = text[text.index("font[]"):]
        self.data = [int(h, 16) for h in re.findall(r"0x([0-9A-Fa-f]{2})\b", body)]

    def width(self, text: str) -> int:
        return len(text) * 6

    def draw(self, canvas: Canvas, x: int, cap_top: int, text: str, color: str, clip: Rect) -> None:
        for ch in text:
            code = ord(ch) & 0xFF
            for col in range(5):
                line = self.data[code * 5 + col]
                for row in range(8):
                    if line & (1 << row):
                        canvas.set(x + col, cap_top + row, color, clip)
            x += 6


# ---- The display ----------------------------------------------------------------------

class Canvas:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.pixels: list[list[str | None]] = [[None] * w for _ in range(h)]

    def set(self, x: int, y: int, color: str, clip: Rect) -> None:
        if clip.x <= x < clip.x + clip.w and clip.y <= y < clip.y + clip.h and 0 <= x < self.w and 0 <= y < self.h:
            self.pixels[y][x] = color

    def fill(self, r: Rect, color: str, clip: Rect | None = None) -> None:
        clip = r if clip is None else r.intersect(clip)
        for y in range(clip.y, clip.y + clip.h):
            for x in range(clip.x, clip.x + clip.w):
                self.set(x, y, color, clip)


class Shapes:
    """Lines, circles, rounded rectangles and triangles, clipped. The same algorithms (Adafruit
    GFX's) as the firmware's components/shapes.cpp, so both light the same pixels."""

    def __init__(self, canvas: Canvas, clip: Rect):
        self.canvas = canvas
        self.clip = clip

    def plot(self, x: int, y: int, color: str) -> None:
        self.canvas.set(x, y, color, self.clip)

    def hline(self, x: int, y: int, w: int, color: str) -> None:
        for i in range(max(0, w)):
            self.plot(x + i, y, color)

    def vline(self, x: int, y: int, h: int, color: str) -> None:
        for i in range(max(0, h)):
            self.plot(x, y + i, color)

    def fill_rect(self, x: int, y: int, w: int, h: int, color: str) -> None:
        for yy in range(y, y + max(0, h)):
            self.hline(x, yy, w, color)

    def line(self, x0: int, y0: int, x1: int, y1: int, color: str) -> None:
        steep = abs(y1 - y0) > abs(x1 - x0)
        if steep:
            x0, y0, x1, y1 = y0, x0, y1, x1
        if x0 > x1:
            x0, x1, y0, y1 = x1, x0, y1, y0
        dx, dy = x1 - x0, abs(y1 - y0)
        err = dx // 2
        ystep = 1 if y0 < y1 else -1
        while x0 <= x1:
            if steep:
                self.plot(y0, x0, color)
            else:
                self.plot(x0, y0, color)
            err -= dy
            if err < 0:
                y0 += ystep
                err += dx
            x0 += 1

    def circle(self, x0: int, y0: int, r: int, color: str) -> None:
        f, ddx, ddy, x, y = 1 - r, 1, -2 * r, 0, r
        for px, py in ((x0, y0 + r), (x0, y0 - r), (x0 + r, y0), (x0 - r, y0)):
            self.plot(px, py, color)
        while x < y:
            if f >= 0:
                y -= 1
                ddy += 2
                f += ddy
            x += 1
            ddx += 2
            f += ddx
            for px, py in ((x0 + x, y0 + y), (x0 - x, y0 + y), (x0 + x, y0 - y), (x0 - x, y0 - y),
                           (x0 + y, y0 + x), (x0 - y, y0 + x), (x0 + y, y0 - x), (x0 - y, y0 - x)):
                self.plot(px, py, color)

    def fill_circle(self, x0: int, y0: int, r: int, color: str) -> None:
        self.vline(x0, y0 - r, 2 * r + 1, color)
        self._fill_helper(x0, y0, r, 3, 0, color)

    def _fill_helper(self, x0: int, y0: int, r: int, corners: int, delta: int, color: str) -> None:
        f, ddx, ddy, x, y = 1 - r, 1, -2 * r, 0, r
        px, py = x, y
        delta += 1
        while x < y:
            if f >= 0:
                y -= 1
                ddy += 2
                f += ddy
            x += 1
            ddx += 2
            f += ddx
            if x < y + 1:
                if corners & 1:
                    self.vline(x0 + x, y0 - y, 2 * y + delta, color)
                if corners & 2:
                    self.vline(x0 - x, y0 - y, 2 * y + delta, color)
            if y != py:
                if corners & 1:
                    self.vline(x0 + py, y0 - px, 2 * px + delta, color)
                if corners & 2:
                    self.vline(x0 - py, y0 - px, 2 * px + delta, color)
                py = y
            px = x

    def fill_round_rect(self, x: int, y: int, w: int, h: int, r: int, color: str) -> None:
        r = min(r, min(w, h) // 2)
        self.fill_rect(x + r, y, w - 2 * r, h, color)
        self._fill_helper(x + w - r - 1, y + r, r, 1, h - 2 * r - 1, color)
        self._fill_helper(x + r, y + r, r, 2, h - 2 * r - 1, color)

    def fill_triangle(self, x0: int, y0: int, x1: int, y1: int, x2: int, y2: int, color: str) -> None:
        if y0 > y1:
            x0, y0, x1, y1 = x1, y1, x0, y0
        if y1 > y2:
            x1, y1, x2, y2 = x2, y2, x1, y1
        if y0 > y1:
            x0, y0, x1, y1 = x1, y1, x0, y0
        if y0 == y2:
            a = b = x0
            for x in (x1, x2):
                a, b = min(a, x), max(b, x)
            self.hline(a, y0, b - a + 1, color)
            return
        dx01, dy01, dx02, dy02, dx12, dy12 = x1 - x0, y1 - y0, x2 - x0, y2 - y0, x2 - x1, y2 - y1
        sa = sb = 0
        last = y1 if y1 == y2 else y1 - 1
        y = y0
        while y <= last:
            a, b = x0 + tdiv(sa, dy01), x0 + tdiv(sb, dy02)
            sa += dx01
            sb += dx02
            if a > b:
                a, b = b, a
            self.hline(a, y, b - a + 1, color)
            y += 1
        sa, sb = dx12 * (y - y1), dx02 * (y - y0)
        while y <= y2:
            a, b = x1 + tdiv(sa, dy12), x0 + tdiv(sb, dy02)
            sa += dx12
            sb += dx02
            if a > b:
                a, b = b, a
            self.hline(a, y, b - a + 1, color)
            y += 1


@dataclass
class Moment:
    """What the firmware's Frame carries: the time, and where drawing is allowed."""
    elapsed_ms: int = PREVIEW_ELAPSED_MS
    clip: Rect = field(default_factory=lambda: EVERYWHERE)
    now: int = PREVIEW_NOW
    screen_tz: str = PREVIEW_SCREEN["timezone_posix"]
    clock_24h: bool = PREVIEW_SCREEN["clock_24h"]


@dataclass
class Draw:
    component: str
    area: Rect
    props: dict[str, Any]
    path: str
    moment: Moment = field(default_factory=Moment)


# ---- Evaluating a layout --------------------------------------------------------------

class Evaluator:
    """Walks a layout with real data, the way the generated draw() does, and collects what
    each component is asked to draw."""

    def __init__(self, contract: Contract, repo: Repo, content: dict[str, Any], theme: dict[str, Any],
                 moment: Moment | None = None, settings: dict[str, Any] | None = None):
        self.catalog = repo.catalog
        self.colors = flatten_colors(theme["colors"])
        self.moment = moment or Moment()
        self.data = {
            "content": content,
            "settings": {**{n: s["default"] for n, s in contract.device_settings.items()}, **(settings or {})},
            "screen": {"clock_24h": self.moment.clock_24h, "timezone_posix": self.moment.screen_tz},
        }
        self.draws: list[Draw] = []

    def lookup(self, ref: str, item: Any = None) -> Any:
        m = re.fullmatch(r"([a-z_]+)(.*)", ref.strip())
        root, rest = m.group(1), m.group(2)
        value: Any = item if root == "item" else self.data.get(root)
        for fname, key in SEGMENT.findall(rest):
            if key:
                k = self.lookup(key, item)
                value = value.get(k) if isinstance(value, dict) else None
            elif fname == "count" and isinstance(value, list):
                value = len(value)     # how many a list holds, as layout.py compiles it
            else:
                value = value.get(fname) if isinstance(value, dict) else None
        return value

    def holds(self, value: Any, item: Any) -> bool:
        return all(self.holds_one(str(t), item) for t in (value if isinstance(value, list) else [value]))

    def holds_one(self, text: str, item: Any) -> bool:
        m = re.match(r"^\s*(\S+?)\s*(?:(==|!=|>=|<=|>|<)\s*(\S+))?\s*$", text)
        ref, op, other = m.groups()
        value = self.lookup(ref, item)
        if op is None:
            if isinstance(value, bool):
                return value
            if isinstance(value, (str, list, dict)):
                return len(value) > 0
            return value is not None
        if re.fullmatch(REF, other):
            rhs = self.lookup(other, item)
        elif re.fullmatch(r"-?\d+", other):
            rhs = int(other)
        elif other in ("true", "false"):
            rhs = other == "true"
        else:
            rhs = other
        if value is None or rhs is None:
            return False      # as in C++: a null number compares false
        if op in ("==", "!="):
            return (value == rhs) == (op == "==")
        return {">=": value >= rhs, "<=": value <= rhs, ">": value > rhs, "<": value < rhs}[op]

    def node(self, node: dict[str, Any], rect: Rect, path: str, item: Any = None,
             moment: Moment | None = None) -> bool:
        """Draws node if its conditions hold; returns whether they did."""
        moment = moment or self.moment
        if "when" in node and not self.holds(node["when"], item):
            return False
        if "unless" in node and any(self.holds_one(str(t), item) for t in
                                    (node["unless"] if isinstance(node["unless"], list) else [node["unless"]])):
            return False
        rect = rect.inset(*parse_padding(node.get("padding", 0)))
        kind = next(k for k in node if k not in PLACEMENT)
        if kind == "stack":
            for i, child in enumerate(node[kind]):
                self.node(child, rect, f"{path}.stack[{i}]", item, moment)
        elif kind == "choose":
            for i, child in enumerate(node[kind]):
                if self.node(child, rect, f"{path}.choose[{i}]", item, moment):
                    break
        elif kind in ("row", "column"):
            children = node[kind]
            sizes = [parse_size(c.get("size", "fill")) for c in children]
            for i, (child, r) in enumerate(zip(children, split(rect, kind == "row", int(node.get("gap", 0)), sizes))):
                self.node(child, r, f"{path}.{kind}[{i}]", item, moment)
        elif kind == "repeat":
            spec = node["repeat"]
            items = self.lookup(spec["items"][1:]) or []
            n = min(len(items), int(spec.get("max", len(items))))
            for i in range(n):
                r = cell(rect, i, n, int(spec.get("columns", 0)), spec.get("direction", "row") == "row",
                         int(node.get("gap", 0)))
                self.node(spec["each"], r, f"{path}.repeat[{i}]", items[i], moment)
        elif kind == "sequence":
            self.sequence(node["sequence"], rect, f"{path}.sequence", moment)
        else:
            self.draws.append(Draw(kind, rect, self.props(kind, node[kind], item), f"{path}.{kind}", moment))
        return True

    def sequence(self, spec: dict[str, Any], rect: Rect, path: str, moment: Moment) -> None:
        items = self.lookup(spec["items"][1:]) or []
        if not items:
            return

        def duration(i: int) -> int:
            d = spec["duration_s"]
            seconds = self.lookup(d[1:], items[i]) if isinstance(d, str) else d
            return seconds * 1000 if seconds and seconds > 0 else 1000

        step = sequence_step(len(items), moment.elapsed_ms, bool(spec.get("loop")), duration)
        tms = spec.get("transition_ms", 0)
        tms = self.lookup(tms[1:]) if isinstance(tms, str) else tms
        if spec.get("transition") == "slide_up" and step.has_previous and step.elapsed_ms < tms:
            off = rect.h * step.elapsed_ms // tms
            clip = moment.clip.intersect(rect)
            old = Moment(step.previous_elapsed_ms, clip, moment.now, moment.screen_tz, moment.clock_24h)
            new = Moment(step.elapsed_ms, clip, moment.now, moment.screen_tz, moment.clock_24h)
            self.node(spec["each"], Rect(rect.x, rect.y - off, rect.w, rect.h), f"{path}[{step.previous}]",
                      items[step.previous], old)
            self.node(spec["each"], Rect(rect.x, rect.y + rect.h - off, rect.w, rect.h), f"{path}[{step.index}]",
                      items[step.index], new)
        else:
            m = Moment(step.elapsed_ms, moment.clip, moment.now, moment.screen_tz, moment.clock_24h)
            self.node(spec["each"], rect, f"{path}[{step.index}]", items[step.index], m)

    def format(self, text: str, item: Any) -> str:
        def one(m: re.Match) -> str:
            if m.group(0) in ("{{", "}}"):
                return m.group(0)[0]
            value = self.lookup(m.group(1), item)
            if value is None:
                return "--"
            if m.group(2):
                return f"{f32(float(value)):{m.group(2)}}"
            if isinstance(value, float):
                return f"{f32(value):.0f}"
            return str(value)
        return PLACEHOLDER.sub(one, text)

    def props(self, name: str, given: dict[str, Any], item: Any) -> dict[str, Any]:
        out = {}
        for input_name, spec in self.catalog["components"][name]["inputs"].items():
            if input_name in given:
                value = given[input_name]
                if isinstance(value, str) and value.startswith("$$"):
                    value = value[1:]
                elif isinstance(value, str) and value.startswith("$theme."):
                    value = self.colors[value[len("$theme."):]]
                elif isinstance(value, str) and value.startswith("$"):
                    value = self.lookup(value[1:], item)
                    if spec["type"] == "enum" and value not in spec["values"]:
                        value = spec.get("fallback", value)
                elif isinstance(value, str) and spec["type"] == "string" and PLACEHOLDER.search(value):
                    value = self.format(value, item)
            elif "theme" in spec:
                value = self.colors[spec["theme"]]
            else:
                value = spec.get("default", spec.get("fallback"))
            out[input_name] = value
        return out


@dataclass
class Step:
    index: int = 0
    elapsed_ms: int = 0
    has_previous: bool = False
    previous: int = 0
    previous_elapsed_ms: int = 0


def sequence_step(n: int, elapsed_ms: int, loop: bool, duration) -> Step:
    """Mirrors mt::sequence_step()."""
    out = Step()
    total = sum(duration(i) for i in range(n))
    t = elapsed_ms
    wrapped = loop and total > 0 and t >= total
    if loop and total > 0:
        t %= total
    start = 0
    for i in range(n):
        d = duration(i)
        if t < start + d or i + 1 == n:
            out.index, out.elapsed_ms = i, t - start
            break
        start += d
    if out.index > 0:
        out.has_previous, out.previous = True, out.index - 1
    elif wrapped and n > 1:
        out.has_previous, out.previous = True, n - 1
    if out.has_previous:
        out.previous_elapsed_ms = duration(out.previous) + out.elapsed_ms
    return out


# ---- Time --------------------------------------------------------------------------

def local_time(now: int, tz: str | None, utc_offset_s: int) -> time.struct_time | None:
    """The wall clock for a POSIX TZ string (or a fixed offset), as the firmware's
    localtime_r() gives it. None until the clock is set."""
    if now <= 0:
        return None
    if not tz:
        return time.gmtime(now + utc_offset_s)
    saved = os.environ.get("TZ")
    os.environ["TZ"] = tz
    time.tzset()
    try:
        return time.localtime(now)
    finally:
        if saved is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = saved
        time.tzset()


# ---- Reference drawings of each component ----------------------------------------------

class Painter:
    """Draws components following the rules in components.yaml (Fitting text and each
    component's note)."""

    LINE_GAP = 2

    def __init__(self, fonts: dict[str, GfxFont | BuiltinFont], canvas: Canvas, roles: list[str],
                 theme: dict[str, Any] | None = None, assets: dict[str, tuple[int, int, list[int]]] | None = None):
        self.fonts = fonts
        self.canvas = canvas
        self.roles = roles            # small to large, as in components.yaml
        self.theme = theme or {}
        self.assets = assets or {}    # hash -> (width, height, RGB565 pixels)

    def paint(self, d: Draw) -> None:
        getattr(self, d.component.replace(".", "_"))(d.area, d.props, d.moment)

    def candidates(self, font: str, min_font: str | None) -> list[str]:
        """From font down to min_font (just font without one)."""
        if min_font is None or self.roles.index(min_font) >= self.roles.index(font):
            return [font]
        return list(reversed(self.roles[self.roles.index(min_font):self.roles.index(font) + 1]))

    @staticmethod
    def fits_height(font, h: int) -> bool:
        return font.cap_height + font.descent <= h

    @staticmethod
    def line_top(area: Rect, font) -> int:
        top = area.y + (area.h - font.cap_height) // 2
        return max(area.y, min(top, area.y + area.h - font.cap_height - font.descent))

    @staticmethod
    def aligned(area: Rect, width: int, align: str) -> int:
        if align == "center":
            return area.x + (area.w - width) // 2
        if align == "right":
            return area.x + area.w - width
        return area.x

    def line(self, area: Rect, text: str, font, color: str, align: str, clip: Rect,
             x_override: int | None = None) -> None:
        """One line, its capitals centered vertically in area, moved up if needed so the
        descent stays inside."""
        x = x_override if x_override is not None else self.aligned(area, font.width(text), align)
        font.draw(self.canvas, x, self.line_top(area, font), text, color, clip)

    # Text

    def text_label(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        text = (p["text"] or "").upper() if p.get("upper") else (p["text"] or "")
        roles = self.candidates(p["font"], p.get("min_font"))
        role = next((r for r in roles if self.fits_height(self.fonts[r], area.h)
                     and self.fonts[r].width(text) <= area.w), roles[-1])
        self.line(area, text, self.fonts[role], p["color"], p["align"], area.intersect(f.clip))

    def text_scroll(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        text = p["text"] or ""
        clip = area.intersect(f.clip)
        roles = self.candidates(p["font"], p.get("min_font"))
        tall_enough = [r for r in roles if self.fits_height(self.fonts[r], area.h)] or [roles[-1]]
        if p["mode"] == "overflow":
            still = next((r for r in tall_enough if self.fonts[r].width(text) <= area.w), None)
            if still:
                self.line(area, text, self.fonts[still], p["color"], p["align"], clip)
                return
        # Scrolling: the text starts just off the right edge and moves left speed_px_s
        # pixels a second; once its end has passed the left edge, it starts again.
        font = self.fonts[tall_enough[0]]
        offset = f.elapsed_ms * p["speed_px_s"] // 1000
        cycle = area.w + font.width(text)
        x = area.x + area.w - (offset % cycle if cycle > 0 else 0)
        self.line(area, text, font, p["color"], "left", clip, x_override=x)

    def text_wrap(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        text = p["text"] or ""
        roles = self.candidates(p["font"], p["min_font"])
        fits = False
        for role in roles:
            font = self.fonts[role]
            lines = wrap(text, font, area.w)
            height = len(lines) * (font.cap_height + font.descent) + (len(lines) - 1) * self.LINE_GAP
            fits = (len(lines) <= p["max_lines"] and height <= area.h
                    and all(font.width(line) <= area.w for line in lines))
            if fits:
                break
        pitch = font.cap_height + font.descent + self.LINE_GAP
        top = area.y + (area.h - height) // 2 if fits else area.y
        clip = area.intersect(f.clip)
        for i, line in enumerate(lines):
            row = Rect(area.x, top + i * pitch, area.w, font.cap_height + font.descent)
            self.line(row, line, font, p["color"], p["align"], clip)

    def text_scroll_up(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        text = p["text"] or ""
        roles = self.candidates(p["font"], p["min_font"])
        fits = False
        for role in roles:
            font = self.fonts[role]
            lines = wrap(text, font, area.w)
            height = len(lines) * (font.cap_height + font.descent) + (len(lines) - 1) * self.LINE_GAP
            fits = height <= area.h and all(font.width(line) <= area.w for line in lines)
            if fits:
                break
        pitch = font.cap_height + font.descent + self.LINE_GAP
        if fits:
            top = area.y + (area.h - height) // 2
        else:
            # From the top: wait, then move up until the last line reaches the bottom.
            moved = max(0, f.elapsed_ms - p["hold_ms"]) * p["speed_px_s"] // 1000
            top = area.y - min(moved, max(0, height - area.h))
        clip = area.intersect(f.clip)
        for i, line in enumerate(lines):
            row = Rect(area.x, top + i * pitch, area.w, font.cap_height + font.descent)
            self.line(row, line, font, p["color"], p["align"], clip)

    def text_pair(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        font = self.fonts[p["font"]]
        label, value = p["label"] or "", p["value"] or ""
        lw = font.width(label)
        x = self.aligned(area, lw + p["gap"] + font.width(value), p["align"])
        top = self.line_top(area, font)
        clip = area.intersect(f.clip)
        font.draw(self.canvas, x, top, label, p["label_color"], clip)
        font.draw(self.canvas, x + lw + p["gap"], top, value, p["color"], clip)

    def text_relative_time(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        if p["at"] is None or f.now <= 0:
            return
        text = relative_time(f.now - p["at"])
        font = self.fonts[p["font"]]
        self.line(area, text, font, p["color"], p["align"], area.intersect(f.clip))

    # Numbers

    def temperature(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        has = p["value"] is not None
        text = str(p["value"]) if has else "--"
        label = p.get("label") or ""
        roles = self.candidates(p["font"], p.get("min_font"))

        def width(font) -> int:
            return (font.width(label) + p["gap"] if label else 0) + font.width(text) + (degree_width(font) if has else 0)

        role = next((r for r in roles if self.fits_height(self.fonts[r], area.h)
                     and width(self.fonts[r]) <= area.w), roles[-1])
        font = self.fonts[role]
        x = self.aligned(area, width(font), p["align"])
        top = self.line_top(area, font)
        clip = area.intersect(f.clip)
        if label:
            font.draw(self.canvas, x, top, label, p["label_color"], clip)
            x += font.width(label) + p["gap"]
        color = p["color"]
        if has and p["colored"]:
            color = temperature_color(self.theme, p["value"], p["unit"] == "C")
        font.draw(self.canvas, x, top, text, color, clip)
        if has:
            self.degree_mark(font, x + font.width(text), top, color, clip)

    def degree_mark(self, font, x: int, top: int, color: str, clip: Rect) -> None:
        s = Shapes(self.canvas, clip)
        if font.cap_height < 9:
            for dx, dy in ((1, 0), (0, 1), (2, 1), (1, 2)):
                s.plot(x + dx, top + dy, color)
        else:
            r = 3 if font.cap_height >= 20 else 2
            s.circle(x + r + 1, top + r + 1, r, color)
            if r == 3:
                s.circle(x + r + 1, top + r + 1, r - 1, color)

    def temperature_high_low(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        font = self.fonts[p["font"]]
        high, low = p["high"], p["low"]
        high_color = p["color"]
        if high is not None and p["colored"]:
            high_color = temperature_color(self.theme, high, p["unit"] == "C")
        parts = [(high, high_color), (low, p["low_color"])]

        def width(marks: bool) -> int:
            return p["gap"] + sum(font.width("--" if v is None else str(v))
                                  + (degree_width(font) if marks and v is not None else 0) for v, _ in parts)

        marks = width(True) <= area.w
        x = self.aligned(area, width(marks), p["align"])
        top = self.line_top(area, font)
        clip = area.intersect(f.clip)
        for v, color in parts:
            text = "--" if v is None else str(v)
            font.draw(self.canvas, x, top, text, color, clip)
            x += font.width(text)
            if marks and v is not None:
                self.degree_mark(font, x, top, color, clip)
                x += degree_width(font)
            x += p["gap"]

    def weather_precip(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        font = self.fonts[p["font"]]
        text = f"{p['chance']}%"
        x = self.aligned(area, 5 + 2 + font.width(text), p["align"])
        top = self.line_top(area, font)
        clip = area.intersect(f.clip)
        s = Shapes(self.canvas, clip)
        drop_top = top + (font.cap_height - 7) // 2
        for i, w in enumerate((1, 1, 3, 3, 5, 5, 3)):
            s.hline(x + (5 - w) // 2, drop_top + i, w, p["drop_color"])
        font.draw(self.canvas, x + 5 + 2, top, text, p["color"], clip)

    # Clocks

    def clock_digital(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        tm = local_time(f.now, p["tz"], p["utc_offset_s"])
        ampm = ""
        if tm is None:
            text = "--:--"
        else:
            if p["h24"]:
                text = f"{tm.tm_hour:02d}:{tm.tm_min:02d}"
            else:
                text = f"{tm.tm_hour % 12 or 12}:{tm.tm_min:02d}"
                if p["ampm"]:
                    ampm = "AM" if tm.tm_hour < 12 else "PM"
            if p["seconds"]:
                text += f":{tm.tm_sec:02d}"
        tiny = self.fonts[self.roles[0]]
        roles = self.candidates(p["font"], p.get("min_font"))

        def width(role: str, time_text: str = text, ampm_text: str = ampm) -> int:
            gap = 0 if self.fonts[role].builtin else 1
            return self.fonts[role].width(time_text) + (gap + tiny.width(ampm_text) if ampm_text else 0)

        widest = ("00:00:00" if p["seconds"] else "00:00", "AM" if p["ampm"] and not p["h24"] else "")
        role = next((r for r in roles if self.fits_height(self.fonts[r], area.h) and width(r, *widest) <= area.w), roles[-1])
        font = self.fonts[role]
        x = self.aligned(area, width(role), p["align"])
        top = self.line_top(area, font)
        clip = area.intersect(f.clip)
        font.draw(self.canvas, x, top, text, p["color"], clip)
        if ampm:
            tiny.draw(self.canvas, x + font.width(text) + (0 if font.builtin else 1), top, ampm,
                      p.get("ampm_color") or p["color"], clip)

    def clock_analog(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        s = Shapes(self.canvas, area.intersect(f.clip))
        r = (min(area.w, area.h) - 1) // 2
        cx, cy = area.x + (area.w - 1) // 2, area.y + (area.h - 1) // 2
        s.fill_circle(cx, cy, r, p["face_color"])
        s.circle(cx, cy, r, p["rim_color"])
        for i in range(12):
            a = i * 64 // 3
            inner = r - 3 if i % 3 == 0 else r - 2
            s.line(cx + rdiv(inner * isin(a), 1024), cy - rdiv(inner * icos(a), 1024),
                   cx + rdiv((r - 1) * isin(a), 1024), cy - rdiv((r - 1) * icos(a), 1024), p["tick_color"])
        tm = local_time(f.now, p["tz"], p["utc_offset_s"])
        if tm is None:
            return

        def hand(length: int, a: int, color: str, before: int, after: int) -> None:
            dx, dy = rdiv(length * isin(a), 1024), -rdiv(length * icos(a), 1024)
            steep = abs(dy) > abs(dx)
            for i in range(-before, after + 1):
                x, y = cx + (i if steep else 0), cy + (0 if steep else i)
                s.line(x, y, x + dx, y + dy, color)

        big = 1 if r >= 16 else 0
        hand(r * 8 // 10, (tm.tm_min * 60 + tm.tm_sec) * 256 // 3600, p["minute_color"], 0, big)
        hand(r * 5 // 10, ((tm.tm_hour % 12) * 60 + tm.tm_min) * 256 // 720, p["hour_color"], big, 1)
        if p["second_hand"]:
            hand(r * 9 // 10, tm.tm_sec * 256 // 60, p["second_color"], 0, 0)
        s.fill_circle(cx, cy, 1 + big, p["hour_color"])

    # Pictures

    def weather_icon(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        WeatherIcon(Shapes(self.canvas, area.intersect(f.clip)), area,
                    f.elapsed_ms if p["animate"] else 0).draw(p["condition"], p["is_day"])

    def image_asset(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        asset = p["asset"]
        if not asset or asset["hash"] not in self.assets:
            return
        w, h, pixels = self.assets[asset["hash"]]
        x0, y0 = area.x + (area.w - w) // 2, area.y + (area.h - h) // 2
        clip = area.intersect(f.clip)
        for y in range(h):
            for x in range(w):
                v = pixels[y * w + x]
                if v:
                    self.canvas.set(x0 + x, y0 + y, color565(v), clip)

    def status_dot(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        color = {"up": p["up_color"], "down": p["down_color"]}.get(p["status"], p["unknown_color"])
        r = (min(area.w, area.h) - 1) // 2
        Shapes(self.canvas, area.intersect(f.clip)).fill_circle(
            area.x + (area.w - 1) // 2, area.y + (area.h - 1) // 2, r, color)

    # Bars

    def bar_color(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        self.canvas.fill(area, p["color"], f.clip)

    def bar_timer(self, area: Rect, p: dict[str, Any], f: Moment) -> None:
        duration = max(1, p["duration_s"]) * 1000
        filled = area.w * min(f.elapsed_ms, duration) // duration
        self.canvas.fill(Rect(area.x, area.y, filled, area.h), p["color"], f.clip)
        self.canvas.fill(Rect(area.x + filled, area.y, area.w - filled, area.h), p["track_color"], f.clip)


def degree_width(font) -> int:
    if font.cap_height < 9:
        return 3
    return 2 * (3 if font.cap_height >= 20 else 2) + 2


def relative_time(seconds: int) -> str:
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def temperature_color(theme: dict[str, Any], value: int, celsius: bool) -> str:
    """Mirrors mt::temperature_color() (integer maths, in thousandths of a degree)."""
    scale = theme["scales"]["temperature"]
    if scale["unit"] == "C":
        v = value * 1000 if celsius else tdiv((value - 32) * 5000, 9)
    else:
        v = tdiv(value * 9000, 5) + 32000 if celsius else value * 1000
    stops = [(at * 1000, int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)) for at, c in scale["stops"]]
    if v <= stops[0][0]:
        return hex_color(*stops[0][1:])
    for (a0, *c0), (a1, *c1) in zip(stops, stops[1:]):
        if v <= a1:
            return hex_color(*(c0[k] + tdiv((c1[k] - c0[k]) * (v - a0), a1 - a0) for k in range(3)))
    return hex_color(*stops[-1][1:])


# Weather icons: drawn in a 64-unit square with these colors, as in weather_arduino.
SKY = {"clear": "clear", "mostly_clear": "partly", "partly_cloudy": "partly", "cloudy": "overcast",
       "fog": "fog", "drizzle": "rain", "rain": "rain", "heavy_rain": "rain", "freezing_rain": "rain",
       "thunderstorm": "thunder", "snow": "snow", "heavy_snow": "snow"}
STARS = [(50, 10, 1), (8, 12, 0), (56, 30, 0), (44, 50, 1), (12, 52, 0), (30, 6, 0), (58, 46, 0), (4, 36, 0)]
ICON = {
    "ray": (255, 150, 0), "sun": (255, 190, 0), "sun_core": (255, 225, 80), "moon": (255, 240, 190),
    "star": (255, 255, 220), "white": (235, 240, 255), "white_shade": (140, 150, 175),
    "grey": (150, 155, 170), "grey_shade": (80, 85, 100), "storm": (95, 95, 115), "storm_shade": (50, 50, 65),
    "fog": (170, 175, 185), "drop": (90, 170, 255), "bolt": (255, 230, 60), "flake": (240, 245, 255),
    "flake_dim": (120, 130, 150),
}


class WeatherIcon:
    """Mirrors components/weather_icon.cpp."""

    def __init__(self, shapes: Shapes, area: Rect, t: int):
        self.s = shapes
        self.size = min(area.w, area.h)
        self.ox = area.x + (area.w - self.size) // 2
        self.oy = area.y + (area.h - self.size) // 2
        self.t = t

    def X(self, v: int) -> int:
        return self.ox + v * self.size // 64

    def Y(self, v: int) -> int:
        return self.oy + v * self.size // 64

    def R(self, v: int) -> int:
        return max(1, v * self.size // 64)

    @staticmethod
    def c(name: str, k: int = 1024) -> str:
        r, g, b = ICON[name]
        return hex_color(r * k // 1024, g * k // 1024, b * k // 1024)

    def circle(self, cx: int, cy: int, r: int, color: str) -> None:
        self.s.fill_circle(self.X(cx), self.Y(cy), self.R(r), color)

    def round_rect(self, x: int, y: int, w: int, h: int, r: int, color: str) -> None:
        x0, y0 = self.X(x), self.Y(y)
        self.s.fill_round_rect(x0, y0, max(1, self.X(x + w) - x0), max(1, self.Y(y + h) - y0), self.R(r), color)

    def sun(self, cx: int, cy: int, r: int) -> None:
        t = self.t
        spin = t * 14 // 1000
        for i in range(12):
            a = spin + i * 64 // 3
            length = r + 6 + rdiv(2 * isin(t * 81 // 1000 + i * 41), 1024)
            self.s.line(self.X(cx + rdiv((r + 3) * icos(a), 1024)), self.Y(cy + rdiv((r + 3) * isin(a), 1024)),
                        self.X(cx + rdiv(length * icos(a), 1024)), self.Y(cy + rdiv(length * isin(a), 1024)),
                        self.c("ray"))
        self.circle(cx, cy, r, self.c("sun"))
        self.circle(cx - r // 4, cy - r // 4, r * 2 // 3, self.c("sun_core"))

    def moon(self, cx: int, cy: int, r: int) -> None:
        self.circle(cx, cy, r, self.c("moon"))
        self.circle(cx + r // 2 + 1, cy - r // 3, r - 1, BLACK)   # bite out a crescent

    def stars(self) -> None:
        for i, (x, y, big) in enumerate(STARS):
            k = 358 + 666 * (1024 + isin(self.t * (53 + 15 * i) // 1000 + i * 86)) // 2048
            px, py = self.X(x), self.Y(y)
            self.s.plot(px, py, self.c("star", k))
            if big:
                dim = self.c("star", k * 4 // 10)
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    self.s.plot(px + dx, py + dy, dim)

    def cloud(self, cx: int, cy: int, body: str, shade: str) -> None:
        self.round_rect(cx - 16, cy + 1, 34, 10, 5, shade)
        self.circle(cx - 8, cy + 3, 7, shade)
        self.circle(cx + 2, cy - 2, 10, shade)
        self.circle(cx + 11, cy + 3, 7, shade)
        self.round_rect(cx - 16, cy, 32, 9, 4, body)
        self.circle(cx - 8, cy + 2, 6, body)
        self.circle(cx + 1, cy - 3, 9, body)
        self.circle(cx + 10, cy + 2, 6, body)

    def draw(self, condition: str, day: bool) -> None:
        t = self.t
        sky = SKY.get(condition, "overcast")
        drift = rdiv(5 * isin(t * 24 // 1000), 2048)
        white, white_shade = self.c("white"), self.c("white_shade")
        grey, grey_shade = self.c("grey"), self.c("grey_shade")
        if sky == "clear":
            if day:
                self.sun(32, 32, 12)
            else:
                self.stars()
                self.moon(30, 32, 15)
        elif sky == "partly":
            if day:
                self.sun(24, 22, 9)
            else:
                self.stars()
                self.moon(23, 22, 11)
            self.cloud(34 + drift, 40, white, white_shade)
        elif sky == "overcast":
            self.cloud(24 - drift, 24, grey, grey_shade)
            self.cloud(36 + drift, 38, white, white_shade)
        elif sky == "fog":
            self.cloud(32 + drift, 22, grey, grey_shade)
            for i in range(3):
                y = 40 + i * 6
                x = 8 - (t * 6 // 1000 + i * 5) % 10
                while x < 58:
                    x0, x1 = max(8, x), min(max(x + 7, 8), 56)
                    self.s.hline(self.X(x0), self.Y(y), self.X(x1) - self.X(x0), self.c("fog"))
                    x += 10
        elif sky in ("rain", "thunder"):
            for i in range(6):
                x = 16 + i * 6
                y = 36 + (t * 30 // 1000 + i * 7) % 22
                self.s.line(self.X(x), self.Y(y), self.X(x - 1), self.Y(y + 3), self.c("drop"))
            if sky == "thunder":
                phase = t % 3000
                if phase < 120 or 220 < phase < 300:
                    bolt = self.c("bolt")
                    self.s.fill_triangle(self.X(34), self.Y(30), self.X(26), self.Y(46), self.X(33), self.Y(44), bolt)
                    self.s.fill_triangle(self.X(33), self.Y(42), self.X(40), self.Y(42), self.X(29), self.Y(60), bolt)
                self.cloud(32 + drift, 24, self.c("storm"), self.c("storm_shade"))
            else:
                self.cloud(32 + drift, 24, grey, grey_shade)
        else:  # snow
            for i in range(7):
                fall = (t * 9 + i * 4700) // 1000 % 24
                x = 13 + i * 6 + rdiv(3 * isin(t * 61 // 1000 + i * 41), 2048)
                px, py = self.X(x), self.Y(36 + fall)
                self.s.plot(px, py, self.c("flake"))
                if i % 2 == 0:
                    self.s.plot(px - 1, py, self.c("flake_dim"))
                    self.s.plot(px + 1, py, self.c("flake_dim"))
            self.cloud(32 + drift, 24, white, white_shade)


def wrap(text: str, font, width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and font.width(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    return lines + ([current] if current else [])


# ---- PNG -------------------------------------------------------------------------------

FINGERPRINT_KEY = "marquee-preview"
PANEL = 64          # each panel is 64 x 64, scanned 1/32: rows 32 apart light together


def fingerprint(canvas: Canvas, draws: list[Draw], title: str) -> str:
    """A hash of what the preview shows: every lit LED and its color, and every region with
    its component and inputs. Stored in the PNG, so a check can tell whether the picture
    still matches the layouts without comparing image bytes (which differ between Pillow
    and zlib versions)."""
    import hashlib
    import json

    shown = {
        "title": title,
        "leds": [[y, x, c] for y, row in enumerate(canvas.pixels) for x, c in enumerate(row) if c],
        "regions": [[d.path, d.component, [d.area.x, d.area.y, d.area.w, d.area.h], d.props] for d in draws],
    }
    return hashlib.sha256(json.dumps(shown, sort_keys=True, default=str).encode()).hexdigest()


def stored_fingerprint(path: Path) -> str | None:
    from PIL import Image

    with Image.open(path) as img:
        return img.text.get(FINGERPRINT_KEY) if hasattr(img, "text") else None


def render_png(canvas: Canvas, draws: list[Draw], title: str, out: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont
    from PIL.PngImagePlugin import PngInfo

    pitch = 4                       # image pixels per LED
    margin = 24
    w, h = canvas.w * pitch, canvas.h * pitch
    title_h = 34
    gap = 28
    heading = ImageFont.load_default(size=16)
    label = ImageFont.load_default(size=13)
    small = ImageFont.load_default(size=11)
    line_h = 18
    legend_h = 10 + line_h * len(draws) + 18
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    width = max(w + 2 * margin, int(probe.textlength(title, font=heading)) + 2 * margin, 420)
    img = Image.new("RGB", (width, title_h + h * 2 + gap + 2 * margin + legend_h), "#16181d")
    g = ImageDraw.Draw(img)

    g.text((margin, margin - 6), title, fill="#e6e8ee", font=heading)

    # The LEDs.
    top = margin + title_h
    g.rectangle([margin - 4, top - 4, margin + w + 3, top + h + 3], fill="#050505")
    for y in range(canvas.h):
        for x in range(canvas.w):
            color = canvas.pixels[y][x] or "#1b1b1f"
            if color == BLACK:
                color = "#1b1b1f"     # drawn black: an LED that's off
            cx, cy = margin + x * pitch, top + y * pitch
            g.ellipse([cx + 0.4, cy + 0.4, cx + pitch - 0.8, cy + pitch - 0.8], fill=color)

    # The regions, over the panel seams and each panel's row 32.
    top2 = top + h + gap
    g.rectangle([margin, top2, margin + w - 1, top2 + h - 1], fill="#0b0c0f")
    for px in range(PANEL, canvas.w, PANEL):
        x = margin + px * pitch
        for y in range(top2, top2 + h, 8):
            g.line([x, y, x, y + 3], fill="#3a3f4b")
    for py in range(PANEL // 2, canvas.h, PANEL // 2):
        y = top2 + py * pitch
        for x in range(margin, margin + w, 8):
            g.line([x, y, x + 3, y], fill="#3a3f4b")
    palette = ["#5ac8fa", "#ffaa28", "#3cdc6e", "#ff6b8b", "#aa96ff", "#f0be50"]
    for i, d in enumerate(draws):
        c = palette[i % len(palette)]
        r = d.area.intersect(d.moment.clip).intersect(Rect(0, 0, canvas.w, canvas.h))
        if r.w <= 0 or r.h <= 0:
            continue
        x0, y0 = margin + r.x * pitch, top2 + r.y * pitch
        x1, y1 = x0 + r.w * pitch - 1, y0 + r.h * pitch - 1
        g.rectangle([x0 + 1, y0 + 1, max(x0 + 1, x1 - 1), max(y0 + 1, y1 - 1)], outline=c, width=2)
        # Name the region inside its box when there's room; the legend lists every region.
        if r.h * pitch >= 22 and r.w * pitch > g.textlength(d.component, font=label) + 12:
            g.text((x0 + 6, y0 + 5), d.component, fill=c, font=label)

    # The legend.
    y = top2 + h + 10
    for i, d in enumerate(draws):
        c = palette[i % len(palette)]
        r = d.area
        g.rectangle([margin, y + 4, margin + 9, y + 13], fill=c)
        g.text((margin + 16, y + 1), f"{d.component}   {r.w} x {r.h} at {r.x}, {r.y}", fill=c, font=label)
        y += line_h
    g.text((margin, y + 2), "dotted: panel seams (every 64 px) and each panel's row 32", fill="#6e7387", font=small)

    info = PngInfo()
    info.add_text(FINGERPRINT_KEY, fingerprint(canvas, draws, title))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, pnginfo=info)


def load_fonts(theme: dict[str, Any], gfx_dir: Path) -> dict[str, GfxFont | BuiltinFont]:
    fonts: dict[str, GfxFont | BuiltinFont] = {}
    for role, name in theme["fonts"].items():
        fonts[role] = BuiltinFont(gfx_dir / "glcdfont.c") if name is None else GfxFont(gfx_dir / "Fonts" / f"{name}.h")
    return fonts


def example_assets(contract: Contract, content: Any) -> dict[str, tuple[int, int, list[int]]]:
    """The bitmaps an example refers to, from examples/assets/<hash>.rgb565le."""
    found: dict[str, tuple[int, int, list[int]]] = {}

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            if v.get("format") == "rgb565le" and "hash" in v:
                path = contract.path.parent / "examples" / "assets" / f"{v['hash']}.rgb565le"
                if path.is_file():
                    data = path.read_bytes()
                    w, h = v["width"], v["height"]
                    if len(data) != w * h * 2:
                        raise ValueError(f"{path}: {len(data)} bytes, but {w} x {h} needs {w * h * 2}")
                    found[v["hash"]] = (w, h, list(struct.unpack(f"<{w * h}H", data)))
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(content)
    return found


@dataclass
class Preview:
    path: Path
    canvas: Canvas
    draws: list[Draw]
    title: str
    ref: str
    example: str
    content: dict[str, Any]
    theme: str
    assets: dict[str, tuple[int, int, list[int]]] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.canvas, self.draws, self.title)

    @property
    def json_path(self) -> Path:
        return self.path.with_suffix(".json")

    def leds_json(self) -> str:
        """The lit LEDs as rows of letters (each a color in `colors`, "." for off), with
        everything needed to draw them again: for the firmware's test, which draws the
        same thing with its own components and compares."""
        import json

        colors = sorted({c for row in self.canvas.pixels for c in row if c})
        letters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&()*+,-/:;<=>?@[]^_{|}~"
        if len(colors) > len(letters):
            raise ValueError(f"{self.path.name}: more than {len(letters)} colors")
        letter = {c: letters[i] for i, c in enumerate(colors)}
        doc = {
            "template": self.ref,
            "example": self.example,
            "size": [self.canvas.w, self.canvas.h],
            "theme": self.theme,
            "elapsed_ms": PREVIEW_ELAPSED_MS,
            "now": PREVIEW_NOW,
            "screen": PREVIEW_SCREEN,
            "content": self.content,
            "settings": self.settings,
            "assets": {h: {"width": w, "height": hh,
                           "rgb565le": base64.b64encode(struct.pack(f"<{w * hh}H", *px)).decode()}
                       for h, (w, hh, px) in sorted(self.assets.items())},
            "colors": {letter[c]: c for c in colors},
            "rows": ["".join(letter[c] if c else "." for c in row) for row in self.canvas.pixels],
        }
        return json.dumps(doc, indent=2) + "\n"


def previews(repo: Repo, out: Path, theme_name: str = "default", gfx_dir: Path | None = None,
             sizes: list[tuple[int, int]] | None = None) -> list[Preview]:
    """Every layout, with every example, at every display size (displays.yaml, or sizes)."""
    gfx_dir = gfx_dir or ARDUINO_GFX
    if not (gfx_dir / "glcdfont.c").exists():
        raise FileNotFoundError(f"Adafruit GFX library not found at {gfx_dir} (set ADAFRUIT_GFX_DIR or --gfx)")
    theme = repo.themes[theme_name]
    fonts = load_fonts(theme, gfx_dir)
    found = []
    for w, h in sizes or repo.display_sizes:
        for contract in repo.contracts:
            if contract.layout is None:
                continue
            for example, content in contract.examples.items():
                settings = contract.example_settings.get(example, {})
                evaluator = Evaluator(contract, repo, content, theme, settings=settings)
                label, root = select(contract.layout, w, h)
                evaluator.node(root, Rect(0, 0, w, h), label)
                canvas = Canvas(w, h)
                assets = example_assets(contract, content)
                painter = Painter(fonts, canvas, repo.catalog["fonts"], theme, assets)
                for d in evaluator.draws:
                    painter.paint(d)
                title = f"{contract.ref}  /  {example}.json  /  {w} x {h}  /  theme {theme_name}"
                found.append(Preview(out / f"{contract.key}-{example}-{w}x{h}.png", canvas, evaluator.draws,
                                     title, contract.ref, example, content, theme_name, assets, settings))
    return found


def generate(repo: Repo, out: Path, theme_name: str = "default", gfx_dir: Path | None = None,
             sizes: list[tuple[int, int]] | None = None) -> list[Path]:
    """Writes each preview's PNG and JSON. With the repository's own sizes, also removes
    previews nothing produces any more (a layout, example or display that's gone)."""
    wanted = previews(repo, out, theme_name, gfx_dir, sizes)
    for p in wanted:
        render_png(p.canvas, p.draws, p.title, p.path)
        p.json_path.write_text(p.leds_json(), encoding="utf-8")
    if sizes is None:
        keep = {p.path for p in wanted} | {p.json_path for p in wanted}
        for old in [*out.glob("*.png"), *out.glob("*.json")]:
            if old not in keep:
                old.unlink()
    return [p.path for p in wanted]


def stale(repo: Repo, out: Path, theme_name: str = "default", gfx_dir: Path | None = None) -> list[str]:
    """Previews that are missing, out of date, or left over."""
    wanted = previews(repo, out, theme_name, gfx_dir)
    problems = []
    for p in wanted:
        if not p.path.exists():
            problems.append(f"missing: {p.path.name}")
        elif stored_fingerprint(p.path) != p.fingerprint:
            problems.append(f"out of date: {p.path.name}")
        if not p.json_path.exists():
            problems.append(f"missing: {p.json_path.name}")
        elif p.json_path.read_text(encoding="utf-8") != p.leds_json():
            problems.append(f"out of date: {p.json_path.name}")
    names = {p.path.name for p in wanted} | {p.json_path.name for p in wanted}
    problems += [f"left over: {old.name}" for old in sorted([*out.glob("*.png"), *out.glob("*.json")])
                 if old.name not in names]
    return problems
