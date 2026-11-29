import json
from pathlib import Path

from marquee_templates.cli import main

ROOT = Path(__file__).resolve().parent.parent


def test_generated_is_up_to_date():
    """generated/ is committed, so it must match the definitions."""
    assert main(["--root", str(ROOT), "generate", "--check"]) == 0


def test_the_json_bundle_lists_device_settings_and_defaults(tmp_path):
    assert main(["--root", str(ROOT), "generate", "--out", str(tmp_path)]) == 0
    bundle = json.loads((tmp_path / "json/templates.json").read_text())
    today = bundle["templates"]["weather.today@1"]
    assert today["device_settings"] == ["accent_day", "accent_night", "details", "detail_cycle_s", "show_clock", "animate_icon"]
    assert today["defaults"]["units"] == "imperial"
    assert "WeatherCondition" in today["content_schema"]["$defs"]
    assert bundle["templates"]["alert@1"]["use"] == "interruption"
