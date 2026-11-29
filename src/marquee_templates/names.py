"""How names and values are spelled in generated C++. Shared so every generator agrees."""

from __future__ import annotations

import re


def ident(text: str) -> str:
    """weather.today -> weather_today"""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def camel(text: str) -> str:
    """current_wind -> CurrentWind, km/h -> KmH, text.label -> TextLabel"""
    return "".join(p[:1].upper() + p[1:] for p in re.split(r"[^A-Za-z0-9]+", text) if p)


def snake(name: str) -> str:
    """UnitsTemp -> units_temp"""
    return re.sub(r"(?<!^)(?=[A-Z][a-z])|(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def constant(text: str) -> str:
    """mostly_clear -> kMostlyClear"""
    return "k" + camel(text)


def c_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def rgb565(color: str) -> int:
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def hex565(color: str) -> str:
    return f"0x{rgb565(color):04X}"
