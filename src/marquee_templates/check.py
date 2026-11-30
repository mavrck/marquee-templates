"""Checks every definition file: shape, references between files, and firmware limits."""

from __future__ import annotations

import re
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from . import model
from .layout import check_layout
from .load import Contract, Repo, meta_schema

COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
EMPTY = (None, "", [], {})


def check(repo: Repo) -> list[str]:
    problems: list[str] = []

    def shape(data: Any, schema_name: str, where: str) -> bool:
        validator = Draft202012Validator(meta_schema(repo.root, schema_name))
        errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
        for e in errors:
            loc = "/".join(str(p) for p in e.absolute_path) or "(top)"
            problems.append(f"{where}: {loc}: {e.message}")
        return not errors

    if not repo.contracts:
        problems.append("templates/: no contracts found")

    seen: set[str] = set()
    sound: set[str] = set()   # contracts with no problems, whose layouts can be checked
    for contract in repo.contracts:
        where = str(contract.path.relative_to(repo.root))
        if not shape(contract.data, "contract", where):
            continue
        if contract.ref in seen:
            problems.append(f"{where}: {contract.ref} is defined twice")
        seen.add(contract.ref)
        found = _check_contract(contract, where)
        problems += found
        if not found:
            sound.add(contract.ref)

    catalog_ok = shape(repo.catalog, "components", "components.yaml")
    if shape(repo.displays, "displays", "displays.yaml"):
        sizes = repo.display_sizes
        if len(set(sizes)) != len(sizes):
            problems.append("displays.yaml: a size is listed twice")

    if "default" not in repo.themes:
        problems.append("themes/: there must be a default theme (themes/default.yaml)")
    for name, theme in repo.themes.items():
        where = f"themes/{name}.yaml"
        if shape(theme, "theme", where):
            if theme["name"] != name:
                problems.append(f"{where}: name is {theme['name']!r}, but the file is {name}.yaml")
            if catalog_ok:
                problems += _check_theme_against_catalog(theme, repo.catalog, where)

    if catalog_ok:
        problems += _check_catalog(repo.catalog)
        for contract in repo.contracts:
            if contract.layout is not None and contract.ref in sound:
                problems += _check_layout(repo, contract)

    return problems


def _check_contract(contract: Contract, where: str) -> list[str]:
    problems: list[str] = []
    key_dir = contract.path.parent.parent.name
    version_dir = contract.path.parent.name
    if key_dir != contract.key:
        problems.append(f"{where}: key {contract.key!r} doesn't match its folder {key_dir!r}")
    if version_dir != f"v{contract.version}":
        problems.append(f"{where}: version {contract.version} doesn't match its folder {version_dir!r}")
    if contract.use == "interruption" and contract.device_settings:
        problems.append(f"{where}: interruption templates have no device settings")

    # Every schema must be valid JSON Schema, with every $ref resolving.
    content = contract.content_schema()
    try:
        Draft202012Validator.check_schema(content)
    except SchemaError as e:
        problems.append(f"{where}: content: invalid JSON Schema: {e.message}")
        return problems

    for name, setting in contract.settings.items():
        schema = {**setting["schema"], "$defs": contract.defs}
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as e:
            problems.append(f"{where}: settings.{name}: invalid JSON Schema: {e.message}")
            continue
        # A default must be valid, or empty when the person has to fill it in. Device
        # settings must always have a usable default: the firmware relies on it.
        default = setting["default"]
        errors = list(Draft202012Validator(schema).iter_errors(default))
        if errors and (setting["device"] or default not in EMPTY):
            problems.append(f"{where}: settings.{name}: default {default!r} is invalid: {errors[0].message}")

    # The firmware generator has to understand the content and the device settings.
    try:
        model.build(contract.data["content"], contract.defs, "content")
    except model.ModelError as e:
        problems.append(f"{where}: {e}")
    for name, setting in contract.device_settings.items():
        try:
            model.build(setting["schema"], contract.defs, f"settings.{name}")
        except model.ModelError as e:
            problems.append(f"{where}: {e}")

    # Examples must match the content schema.
    validator = Draft202012Validator(content)
    for example_name, example in contract.examples.items():
        for e in validator.iter_errors(example):
            loc = "/".join(str(p) for p in e.absolute_path) or "(top)"
            problems.append(f"{where}: examples/{example_name}.json: {loc}: {e.message}")

    # Example settings must name an example and be valid device settings.
    device = contract.settings_schema(device_only=True)
    device["additionalProperties"] = False
    settings_validator = Draft202012Validator(device)
    for example_name, settings in contract.example_settings.items():
        if example_name not in contract.examples:
            problems.append(f"{where}: examples/{example_name}.settings.json: there's no {example_name}.json")
        for e in settings_validator.iter_errors(settings):
            loc = "/".join(str(p) for p in e.absolute_path) or "(top)"
            problems.append(f"{where}: examples/{example_name}.settings.json: {loc}: {e.message}")

    return problems


def _check_layout(repo: Repo, contract: Contract) -> list[str]:
    where = str((contract.path.parent / "layout.yaml").relative_to(repo.root))
    validator = Draft202012Validator(meta_schema(repo.root, "layout"))
    errors = sorted(validator.iter_errors(contract.layout), key=lambda e: list(e.absolute_path))
    if errors:
        return [f"{where}: {'/'.join(str(p) for p in e.absolute_path) or '(top)'}: {e.message}" for e in errors]
    if contract.layout["template"] != contract.ref:
        return [f"{where}: template is {contract.layout['template']!r}, but it sits next to {contract.ref}"]
    problems = check_layout(contract.layout, contract, repo.catalog, where, repo.display_sizes)
    # $theme.<color> must be a color every theme has.
    for ref in sorted(set(theme_refs(contract.layout))):
        for name, theme in repo.themes.items():
            if ref not in flatten_colors(theme["colors"]):
                problems.append(f"{where}: $theme.{ref}: themes/{name}.yaml has no color {ref!r}")
    return problems


def theme_refs(value: Any) -> list[str]:
    if isinstance(value, str) and value.startswith("$theme."):
        return [value[len("$theme."):]]
    if isinstance(value, dict):
        return [r for v in value.values() for r in theme_refs(v)]
    if isinstance(value, list):
        return [r for v in value for r in theme_refs(v)]
    return []


def _check_catalog(catalog: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    fonts = set(catalog["fonts"])
    for name, component in catalog["components"].items():
        for input_name, spec in component["inputs"].items():
            where = f"components.yaml: {name}.{input_name}"
            kind = spec["type"]
            sources = [k for k in ("default", "theme") if k in spec]
            if spec.get("required"):
                sources.append("required")
            if spec.get("nullable"):
                sources.append("nullable")
            if kind == "enum" and "fallback" in spec:
                sources.append("fallback")
            if len(sources) != 1:
                problems.append(f"{where}: needs exactly one of required, default, theme or nullable (has {sources or 'none'})")
            if kind == "enum":
                values = spec["values"]
                for k in ("default", "fallback"):
                    if k in spec and spec[k] not in values:
                        problems.append(f"{where}: {k} {spec[k]!r} isn't one of {values}")
            if kind == "font" and "default" in spec and spec["default"] not in fonts:
                problems.append(f"{where}: font {spec['default']!r} isn't one of {sorted(fonts)}")
            if kind == "color" and "default" in spec and not COLOR.match(str(spec["default"])):
                problems.append(f"{where}: default must be #RRGGBB")
            if "theme" in spec and kind != "color":
                problems.append(f"{where}: theme defaults are for colors only")
            if "default" in spec:
                expected = {"bool": bool, "int": int}.get(kind)
                if expected and type(spec["default"]) is not expected:
                    problems.append(f"{where}: default must be a {kind}")
    return problems


def _check_theme_against_catalog(theme: dict[str, Any], catalog: dict[str, Any], where: str) -> list[str]:
    problems: list[str] = []
    fonts = set(catalog["fonts"])
    if set(theme["fonts"]) != fonts:
        missing = sorted(fonts - set(theme["fonts"]))
        extra = sorted(set(theme["fonts"]) - fonts)
        problems.append(f"{where}: fonts must be exactly the catalog's roles (missing {missing}, extra {extra})")
    colors = flatten_colors(theme["colors"])
    for name, component in catalog["components"].items():
        for input_name, spec in component["inputs"].items():
            if "theme" in spec and spec["theme"] not in colors:
                problems.append(f"{where}: has no color {spec['theme']!r}, which {name}.{input_name} uses")
    return problems


def flatten_colors(tree: dict[str, Any], prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in tree.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(flatten_colors(value, f"{path}."))
        else:
            out[path] = value
    return out
