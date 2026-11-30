"""Reads the definition files: contracts, the component catalog and themes."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


@dataclass(frozen=True)
class Contract:
    key: str
    version: int
    path: Path
    data: dict[str, Any]
    defs: dict[str, Any]          # shared $defs merged with the contract's own
    examples: dict[str, Any] = field(default_factory=dict)
    example_settings: dict[str, Any] = field(default_factory=dict)   # examples/<name>.settings.json: device settings for that example
    layout: dict[str, Any] | None = None   # layout.yaml next to the contract, if there is one

    @property
    def ref(self) -> str:
        return f"{self.key}@{self.version}"

    @property
    def use(self) -> str:
        return self.data["use"]

    @property
    def settings(self) -> dict[str, Any]:
        return self.data["settings"]

    @property
    def device_settings(self) -> dict[str, Any]:
        return {name: s for name, s in self.settings.items() if s["device"]}

    def content_schema(self) -> dict[str, Any]:
        """The content schema as a standalone JSON Schema document."""
        return with_defs(self.data["content"], self.defs)

    def settings_schema(self, device_only: bool = False) -> dict[str, Any]:
        """All settings (or only device settings) as one object schema."""
        chosen = self.device_settings if device_only else self.settings
        schema = {
            "type": "object",
            "properties": {name: s["schema"] for name, s in chosen.items()},
        }
        return with_defs(schema, self.defs)


@dataclass(frozen=True)
class Repo:
    root: Path
    shared: dict[str, Any]
    contracts: list[Contract]
    catalog: dict[str, Any]
    themes: dict[str, dict[str, Any]]
    displays: dict[str, Any]

    @property
    def display_sizes(self) -> list[tuple[int, int]]:
        return [tuple(d["size"]) for d in self.displays.get("displays", [])]

    def contract(self, ref: str) -> Contract:
        for c in self.contracts:
            if c.ref == ref:
                return c
        raise KeyError(ref)


def with_defs(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    doc = copy.deepcopy(schema)
    doc["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    doc["$defs"] = {**copy.deepcopy(defs), **doc.get("$defs", {})}
    return doc


def find_root(start: Path | None = None) -> Path:
    here = (start or Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / "components.yaml").is_file() and (candidate / "templates").is_dir():
            return candidate
    raise FileNotFoundError("Not inside a marquee-templates checkout (no components.yaml found)")


def load_repo(root: Path) -> Repo:
    shared = read_yaml(root / "shared" / "types.yaml")["$defs"]

    contracts = []
    for path in sorted(root.glob("templates/*/v*/contract.yaml")):
        data = read_yaml(path)
        found = sorted((path.parent / "examples").glob("*.json"))
        examples = {
            p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in found if not p.name.endswith(".settings.json")
        }
        example_settings = {
            p.name[: -len(".settings.json")]: json.loads(p.read_text(encoding="utf-8"))
            for p in found if p.name.endswith(".settings.json")
        }
        layout_path = path.parent / "layout.yaml"
        contracts.append(
            Contract(
                key=data.get("key", ""),
                version=data.get("version", 0),
                path=path,
                data=data,
                defs={**shared, **data.get("$defs", {})},
                examples=examples,
                example_settings=example_settings,
                layout=read_yaml(layout_path) if layout_path.is_file() else None,
            )
        )

    themes = {p.stem: read_yaml(p) for p in sorted((root / "themes").glob("*.yaml"))}

    return Repo(
        root=root,
        shared=shared,
        contracts=contracts,
        catalog=read_yaml(root / "components.yaml"),
        themes=themes,
        displays=read_yaml(root / "displays.yaml"),
    )


def meta_schema(root: Path, name: str) -> dict[str, Any]:
    return read_yaml(root / "schema" / f"{name}.schema.yaml")
