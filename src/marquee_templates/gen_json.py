"""generated/json/templates.json: every contract in one file, with its schemas resolved.

Anything that reads JSON can use it without the Python tools: the API can validate slide
settings and test its content against it, and the web UI can build forms from it.
"""

from __future__ import annotations

import json
from pathlib import Path

from .load import Repo


def generate(repo: Repo, out: Path) -> list[Path]:
    templates = {}
    for c in repo.contracts:
        templates[c.ref] = {
            "key": c.key,
            "version": c.version,
            "name": c.data["name"],
            "description": c.data["description"],
            "use": c.use,
            "defaults": {name: s["default"] for name, s in c.settings.items()},
            "device_settings": list(c.device_settings),
            "settings_schema": c.settings_schema(),
            "content_schema": c.content_schema(),
        }

    bundle = {
        "schema": 1,
        "templates": templates,
        "components": {
            name: {"version": comp["version"], "summary": comp["summary"]}
            for name, comp in repo.catalog["components"].items()
        },
    }

    path = out / "json" / "templates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bundle, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    return [path]
