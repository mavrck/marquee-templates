import copy
import shutil
from pathlib import Path

import pytest
import yaml

from marquee_templates.check import check
from marquee_templates.load import load_repo

ROOT = Path(__file__).resolve().parent.parent


def test_the_repository_is_valid():
    assert check(load_repo(ROOT)) == []


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    """A copy of the definition files to break."""
    for name in ("components.yaml", "displays.yaml"):
        shutil.copy(ROOT / name, tmp_path / name)
    for folder in ("schema", "shared", "templates", "themes"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    return tmp_path


def edit(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def problems(root: Path) -> str:
    return "\n".join(check(load_repo(root)))


def test_a_string_without_a_capacity_is_refused(scratch):
    path = scratch / "templates/message.scroll/v1/contract.yaml"
    edit(path, lambda d: d["content"]["properties"]["text"].pop("maxLength"))
    assert "string needs maxLength or x-capacity" in problems(scratch)


def test_a_device_setting_needs_a_valid_default(scratch):
    path = scratch / "templates/message.scroll/v1/contract.yaml"
    edit(path, lambda d: d["settings"]["speed_px_s"].update(default=500))
    assert "settings.speed_px_s: default 500 is invalid" in problems(scratch)


def test_an_example_must_match_the_content(scratch):
    path = scratch / "templates/alert/v1/examples/fire-drill.json"
    path.write_text('{"title": "x", "message": null, "level": "catastrophic", "color": "#FF0000"}')
    assert "examples/fire-drill.json: level" in problems(scratch)


def test_the_key_must_match_its_folder(scratch):
    path = scratch / "templates/alert/v1/contract.yaml"
    edit(path, lambda d: d.update(key="alarm"))
    assert "doesn't match its folder" in problems(scratch)


def test_a_theme_color_a_component_uses_must_exist(scratch):
    path = scratch / "themes/default.yaml"
    edit(path, lambda d: d["colors"]["clock"].pop("face"))
    assert "has no color 'clock.face'" in problems(scratch)


def test_a_fork_can_add_a_theme(scratch):
    theme = yaml.safe_load((scratch / "themes/default.yaml").read_text())
    dark = copy.deepcopy(theme)
    dark["name"] = "amber"
    dark["colors"]["text"]["primary"] = "#FFB000"
    (scratch / "themes/amber.yaml").write_text(yaml.safe_dump(dark))
    assert problems(scratch) == ""
