"""The previewer draws layouts with the real fonts. Skipped without Pillow or Adafruit GFX."""

import os
from pathlib import Path

import pytest

from marquee_templates.layout import Rect
from marquee_templates.load import load_repo

pytest.importorskip("PIL")
from marquee_templates import preview  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GFX = Path(os.environ["ADAFRUIT_GFX_DIR"]) if "ADAFRUIT_GFX_DIR" in os.environ else preview.ARDUINO_GFX
if not (GFX / "glcdfont.c").exists():
    pytest.skip("needs the Adafruit GFX library", allow_module_level=True)

REPO = load_repo(ROOT)
THEME = REPO.themes["default"]


def draw(ref: str, example: str) -> tuple[preview.Canvas, list[preview.Draw]]:
    contract = REPO.contract(ref)
    evaluator = preview.Evaluator(contract, REPO, contract.examples[example], THEME)
    evaluator.node(contract.layout["root"], Rect(0, 0, 256, 64), "root")
    canvas = preview.Canvas(256, 64)
    painter = preview.Painter(preview.load_fonts(THEME, GFX), canvas, REPO.catalog["fonts"])
    for d in evaluator.draws:
        painter.paint(d)
    return canvas, evaluator.draws


def test_fonts_match_their_metrics():
    fonts = preview.load_fonts(THEME, GFX)
    assert fonts["tiny"].width("ABC") == 18
    assert fonts["large"].cap_height == 18 and fonts["large"].line_height == 29


def test_the_alert_bar_and_title_use_the_level_color():
    canvas, draws = draw("alert@1", "fire-drill")
    assert [d.component for d in draws] == ["bar.color", "text.scroll", "text.scroll"]
    assert {canvas.pixels[y][x] for y in range(64) for x in range(6)} == {"#FF3B30"}
    title_colors = {canvas.pixels[y][x] for y in range(32) for x in range(12, 256)} - {None}
    assert title_colors == {"#FF3B30"}
    assert canvas.pixels[40][0] == "#FF3B30" and canvas.pixels[40][7] is None   # the gap after the bar


def test_text_stays_inside_its_region():
    canvas, _ = draw("message.scroll@1", "welcome")
    title = {canvas.pixels[y][x] for y in range(32) for x in range(256)} - {None}
    assert title == {"#FFAA28"}                    # only the title is in the top half
    assert all(canvas.pixels[y][x] is None for y in range(64) for x in range(250, 256) if y < 32)


def test_wrapped_lines_keep_their_descenders():
    # "Standup in 5 minutes" wraps onto two lines in the 12pt font; the p in "Standup"
    # hangs below the first line's capitals.
    canvas, draws = draw("alert@1", "title-only")
    font = preview.load_fonts(THEME, GFX)["large"]
    height = font.line_height + font.cap_height
    top = (64 - height) // 2
    below_caps = range(top + font.cap_height, top + font.line_height)
    assert any(canvas.pixels[y][x] for y in below_caps for x in range(12, 256))


def test_a_png_per_example_and_display_size(tmp_path):
    written = {p.name for p in preview.generate(REPO, tmp_path, gfx_dir=GFX)}
    examples = ["alert-fire-drill", "alert-title-only", "message.scroll-no-title", "message.scroll-welcome"]
    assert written == {f"{e}-{w}x{h}.png" for e in examples for w, h in REPO.display_sizes}
    assert (64, 64) in REPO.display_sizes and (256, 64) in REPO.display_sizes
    written = preview.generate(REPO, tmp_path, gfx_dir=GFX, sizes=[(96, 32)])
    assert "alert-fire-drill-96x32.png" in {p.name for p in written}
    assert (tmp_path / "alert-fire-drill-256x64.png").exists(), "an extra size leaves the others alone"


def test_the_committed_previews_match_the_layouts():
    assert preview.stale(REPO, ROOT / "previews", gfx_dir=GFX) == []


def test_the_check_finds_missing_changed_and_left_over_previews(tmp_path):
    preview.generate(REPO, tmp_path, gfx_dir=GFX)
    assert preview.stale(REPO, tmp_path, gfx_dir=GFX) == []

    (tmp_path / "alert-title-only-256x64.png").unlink()
    (tmp_path / "alert-old-256x64.png").write_bytes(b"")
    changed = REPO.contract("alert@1").layout
    original = changed["root"]["row"][0]["size"]
    changed["root"]["row"][0]["size"] = 8
    try:
        problems = preview.stale(REPO, tmp_path, gfx_dir=GFX)
    finally:
        changed["root"]["row"][0]["size"] = original
    assert "missing: alert-title-only-256x64.png" in problems
    assert "out of date: alert-fire-drill-256x64.png" in problems
    assert "left over: alert-old-256x64.png" in problems

    preview.generate(REPO, tmp_path, gfx_dir=GFX)
    assert not (tmp_path / "alert-old-256x64.png").exists(), "regenerating removes what nothing produces"
