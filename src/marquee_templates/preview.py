"""PNG previews of each layout, filled with its example content, pixel for pixel.

Uses the Adafruit GFX font bitmaps the firmware draws with, and the same row and column
splitting as the generated C++, so text sizes, positions and clipping match the panels.
The components here are reference drawings of what each one is meant to do; the firmware
has its own implementations.

Each PNG has the display as LEDs on top and the layout's regions underneath.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .check import flatten_colors
from .layout import CONTAINERS, PLACEMENT, Rect, parse_padding, parse_size, select, split
from .load import Contract, Repo

ARDUINO_GFX = Path.home() / "Documents" / "Arduino" / "libraries" / "Adafruit_GFX_Library"

# Previews show the moment this long after the item started: where scrolling text is
# then. The firmware's components work out positions from the same elapsed time.
PREVIEW_ELAPSED_MS = 6000


# ---- Fonts ----------------------------------------------------------------------------

class GfxFont:
    """An Adafruit GFX font (Fonts/*.h): glyph bitmaps drawn from the baseline."""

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

    def fill(self, r: Rect, color: str) -> None:
        for y in range(r.y, r.y + r.h):
            for x in range(r.x, r.x + r.w):
                self.set(x, y, color, r)


@dataclass
class Draw:
    component: str
    area: Rect
    props: dict[str, Any]
    path: str


# ---- Evaluating a layout --------------------------------------------------------------

class Evaluator:
    def __init__(self, contract: Contract, repo: Repo, content: dict[str, Any], theme: dict[str, Any]):
        self.catalog = repo.catalog
        self.colors = flatten_colors(theme["colors"])
        self.data = {
            "content": content,
            "settings": {n: s["default"] for n, s in contract.device_settings.items()},
            "screen": {"clock_24h": False, "timezone_posix": "EST5EDT,M3.2.0,M11.1.0"},
        }
        self.draws: list[Draw] = []

    def lookup(self, ref: str) -> Any:
        value: Any = self.data
        for part in ref.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def holds(self, text: str) -> bool:
        m = re.match(r"^\s*(\S+?)\s*(?:(==|!=)\s*(\S+))?\s*$", text)
        ref, op, literal = m.groups()
        value = self.lookup(ref)
        if op is None:
            return value not in (None, False, "", 0, [])
        same = str(value).lower() == literal.lower() if isinstance(value, bool) else str(value) == literal
        return same if op == "==" else not same

    def node(self, node: dict[str, Any], rect: Rect, path: str) -> None:
        if "when" in node and not self.holds(node["when"]):
            return
        if "unless" in node and self.holds(node["unless"]):
            return
        rect = rect.inset(*parse_padding(node.get("padding", 0)))
        kind = next(k for k in node if k not in PLACEMENT)
        if kind == "stack":
            for i, child in enumerate(node[kind]):
                self.node(child, rect, f"{path}.stack[{i}]")
        elif kind in CONTAINERS:
            children = node[kind]
            sizes = [parse_size(c.get("size", "fill")) for c in children]
            for i, (child, r) in enumerate(zip(children, split(rect, kind == "row", int(node.get("gap", 0)), sizes))):
                self.node(child, r, f"{path}.{kind}[{i}]")
        else:
            self.draws.append(Draw(kind, rect, self.props(kind, node[kind]), f"{path}.{kind}"))

    def props(self, name: str, given: dict[str, Any]) -> dict[str, Any]:
        out = {}
        for input_name, spec in self.catalog["components"][name]["inputs"].items():
            if input_name in given:
                value = given[input_name]
                if isinstance(value, str) and value.startswith("$$"):
                    value = value[1:]
                elif isinstance(value, str) and value.startswith("$"):
                    value = self.lookup(value[1:])
            elif "theme" in spec:
                value = self.colors[spec["theme"]]
            else:
                value = spec.get("default", spec.get("fallback"))
            out[input_name] = value
        return out


# ---- Reference drawings of each component ----------------------------------------------

class Painter:
    """Draws components following the rules in components.yaml (Fitting text)."""

    LINE_GAP = 2

    def __init__(self, fonts: dict[str, GfxFont | BuiltinFont], canvas: Canvas, roles: list[str],
                 elapsed_ms: int = PREVIEW_ELAPSED_MS):
        self.fonts = fonts
        self.canvas = canvas
        self.roles = roles            # small to large, as in components.yaml
        self.elapsed_ms = elapsed_ms  # since the item started: where scrolling text is

    def paint(self, d: Draw) -> None:
        getattr(self, d.component.replace(".", "_"))(d.area, d.props)

    def candidates(self, font: str, min_font: str | None) -> list[str]:
        """From font down to min_font (just font without one)."""
        if min_font is None or self.roles.index(min_font) >= self.roles.index(font):
            return [font]
        return list(reversed(self.roles[self.roles.index(min_font):self.roles.index(font) + 1]))

    @staticmethod
    def fits_height(font, h: int) -> bool:
        return font.cap_height + font.descent <= h

    def line(self, area: Rect, text: str, font, color: str, align: str, x_override: int | None = None,
             clip: Rect | None = None) -> None:
        """One line, its capitals centered vertically in area, moved up if needed so the
        descent stays inside. Clipped to clip (default: area)."""
        width = font.width(text)
        if x_override is not None:
            x = x_override
        elif align == "center":
            x = area.x + (area.w - width) // 2
        elif align == "right":
            x = area.x + area.w - width
        else:
            x = area.x
        top = area.y + (area.h - font.cap_height) // 2
        top = max(area.y, min(top, area.y + area.h - font.cap_height - font.descent))
        font.draw(self.canvas, x, top, text, color, clip or area)

    def text_label(self, area: Rect, p: dict[str, Any]) -> None:
        text = (p["text"] or "").upper() if p.get("upper") else (p["text"] or "")
        roles = self.candidates(p["font"], p.get("min_font"))
        role = next((r for r in roles if self.fits_height(self.fonts[r], area.h)
                     and self.fonts[r].width(text) <= area.w), roles[-1])
        self.line(area, text, self.fonts[role], p["color"], p["align"])

    def text_scroll(self, area: Rect, p: dict[str, Any]) -> None:
        text = p["text"] or ""
        roles = self.candidates(p["font"], p.get("min_font"))
        tall_enough = [r for r in roles if self.fits_height(self.fonts[r], area.h)] or [roles[-1]]
        if p["mode"] == "overflow":
            still = next((r for r in tall_enough if self.fonts[r].width(text) <= area.w), None)
            if still:
                self.line(area, text, self.fonts[still], p["color"], p["align"])
                return
        # Scrolling: the text starts just off the right edge and moves left speed_px_s
        # pixels a second; once its end has passed the left edge, it starts again.
        font = self.fonts[tall_enough[0]]
        offset = self.elapsed_ms * p["speed_px_s"] // 1000
        cycle = area.w + font.width(text)
        x = area.x + area.w - (offset % cycle if cycle > 0 else 0)
        self.line(area, text, font, p["color"], "left", x_override=x)

    def text_wrap(self, area: Rect, p: dict[str, Any]) -> None:
        text = p["text"] or ""
        roles = self.candidates(p["font"], p["min_font"])
        for role in roles:
            font = self.fonts[role]
            lines = wrap(text, font, area.w)
            height = len(lines) * (font.cap_height + font.descent) + (len(lines) - 1) * self.LINE_GAP
            if (len(lines) <= p["max_lines"] and height <= area.h
                    and all(font.width(line) <= area.w for line in lines)):
                break
        pitch = font.cap_height + font.descent + self.LINE_GAP
        top = area.y + (area.h - height) // 2
        for i, line in enumerate(lines):
            row = Rect(area.x, top + i * pitch, area.w, font.cap_height + font.descent)
            self.line(row, line, font, p["color"], p["align"], clip=area)

    def bar_color(self, area: Rect, p: dict[str, Any]) -> None:
        self.canvas.fill(area, p["color"])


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
        r = d.area
        x0, y0 = margin + r.x * pitch, top2 + r.y * pitch
        x1, y1 = x0 + r.w * pitch - 1, y0 + r.h * pitch - 1
        g.rectangle([x0 + 1, y0 + 1, x1 - 1, y1 - 1], outline=c, width=2)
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
        letters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        if len(colors) > len(letters):
            raise ValueError(f"{self.path.name}: more than {len(letters)} colors")
        letter = {c: letters[i] for i, c in enumerate(colors)}
        doc = {
            "template": self.ref,
            "example": self.example,
            "size": [self.canvas.w, self.canvas.h],
            "theme": self.theme,
            "elapsed_ms": PREVIEW_ELAPSED_MS,
            "content": self.content,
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
                evaluator = Evaluator(contract, repo, content, theme)
                label, root = select(contract.layout, w, h)
                evaluator.node(root, Rect(0, 0, w, h), label)
                canvas = Canvas(w, h)
                painter = Painter(fonts, canvas, repo.catalog["fonts"])
                for d in evaluator.draws:
                    painter.paint(d)
                title = f"{contract.ref}  /  {example}.json  /  {w} x {h}  /  theme {theme_name}"
                found.append(Preview(out / f"{contract.key}-{example}-{w}x{h}.png", canvas, evaluator.draws,
                                     title, contract.ref, example, content, theme_name))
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
