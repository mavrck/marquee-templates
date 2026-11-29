import copy
from pathlib import Path

import pytest

from marquee_templates.layout import Rect, check_layout, compile_layout, layout_cpp, select, split
from marquee_templates.load import load_repo

ROOT = Path(__file__).resolve().parent.parent
REPO = load_repo(ROOT)
ALERT = REPO.contract("alert@1")
MESSAGE = REPO.contract("message.scroll@1")


def errors(contract, root, reference=(256, 64)) -> str:
    layout = {"schema": 1, "template": contract.ref, "reference": list(reference), "root": root}
    return "\n".join(compile_layout(layout, contract, REPO.catalog, "test").errors)


def test_split_takes_fixed_sizes_first_then_shares_the_rest():
    area = Rect(0, 0, 256, 64)
    assert split(area, True, 0, [("px", 6), ("fill", 1)]) == [Rect(0, 0, 6, 64), Rect(6, 0, 250, 64)]
    assert split(area, False, 0, [("pct", 50), ("pct", 50)]) == [Rect(0, 0, 256, 32), Rect(0, 32, 256, 32)]
    # Fill shares by weight; the last takes the remainder, so nothing is lost to rounding.
    assert [r.w for r in split(Rect(0, 0, 100, 10), True, 2, [("fill", 1), ("fill", 2)])] == [32, 66]


def test_the_layouts_in_the_repository_compile():
    for contract in (ALERT, MESSAGE):
        assert compile_layout(contract.layout, contract, REPO.catalog, "x").errors == []


def test_an_unknown_component():
    assert "no component 'text.blink'" in errors(ALERT, {"text.blink": {"text": "$content.title"}})


def test_an_unknown_input_and_a_missing_required_one():
    found = errors(ALERT, {"text.label": {"words": "hi"}})
    assert "text.label has no input 'words'" in found
    assert "text.label needs text" in found


def test_a_reference_to_a_field_that_does_not_exist():
    assert "no field 'subtitle'" in errors(ALERT, {"text.label": {"text": "$content.subtitle"}})


def test_a_binding_of_the_wrong_type():
    found = errors(MESSAGE, {"text.label": {"text": "$content.title", "color": "$settings.speed_px_s"}})
    assert "$settings.speed_px_s is an int, but color takes color" in found


def test_a_literal_that_is_not_one_of_the_values():
    assert "'middle' isn't one of ['left', 'center']" in errors(ALERT, {"text.scroll": {"text": "$content.title", "align": "middle"}})


def test_a_literal_out_of_range():
    assert "500 is outside 10-120" in errors(ALERT, {"text.scroll": {"text": "$content.title", "speed_px_s": 500}})


def test_a_region_too_small_for_its_component():
    root = {"row": [{"size": 250, "bar.color": {}}, {"text.wrap": {"text": "$content.title"}}]}
    assert "at 256 x 64: 6 x 64 is smaller than text.wrap's minimum 32 x 16" in errors(ALERT, root)


def test_fixed_sizes_that_do_not_fit():
    root = {"row": [{"size": 200, "bar.color": {}}, {"size": 100, "bar.color": {}}]}
    assert "more than the 256 px available" in errors(ALERT, root)


def test_conditions():
    assert errors(ALERT, {"when": "content.level == danger", "bar.color": {}}) == ""
    assert "'severe' isn't one of" in errors(ALERT, {"when": "content.level == severe", "bar.color": {}})
    assert "use <ref>, <ref> == <value>" in errors(ALERT, {"when": "content.level > 2", "bar.color": {}})


def test_a_layout_needs_exactly_one_container_or_component():
    assert "needs exactly one container or component" in errors(ALERT, {"bar.color": {}, "text.label": {"text": "x"}})


def test_a_layout_must_name_its_own_template(tmp_path):
    from marquee_templates.check import check
    import shutil
    import yaml

    for name in ("components.yaml", "displays.yaml"):
        shutil.copy(ROOT / name, tmp_path / name)
    for folder in ("schema", "shared", "templates", "themes"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    path = tmp_path / "templates/alert/v1/layout.yaml"
    layout = yaml.safe_load(path.read_text())
    layout["template"] = "message.scroll@1"
    path.write_text(yaml.safe_dump(layout))
    assert any("but it sits next to alert@1" in p for p in check(load_repo(tmp_path)))


# ---- Variants by display size ----

def test_the_first_matching_variant_is_drawn_otherwise_the_root():
    layout = ALERT.layout
    assert select(layout, 64, 64)[0] == "variants[0].root"      # one panel
    assert select(layout, 128, 128)[0] == "variants[1].root"    # square
    for w in (128, 192, 256):
        assert select(layout, w, 64)[0] == "root"


def test_every_display_size_is_checked():
    layout = {"schema": 1, "template": "alert@1", "reference": [256, 64],
              "root": {"row": [{"size": 200, "bar.color": {}}, {"text.wrap": {"text": "$content.title"}}]}}
    found = "\n".join(check_layout(layout, ALERT, REPO.catalog, "test", [(256, 64), (128, 64)]))
    assert "at 128 x 64: fixed sizes and gaps (200 px) are more than the 128 px available" in found
    assert "at 256 x 64" not in found


def test_a_variant_no_display_size_uses_is_reported():
    layout = {"schema": 1, "template": "alert@1", "reference": [256, 64], "root": {"bar.color": {}},
              "variants": [{"match": {"min_width": 1000}, "root": {"bar.color": {}}}]}
    assert any("no display size in displays.yaml uses this variant" in e
               for e in check_layout(layout, ALERT, REPO.catalog, "test", [(256, 64)]))


def test_variants_become_branches_on_the_area_size():
    lines, components = layout_cpp(ALERT.layout, ALERT, REPO.catalog, "test")
    code = "\n".join(lines)
    assert "if (area.w <= 64) {" in code and "if (area.h >= 128) {" in code
    assert code.index("area.w <= 64") < code.index("area.h >= 128") < code.index("The default layout")
    assert {"bar.color", "text.scroll", "text.wrap"} == components


def test_a_literal_for_a_nullable_input_sets_its_flag():
    lines, _ = layout_cpp(MESSAGE.layout, MESSAGE, REPO.catalog, "test")
    code = "\n".join(lines)
    assert "p.min_font = Font::kTiny;\n" in code.replace("          ", "")
    assert code.count("p.has_min_font = true;") == code.count("p.min_font = ")
