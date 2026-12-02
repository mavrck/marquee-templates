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
    examples = [f"{c.key}-{e}" for c in REPO.contracts if c.layout for e in c.examples]
    assert "clock.cities-four-cities-analog" in examples and len(examples) == 15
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


# ---- The newer components ----

def draw_at(ref: str, example: str, size=(256, 64), **moment) -> tuple[preview.Canvas, list[preview.Draw]]:
    contract = REPO.contract(ref)
    evaluator = preview.Evaluator(contract, REPO, contract.examples[example], THEME, preview.Moment(**moment),
                                  contract.example_settings.get(example))
    w, h = size
    label, root = preview.select(contract.layout, w, h)
    evaluator.node(root, Rect(0, 0, w, h), label)
    canvas = preview.Canvas(w, h)
    painter = preview.Painter(preview.load_fonts(THEME, GFX), canvas, REPO.catalog["fonts"], THEME,
                              preview.example_assets(contract, contract.examples[example]))
    for d in evaluator.draws:
        painter.paint(d)
    return canvas, evaluator.draws


def test_a_sequence_holds_its_last_item_or_loops():
    step = preview.sequence_step(3, 25_000, False, lambda i: 10_000)
    assert (step.index, step.elapsed_ms, step.previous) == (2, 5_000, 1)
    assert preview.sequence_step(3, 95_000, False, lambda i: 10_000).index == 2      # holds the last
    looped = preview.sequence_step(3, 31_000, True, lambda i: 10_000)
    assert (looped.index, looped.elapsed_ms, looped.has_previous, looped.previous) == (0, 1_000, True, 2)
    assert not preview.sequence_step(3, 1_000, True, lambda i: 10_000).has_previous   # the first time round


def test_headlines_slide_up_between_items():
    # The first headline lasts 15 s; 350 ms into the 700 ms slide, each is half way.
    _, draws = draw_at("news.headlines@1", "two-sources", elapsed_ms=15_350)
    wraps = [d for d in draws if d.component == "text.wrap"]
    assert [d.props["text"][:6] for d in wraps] == ["NASA p", "Google"]
    assert wraps[0].area.y == 2 - 32 and wraps[1].area.y == 2 + 32
    assert all(d.moment.clip == Rect(0, 0, 256, 64) for d in wraps)
    _, settled = draw_at("news.headlines@1", "two-sources", elapsed_ms=16_000)
    assert [d.props["text"][:6] for d in settled if d.component == "text.wrap"] == ["Google"]


def test_a_source_without_a_logo_shows_its_name():
    _, draws = draw_at("news.headlines@1", "two-sources", elapsed_ms=30_000)
    assert [d.props["text"] for d in draws if d.component == "text.wrap"][0] == "CBS News"
    assert not any(d.component == "image.asset" for d in draws)


def test_the_logo_is_drawn_from_the_example_assets():
    canvas, draws = draw_at("news.headlines@1", "two-sources")
    logo = next(d for d in draws if d.component == "image.asset")
    assert logo.area == Rect(2, 2, 60, 42)
    # The 40 x 40 logo, centered in its region: an orange disc with a white letter.
    shown = {canvas.pixels[y][x] for y in range(3, 43) for x in range(12, 52)} - {None}
    assert {"#FFFFFF", preview.color565(0xFAC4)} <= shown
    assert canvas.pixels[2][11] is None


def test_clocks_show_each_citys_time():
    _, draws = draw_at("clock.cities@1", "four-cities")
    assert [preview.local_time(preview.PREVIEW_NOW, d.props["tz"], 0).tm_hour
            for d in draws if d.component == "clock.digital"] == [21, 2, 6, 11]
    _, unset = draw_at("clock.cities@1", "four-cities", now=0)
    assert preview.local_time(0, "JST-9", 0) is None


def test_temperatures_are_colored_by_the_theme_scale():
    assert preview.temperature_color(THEME, 0, False) == "#AA6EFF"
    assert preview.temperature_color(THEME, 41, False) == "#55C0E9"      # half way (C rounds 22.5 toward zero) from 32 to 50
    assert preview.temperature_color(THEME, 40, True) == "#FF4628"       # 104 F
    assert preview.temperature_color(THEME, -18, True) == "#AA6EFF"      # -0.4 F


def test_relative_times():
    assert [preview.relative_time(s) for s in (5, 60, 3599, 3600, 90_000)] == [
        "just now", "1m ago", "59m ago", "1h ago", "1d ago"]


def test_example_settings_change_what_is_drawn():
    _, digital = draw_at("clock.cities@1", "four-cities")
    _, analog = draw_at("clock.cities@1", "four-cities-analog")
    assert {d.component for d in digital} >= {"clock.digital"} and "clock.analog" not in {d.component for d in digital}
    assert "clock.analog" in {d.component for d in analog}
