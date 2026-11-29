"""Compiles the generated C++ on this computer and parses every example with it.

Needs a C++ compiler and the ArduinoJson and Adafruit GFX library sources. They're found
in the Arduino IDE's libraries folder, or from ARDUINOJSON_DIR / ADAFRUIT_GFX_DIR (CI sets
these). Skipped when they aren't there.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ARDUINO_LIBRARIES = Path.home() / "Documents" / "Arduino" / "libraries"


def library(env: str, folder: str, marker: str) -> Path | None:
    path = Path(os.environ[env]) if env in os.environ else ARDUINO_LIBRARIES / folder
    return path if (path / marker).exists() else None


def test_generated_cpp_compiles_and_parses_the_examples(tmp_path):
    compiler = os.environ.get("CXX") or shutil.which("clang++") or shutil.which("g++")
    arduinojson = library("ARDUINOJSON_DIR", "ArduinoJson", "src/ArduinoJson.h")
    gfx = library("ADAFRUIT_GFX_DIR", "Adafruit_GFX_Library", "gfxfont.h")
    if not (compiler and arduinojson and gfx):
        pytest.skip("needs a C++ compiler, ArduinoJson and Adafruit GFX")

    cpp = ROOT / "generated" / "cpp"
    binary = tmp_path / "parse_examples"
    subprocess.run(
        [compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
         "-I", str(ROOT / "tests/cpp/stubs"), "-I", str(gfx), "-I", str(arduinojson / "src"),
         "-I", str(cpp), "-I", str(cpp / "themes/default"),
         str(ROOT / "tests/cpp/parse_examples.cpp"), str(cpp / "themes/default/mt_theme.cpp"),
         "-o", str(binary)],
        check=True,
    )
    result = subprocess.run([str(binary), str(ROOT / "templates")], capture_output=True, text=True)
    print(result.stdout)
    assert result.returncode == 0, result.stdout
