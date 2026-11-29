"""Layouts: a tree of containers and components, fed from a template's content and settings.

    root:
      column:
        - size: 50%              # along the parent: pixels, a percentage, fill or {fill: n}
          padding: [0, 6]        # all, [vertical, horizontal] or [top, right, bottom, left]
          when: content.title    # draw only if present / true / non-empty
          text.label:            # a component from components.yaml, with its inputs
            text: $content.title # $ = from data (content, settings, screen); else literal
            font: medium

Compiling a layout checks it against the catalog and the contract, lays it out at the
reference size (to catch regions too small for their component), and writes the C++ that
draws it. The same splitting rules run in C++ (mt::split in mt_types.h), so the checker's
rectangles are the device's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import model
from .names import c_string as cstr, camel, constant, hex565, ident, snake

CONTAINERS = ("row", "column", "stack")
PLACEMENT = ("size", "padding", "gap", "when", "unless")
COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
CONDITION = re.compile(r"^\s*((?:content|settings|screen)(?:\.[a-z_][a-z0-9_]*)+)\s*(?:(==|!=)\s*(\S+))?\s*$")

# What the screen provides, and where it lives in C++ (the Frame).
SCREEN = {
    "clock_24h": (model.Scalar(kind="bool"), "frame.clock_24h"),
    "timezone_posix": (model.Scalar(kind="tz"), "frame.screen_tz"),
}


@dataclass
class Rect:
    x: int
    y: int
    w: int
    h: int

    def inset(self, top: int, right: int, bottom: int, left: int) -> Rect:
        return Rect(self.x + left, self.y + top, max(0, self.w - left - right), max(0, self.h - top - bottom))


def split(area: Rect, horizontal: bool, gap: int, sizes: list[tuple[str, int]]) -> list[Rect]:
    """Divides area along one axis. Fixed sizes (px, %) first, then fill shares by weight;
    the last fill takes the rounding remainder. Mirrors mt::split()."""
    length = area.w if horizontal else area.h
    n = len(sizes)
    avail = max(0, length - gap * (n - 1))
    lengths = []
    for kind, value in sizes:
        lengths.append(value if kind == "px" else avail * value // 100 if kind == "pct" else 0)
    rest = max(0, avail - sum(lengths))
    weights = sum(v for k, v in sizes if k == "fill")
    fills = [i for i, (k, _) in enumerate(sizes) if k == "fill"]
    given = 0
    for i in fills:
        share = rest - given if i == fills[-1] else rest * sizes[i][1] // weights
        lengths[i] = share
        given += share
    out = []
    pos = area.x if horizontal else area.y
    end = pos + length
    for i, size in enumerate(lengths):
        size = max(0, min(size, end - pos))
        out.append(Rect(pos, area.y, size, area.h) if horizontal else Rect(area.x, pos, area.w, size))
        pos += size + gap
    return out


@dataclass
class Binding:
    node: model.Node
    expr: str              # C++ for the value
    has: str | None        # C++ for "is there a value", when it can be null
    ref: str


@dataclass
class Compiled:
    errors: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    components: set[str] = field(default_factory=set)
    rects: list[tuple[str, str, Rect]] = field(default_factory=list)   # (path, component, rect) at the reference size


class LayoutCompiler:
    """Compiles one tree (the root or a variant's) at one size. With check_sizes, also
    reports regions that don't fit at that size."""

    def __init__(self, root: dict[str, Any], label: str, size: tuple[int, int], check_sizes: bool,
                 content: model.Object, settings: model.Object, catalog: dict[str, Any], where: str):
        self.root = root
        self.label = label
        self.size = size
        self.check_sizes = check_sizes
        self.content = content
        self.settings = settings
        self.catalog = catalog
        self.where = where
        self.out = Compiled()
        self.counter = 0

    def error(self, path: str, message: str) -> None:
        self.out.errors.append(f"{self.where}: {path}: {message}")

    def size_error(self, path: str, message: str) -> None:
        if self.check_sizes:
            w, h = self.size
            self.error(path, f"at {w} x {h}: {message}")

    def compile(self, depth: int = 1) -> Compiled:
        w, h = self.size
        if "size" in self.root:
            self.error(self.label, "size has no effect on the root")
        self.node(self.root, self.label, "area", Rect(0, 0, w, h), depth)
        return self.out

    # ---- Data references -------------------------------------------------------------

    def resolve(self, text: str, path: str) -> Binding | None:
        parts = text.split(".")
        root, rest = parts[0], parts[1:]
        if root == "screen":
            if len(rest) != 1 or rest[0] not in SCREEN:
                self.error(path, f"{text}: the screen provides {', '.join('screen.' + k for k in SCREEN)}")
                return None
            node, expr = SCREEN[rest[0]]
            return Binding(node, expr, None, text)
        base, var = {"content": (self.content, "c"), "settings": (self.settings, "s")}.get(root, (None, None))
        if base is None or not rest:
            self.error(path, f"{text}: references start with content., settings. or screen.")
            return None
        node: model.Node = base
        for i, seg in enumerate(rest):
            if isinstance(node, (model.Array, model.Map)):
                self.error(path, f"{text}: {'.'.join([root, *rest[:i]])} is a list; lists need a repeat container (not supported yet)")
                return None
            if not isinstance(node, model.Object):
                self.error(path, f"{text}: {'.'.join([root, *rest[:i]])} has no fields")
                return None
            fields = dict(node.fields)
            if seg not in fields:
                known = ", ".join(fields) or "none"
                self.error(path, f"{text}: no field {seg!r} (fields: {known})")
                return None
            node = fields[seg]
        expr = f"{var}." + ".".join(rest)
        has = f"{var}." + ".".join([*rest[:-1], f"has_{rest[-1]}"]) if node.nullable else None
        return Binding(node, expr, has, text)

    # ---- Conditions ------------------------------------------------------------------

    def condition(self, text: str, path: str) -> str | None:
        m = CONDITION.match(text)
        if not m:
            self.error(path, f"condition {text!r}: use <ref>, <ref> == <value> or <ref> != <value>")
            return None
        ref, op, literal = m.groups()
        b = self.resolve(ref, path)
        if b is None:
            return None
        node = b.node
        if op is None:
            if b.has:
                if isinstance(node, model.Scalar) and node.kind == "string":
                    return f"({b.has} && {b.expr}[0] != '\\0')"
                return b.has
            if isinstance(node, model.Scalar):
                if node.kind == "bool":
                    return b.expr
                if node.kind in ("string", "tz"):
                    return f"({b.expr}[0] != '\\0')"
                return f"({b.expr} != 0)"
            if isinstance(node, model.Array):
                return f"({b.expr}_count > 0)"
            self.error(path, f"condition {text!r}: can't test {ref} for presence")
            return None
        neg = "!" if op == "!=" else ""
        if isinstance(node, model.Enum):
            if literal not in node.values:
                self.error(path, f"condition {text!r}: {literal!r} isn't one of {node.values}")
                return None
            return f"({neg}(strcmp(to_string({b.expr}), {cstr(literal)}) == 0))"
        if isinstance(node, model.Scalar):
            if node.kind == "string":
                return f"({neg}(strcmp({b.expr}, {cstr(literal)}) == 0))"
            if node.kind == "bool" and literal in ("true", "false"):
                return f"({b.expr} {op} {literal})"
            if node.kind in ("int", "int64") and re.fullmatch(r"-?\d+", literal):
                return f"({b.expr} {op} {literal})"
        self.error(path, f"condition {text!r}: can't compare {ref} with {literal!r}")
        return None

    # ---- Nodes -----------------------------------------------------------------------

    def node(self, node: dict[str, Any], path: str, rect_var: str, rect: Rect, depth: int) -> None:
        kinds = [k for k in node if k not in PLACEMENT]
        if len(kinds) != 1:
            self.error(path, f"needs exactly one container or component (has {kinds or 'none'})")
            return
        kind = kinds[0]
        pad = "  " * depth
        conds = []
        if "when" in node:
            c = self.condition(node["when"], f"{path}.when")
            conds.append(c or "false")
        if "unless" in node:
            c = self.condition(node["unless"], f"{path}.unless")
            conds.append(f"!{c}" if c else "false")
        lines = self.out.lines
        if conds:
            lines.append(f"{pad}if ({' && '.join(conds)}) {{")
        else:
            lines.append(f"{pad}{{")
        inner = pad + "  "

        padding = parse_padding(node.get("padding", 0))
        if any(padding):
            var = self.fresh("r")
            lines.append(f"{inner}const Rect {var} = inset({rect_var}, {', '.join(map(str, padding))});")
            rect_var, rect = var, rect.inset(*padding)

        if kind in CONTAINERS:
            children = node[kind]
            if kind == "stack":
                for i, child in enumerate(children):
                    if "size" in child:
                        self.error(f"{path}.stack[{i}]", "size has no effect inside a stack (children share the area)")
                    self.node(child, f"{path}.stack[{i}]", rect_var, rect, depth + 1)
            else:
                horizontal = kind == "row"
                gap = int(node.get("gap", 0))
                sizes = [parse_size(child.get("size", "fill")) for child in children]
                fixed = sum(v for k, v in sizes if k == "px")
                length = rect.w if horizontal else rect.h
                if fixed + gap * (len(children) - 1) > length:
                    self.size_error(path, f"fixed sizes and gaps ({fixed + gap * (len(children) - 1)} px) are more than the {length} px available")
                rects = split(rect, horizontal, gap, sizes)
                var = self.fresh("r")
                sizes_var = self.fresh("sizes")
                cpp_sizes = ", ".join(cpp_size(s) for s in sizes)
                lines.append(f"{inner}static constexpr Size {sizes_var}[] = {{{cpp_sizes}}};")
                lines.append(f"{inner}Rect {var}[{len(children)}];")
                lines.append(f"{inner}split({rect_var}, {'true' if horizontal else 'false'}, {gap}, {sizes_var}, {len(children)}, {var});")
                for i, (child, child_rect) in enumerate(zip(children, rects)):
                    self.node(child, f"{path}.{kind}[{i}]", f"{var}[{i}]", child_rect, depth + 1)
            if "gap" in node and kind == "stack":
                self.error(path, "gap has no effect on a stack")
        else:
            if "gap" in node:
                self.error(path, "gap is for row and column")
            self.component(kind, node[kind], f"{path}.{kind}", rect_var, rect, inner)

        lines.append(f"{pad}}}")

    def component(self, name: str, inputs: Any, path: str, rect_var: str, rect: Rect, pad: str) -> None:
        spec = self.catalog["components"].get(name)
        if spec is None:
            self.error(path, f"no component {name!r} in components.yaml")
            return
        if not isinstance(inputs, dict):
            self.error(path, "a component's inputs are a mapping")
            return
        self.out.components.add(name)
        self.out.rects.append((path, name, rect))

        size = spec.get("size", {})
        if "min" in size:
            mw, mh = size["min"]
            if rect.w < mw or rect.h < mh:
                self.size_error(path, f"{rect.w} x {rect.h} is smaller than {name}'s minimum {mw} x {mh}")

        base = camel(name)
        lines = self.out.lines
        lines.append(f"{pad}{base}Props p;")
        for input_name in inputs:
            if input_name not in spec["inputs"]:
                self.error(f"{path}.{input_name}", f"{name} has no input {input_name!r} (inputs: {', '.join(spec['inputs'])})")
        for input_name, ispec in spec["inputs"].items():
            if input_name not in inputs:
                if ispec.get("required"):
                    self.error(path, f"{name} needs {input_name}")
                continue
            lines += [f"{pad}{line}" for line in self.assign(base, input_name, ispec, inputs[input_name], f"{path}.{input_name}")]
        lines.append(f"{pad}draw_{ident(name)}(canvas, {rect_var}, p, frame);")

    def assign(self, base: str, name: str, spec: dict[str, Any], value: Any, path: str) -> list[str]:
        lines = self.assign_value(base, name, spec, value, path)
        # A nullable input stored by value (not a pointer) has a has_<name> flag to set.
        pointer = spec["type"] in ("string", "tz", "date", "asset")
        if lines and spec.get("nullable") and not pointer and not any(f"p.has_{name}" in line for line in lines):
            lines.append(f"p.has_{name} = true;")
        return lines

    def assign_value(self, base: str, name: str, spec: dict[str, Any], value: Any, path: str) -> list[str]:
        kind = spec["type"]
        target = f"p.{name}"
        if isinstance(value, str) and value.startswith("$") and not value.startswith("$$"):
            b = self.resolve(value[1:], path)
            if b is None:
                return []
            return self.assign_binding(base, name, spec, b, path)
        if isinstance(value, str) and value.startswith("$$"):
            value = value[1:]

        # Literals
        if kind == "bool" and isinstance(value, bool):
            return [f"{target} = {'true' if value else 'false'};"]
        if kind in ("int", "time") and isinstance(value, int) and not isinstance(value, bool):
            lo, hi = spec.get("range", [None, None])
            if lo is not None and not lo <= value <= hi:
                self.error(path, f"{value} is outside {lo}-{hi}")
            lines = [f"{target} = {value};"]
            if spec.get("nullable"):
                lines.append(f"p.has_{name} = true;")
            return lines
        if kind in ("string", "tz", "date") and isinstance(value, str):
            return [f"{target} = {cstr(value)};"]
        if kind == "color" and isinstance(value, str) and COLOR.match(value):
            return [f"{target} = {hex565(value)};  // {value}"]
        if kind == "font" and isinstance(value, str):
            if value not in self.catalog["fonts"]:
                self.error(path, f"font {value!r} isn't one of {self.catalog['fonts']}")
                return []
            return [f"{target} = Font::{constant(value)};"]
        if kind == "enum" and isinstance(value, str):
            if value not in spec["values"]:
                self.error(path, f"{value!r} isn't one of {spec['values']}")
                return []
            return [f"{target} = {base}{camel(name)}::{constant(value)};"]
        self.error(path, f"{value!r} isn't a valid {kind}; to use data, start it with $")
        return []

    def assign_binding(self, base: str, name: str, spec: dict[str, Any], b: Binding, path: str) -> list[str]:
        kind = spec["type"]
        node = b.node
        target = f"p.{name}"
        nullable_ok = spec.get("nullable", False)

        def mismatch() -> list[str]:
            self.error(path, f"${b.ref} is {describe(node)}, but {name} takes {kind}")
            return []

        if isinstance(node, model.Scalar):
            text_kinds = {"string": ("string",), "tz": ("string", "tz"), "date": ("string",)}
            if kind in text_kinds and node.kind in text_kinds[kind]:
                # A null string is empty in the struct; nullable inputs get nullptr instead.
                if b.has and nullable_ok:
                    return [f"{target} = {b.has} ? {b.expr} : nullptr;"]
                return [f"{target} = {b.expr};"]
            if kind == "bool" and node.kind == "bool":
                return [f"{target} = {b.expr};"]
            if kind == "color" and node.kind == "color":
                return [f"{target} = {b.expr};"]
            if kind in ("int", "time") and node.kind in ("int", "int64"):
                if b.has and not nullable_ok:
                    self.error(path, f"${b.ref} can be null, but {name} can't; put it under a when")
                    return []
                if nullable_ok:
                    has = b.has or "true"
                    return [f"p.has_{name} = {has};", f"if (p.has_{name}) {target} = {b.expr};"]
                return [f"{target} = {b.expr};"]
            return mismatch()
        if isinstance(node, model.Enum) and kind == "enum":
            unknown = [v for v in node.values if v not in spec["values"]]
            if unknown and "fallback" not in spec:
                self.error(path, f"${b.ref} can be {unknown}, which {name} doesn't have (and it has no fallback)")
                return []
            enum = f"{base}{camel(name)}"
            return [f"{target} = {snake(enum)}_from(to_string({b.expr}));"]
        if isinstance(node, model.Object) and kind == "asset" and node.shared == "Asset":
            if b.has:
                return [f"{target} = {b.has} ? &{b.expr} : nullptr;"]
            return [f"{target} = &{b.expr};"]
        return mismatch()

    def fresh(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}{self.counter}"


# ---- Helpers ------------------------------------------------------------------------

def parse_size(value: Any) -> tuple[str, int]:
    if isinstance(value, int):
        return ("px", value)
    if value == "fill":
        return ("fill", 1)
    if isinstance(value, dict):
        return ("fill", int(value["fill"]))
    return ("pct", int(str(value).rstrip("%")))


def cpp_size(size: tuple[str, int]) -> str:
    kind, value = size
    return f"{{SizeKind::{ {'px': 'kPx', 'pct': 'kPercent', 'fill': 'kFill'}[kind] }, {value}}}"


def parse_padding(value: Any) -> tuple[int, int, int, int]:
    if isinstance(value, int):
        return (value, value, value, value)
    if len(value) == 2:
        v, h = value
        return (v, h, v, h)
    return tuple(value)  # type: ignore[return-value]


def describe(node: model.Node) -> str:
    if isinstance(node, model.Scalar):
        article = "an" if node.kind[0] in "aeiou" else "a"
        return f"{article} {node.kind}" + (" (or null)" if node.nullable else "")
    return {"Enum": "an enum", "Object": "an object", "Array": "a list", "Map": "a keyed list"}.get(type(node).__name__, "a value")


# ---- Variants by display size -------------------------------------------------------

def match_holds(match: dict[str, int], w: int, h: int) -> bool:
    return (w >= match.get("min_width", 0) and w <= match.get("max_width", 1 << 30)
            and h >= match.get("min_height", 0) and h <= match.get("max_height", 1 << 30))


def match_cpp(match: dict[str, int]) -> str:
    parts = []
    for key, op, side in (("min_width", ">=", "w"), ("max_width", "<=", "w"),
                          ("min_height", ">=", "h"), ("max_height", "<=", "h")):
        if key in match:
            parts.append(f"area.{side} {op} {match[key]}")
    return " && ".join(parts)


def trees(layout: dict[str, Any]) -> list[tuple[str, dict[str, Any], dict[str, int] | None]]:
    """(label, root, match) for every variant, then the root (match None)."""
    out = [(f"variants[{i}].root", v["root"], v["match"]) for i, v in enumerate(layout.get("variants", []))]
    return out + [("root", layout["root"], None)]


def select(layout: dict[str, Any], w: int, h: int) -> tuple[str, dict[str, Any]]:
    """The tree drawn at this size: the first variant that matches, otherwise the root."""
    for label, root, match in trees(layout):
        if match is None or match_holds(match, w, h):
            return label, root
    raise AssertionError("unreachable: the root always matches")


def _models(contract) -> tuple[model.Object, model.Object]:
    content = model.build(contract.data["content"], contract.defs)
    settings = model.Object(fields=[
        (name, model.build(s["schema"], contract.defs, f"settings.{name}"))
        for name, s in contract.device_settings.items()
    ])
    return content, settings


def compile_layout(layout: dict[str, Any], contract, catalog: dict[str, Any], where: str,
                   size: tuple[int, int] | None = None) -> Compiled:
    """The tree drawn at size (default: the reference size), checked at that size."""
    w, h = size or tuple(layout["reference"])
    label, root = select(layout, w, h)
    content, settings = _models(contract)
    return LayoutCompiler(root, label, (w, h), True, content, settings, catalog, where).compile()


def check_layout(layout: dict[str, Any], contract, catalog: dict[str, Any], where: str,
                 sizes: list[tuple[int, int]]) -> list[str]:
    """Every tree's bindings, and the tree drawn at each display size (and the reference
    size) laid out at that size."""
    content, settings = _models(contract)
    errors: list[str] = []
    for label, root, _ in trees(layout):
        errors += LayoutCompiler(root, label, tuple(layout["reference"]), False, content, settings, catalog, where).compile().errors
    for w, h in [tuple(layout["reference"]), *sizes]:
        errors += compile_layout(layout, contract, catalog, where, (w, h)).errors
    unused = [label for label, _, match in trees(layout)
              if match is not None and not any(select(layout, w, h)[0] == label for w, h in sizes)]
    errors += [f"{where}: {label}: no display size in displays.yaml uses this variant" for label in unused]
    return list(dict.fromkeys(errors))


def layout_cpp(layout: dict[str, Any], contract, catalog: dict[str, Any], where: str) -> tuple[list[str], set[str]]:
    """The body of draw(): a branch per variant, then the root."""
    content, settings = _models(contract)
    lines: list[str] = []
    components: set[str] = set()
    for label, root, match in trees(layout):
        compiled = LayoutCompiler(root, label, tuple(layout["reference"]), False,
                                  content, settings, catalog, where).compile(depth=2)
        if compiled.errors:
            raise ValueError("\n".join(compiled.errors))
        components |= compiled.components
        name = next((v.get("name") for v in layout.get("variants", []) if v["root"] is root), None)
        if match is None:
            lines.append("  // The default layout." if layout.get("variants") else "  // The layout.")
            lines.append("  {")
            lines += compiled.lines
            lines.append("  }")
        else:
            lines.append(f"  // {label}{': ' + name if name else ''}")
            lines.append(f"  if ({match_cpp(match)}) {{")
            lines += compiled.lines
            lines.append("    return;")
            lines.append("  }")
    return lines, components
