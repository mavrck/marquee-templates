"""Turns the JSON Schema in a contract into a small typed model the generators can use.

Only the subset of JSON Schema the contracts need is supported. Anything else is an
error, so a contract can't use a construct the firmware generator would get wrong.

The firmware has no heap to spare for content, so every string and list needs a fixed
capacity: maxLength / maxItems, or `x-capacity` where the API sets no limit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

COLOR_PATTERN = "^#[0-9A-Fa-f]{6}$"
DATE_CAPACITY = 10  # YYYY-MM-DD


class ModelError(Exception):
    def __init__(self, path: str, message: str):
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


@dataclass
class Node:
    nullable: bool = False
    shared: str | None = None      # name in shared/types.yaml, if this is a reused type
    description: str | None = None


@dataclass
class Scalar(Node):
    kind: str = "int"              # int, int64, float, bool, string, color
    capacity: int = 0              # strings only, in characters (without the terminator)


@dataclass
class Enum(Node):
    values: list[str] = field(default_factory=list)
    fallback: str | None = None    # unknown values become this; None adds an "unknown" value


@dataclass
class Const(Node):
    value: Any = None              # fixed by the contract; nothing to store


@dataclass
class Object(Node):
    fields: list[tuple[str, Node]] = field(default_factory=list)


@dataclass
class Array(Node):
    item: Node = field(default_factory=Node)
    capacity: int = 0


@dataclass
class Map(Node):
    value: Node = field(default_factory=Node)
    capacity: int = 0
    key_capacity: int = 16


_ALLOWED = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const",
    "oneOf", "$ref", "minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum",
    "pattern", "format", "uniqueItems", "description", "examples", "title",
    "x-capacity", "x-fallback",
}


def build(schema: dict[str, Any], defs: dict[str, Any], path: str = "content") -> Node:
    unknown = set(schema) - _ALLOWED
    if unknown:
        raise ModelError(path, f"unsupported keyword(s): {', '.join(sorted(unknown))}")

    shared = None
    if "$ref" in schema:
        ref = schema["$ref"]
        prefix = "#/$defs/"
        if not ref.startswith(prefix) or ref[len(prefix):] not in defs:
            raise ModelError(path, f"unresolvable $ref {ref}")
        shared = ref[len(prefix):]
        siblings = {k: v for k, v in schema.items() if k != "$ref"}
        constrains = set(siblings) - {"description", "examples", "title"}
        schema = {**defs[shared], **siblings}
        if constrains:
            shared_name_for_reuse = None
        else:
            shared_name_for_reuse = shared
    else:
        shared_name_for_reuse = None

    description = schema.get("description")

    # Nullable forms: oneOf [X, null] and type [X, "null"].
    if "oneOf" in schema:
        options = schema["oneOf"]
        nulls = [o for o in options if o == {"type": "null"}]
        rest = [o for o in options if o != {"type": "null"}]
        if len(nulls) != 1 or len(rest) != 1:
            raise ModelError(path, "oneOf is only supported as [<schema>, {type: 'null'}]")
        node = build(rest[0], defs, path)
        node.nullable = True
        node.description = node.description or description
        return node

    types = schema.get("type")
    nullable = False
    if isinstance(types, list):
        nullable = "null" in types
        types = [t for t in types if t != "null"]
        if len(types) != 1:
            raise ModelError(path, f"only one non-null type is supported, got {types}")
        types = types[0]

    common = {"nullable": nullable, "shared": shared_name_for_reuse, "description": description}

    if "const" in schema:
        return Const(value=schema["const"], **common)

    if "enum" in schema:
        values = [str(v) for v in schema["enum"]]
        if types not in (None, "string"):
            raise ModelError(path, "enums must be strings for the firmware")
        fallback = schema.get("x-fallback")
        if fallback is not None and fallback not in values:
            raise ModelError(path, f"x-fallback {fallback!r} isn't one of the values")
        return Enum(values=values, fallback=fallback, **common)

    if types == "string":
        if shared == "Color" or schema.get("pattern") == COLOR_PATTERN:
            return Scalar(kind="color", **common)
        capacity = schema.get("maxLength") or schema.get("x-capacity")
        if not capacity and schema.get("format") == "date":
            capacity = DATE_CAPACITY
        if not capacity:
            raise ModelError(path, "string needs maxLength or x-capacity")
        return Scalar(kind="string", capacity=int(capacity), **common)

    if types == "integer":
        kind = "int64" if shared == "UnixTime" else "int"
        return Scalar(kind=kind, **common)

    if types == "number":
        return Scalar(kind="float", **common)

    if types == "boolean":
        return Scalar(kind="bool", **common)

    if types == "array":
        if "items" not in schema:
            raise ModelError(path, "array needs items")
        capacity = schema.get("maxItems") or schema.get("x-capacity")
        if not capacity:
            raise ModelError(path, "array needs maxItems or x-capacity")
        item = build(schema["items"], defs, f"{path}[]")
        return Array(item=item, capacity=int(capacity), **common)

    if types == "object" or "properties" in schema:
        extra = schema.get("additionalProperties")
        if isinstance(extra, dict):
            if schema.get("properties"):
                raise ModelError(path, "an object can't have both properties and a value schema")
            capacity = schema.get("x-capacity")
            if not capacity:
                raise ModelError(path, "a keyed object needs x-capacity")
            value = build(extra, defs, f"{path}{{}}")
            return Map(value=value, capacity=int(capacity), **common)
        fields = [
            (name, build(sub, defs, f"{path}.{name}"))
            for name, sub in (schema.get("properties") or {}).items()
        ]
        return Object(fields=fields, **common)

    raise ModelError(path, f"can't tell what type this is: {schema}")
