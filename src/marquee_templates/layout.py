"""Layouts: a tree of containers and components, fed from a template's content and settings.

    root:
      column:
        - size: 50%              # along the parent: pixels, a percentage, fill or {fill: n}
          padding: [0, 6]        # all, [vertical, horizontal] or [top, right, bottom, left]
          when: content.title    # draw only if present / true / non-empty (a list: all of them)
          text.label:            # a component from components.yaml, with its inputs
            text: $content.title # $ = from data (content, settings, screen, item); else literal
            font: medium

Containers: row, column and stack divide (or share) their area among their children;
choose draws the first child whose conditions hold; repeat draws its `each` once per list
item, and sequence one list item at a time. Inside repeat and sequence, `item` is the
current list item.

Color inputs can name a theme color: $theme.text.muted.

Text inputs can be formats: "{item.response_ms} ms" puts values into the text ("--" for
null; {x:.1f} for one decimal place; {{ and }} for braces).

Compiling a layout checks it against the catalog and the contract, lays it out at the
reference size (to catch regions too small for their component), and writes the C++ that
draws it. The same splitting rules run in C++ (mt::split, mt::cell in mt_types.h), so the
checker's rectangles are the device's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import model
from .names import c_string as cstr, camel, constant, hex565, ident, snake

CONTAINERS = ("row", "column", "stack", "choose", "repeat", "sequence")
PLACEMENT = ("size", "padding", "gap", "when", "unless")
COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
ROOTS = ("content", "settings", "screen", "item")
REF = r"(?:content|settings|screen|item)(?:\.[a-z_][a-z0-9_]*|\[[^\[\]]+\])*"
CONDITION = re.compile(rf"^\s*({REF})\s*(?:(==|!=|>=|<=|>|<)\s*(\S+))?\s*$")
SEGMENT = re.compile(r"\.([a-z_][a-z0-9_]*)|\[([^\[\]]+)\]")
PLACEHOLDER = re.compile(r"\{\{|\}\}|\{([^{}:]+)(?::(\.\d+f))?\}")

# What the screen provides, and where it lives in C++ (the Frame).
SCREEN = {
    "clock_24h": (model.Scalar(kind="bool"), "frame.clock_24h"),
    "timezone_posix": (model.Scalar(kind="tz"), "frame.screen_tz"),
}

# How many characters a value can take in a format.
FORMAT_WIDTH = {"int": 11, "int64": 20, "float": 16}


@dataclass
class Rect:
    x: int
    y: int
    w: int
    h: int

    def inset(self, top: int, right: int, bottom: int, left: int) -> Rect:
        return Rect(self.x + left, self.y + top, max(0, self.w - left - right), max(0, self.h - top - bottom))

    def intersect(self, other: Rect) -> Rect:
        x0, y0 = max(self.x, other.x), max(self.y, other.y)
        x1, y1 = min(self.x + self.w, other.x + other.w), min(self.y + self.h, other.y + other.h)
        return Rect(x0, y0, max(0, x1 - x0), max(0, y1 - y0))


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


def even(area: Rect, horizontal: bool, gap: int, n: int, i: int) -> Rect:
    """The i-th of n equal parts (the last takes the remainder). Mirrors mt::even()."""
    return split(area, horizontal, gap, [("fill", 1)] * n)[i]


def cell(area: Rect, i: int, n: int, columns: int, horizontal: bool, gap: int) -> Rect:
    """Where a repeat draws item i of n: in a line, or in a grid of up to `columns` columns
    filled left to right, then down. Mirrors mt::cell()."""
    if columns <= 0:
        return even(area, horizontal, gap, n, i)
    cols = min(columns, n)
    rows = (n + cols - 1) // cols
    return even(even(area, False, gap, rows, i // cols), True, gap, cols, i % cols)


@dataclass
class Binding:
    node: model.Node
    expr: str              # C++ for the value
    has: str | None        # C++ for "is there a value", when it can be null (includes guard)
    ref: str
    guard: str | None = None   # C++ that must hold before expr can be read (a keyed lookup found its entry)


@dataclass
class Compiled:
    errors: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    components: set[str] = field(default_factory=set)
    sequences: int = 0
    rects: list[tuple[str, str, Rect]] = field(default_factory=list)   # (path, component, rect) at the reference size


def both(*conds: str | None) -> str | None:
    parts = [c for c in conds if c]
    return " && ".join(parts) if parts else None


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
        self.item: model.Node | None = None   # inside repeat / sequence: the list item's model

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
        m = re.fullmatch(r"([a-z_]+)((?:\.[a-z_][a-z0-9_]*|\[[^\[\]]+\])*)", text.strip())
        if not m or m.group(1) not in ROOTS:
            self.error(path, f"{text}: references start with content., settings., screen. or item")
            return None
        root, rest = m.group(1), m.group(2)
        segments = SEGMENT.findall(rest)
        if root == "screen":
            if len(segments) != 1 or segments[0][0] not in SCREEN:
                self.error(path, f"{text}: the screen provides {', '.join('screen.' + k for k in SCREEN)}")
                return None
            node, expr = SCREEN[segments[0][0]]
            return Binding(node, expr, None, text)
        if root == "item":
            if self.item is None:
                self.error(path, f"{text}: item is only defined inside repeat and sequence")
                return None
            node, expr = self.item, "item"
        else:
            if not segments:
                self.error(path, f"{text}: name a field, such as {root}.<field>")
                return None
            node, expr = {"content": (self.content, "c"), "settings": (self.settings, "s")}[root]
        guard: str | None = None
        has: str | None = None
        so_far = root
        for fname, key in segments:
            if key:
                if not isinstance(node, model.Map):
                    self.error(path, f"{text}: {so_far} isn't a keyed list, so it can't be looked up with [...]")
                    return None
                k = self.resolve(key, path)
                if k is None:
                    return None
                if not (isinstance(k.node, model.Scalar) and k.node.kind == "string"):
                    self.error(path, f"{text}: the key {key} must be a string")
                    return None
                found = f"find_entry({expr}, {expr}_count, {k.expr})"
                guard = both(guard, k.guard, f"{found} != nullptr")
                expr = f"{found}->value"
                node = node.value
                has = None
                so_far += f"[{key}]"
                continue
            if isinstance(node, model.Array) and fname == "count":
                expr = f"static_cast<int32_t>({expr}_count)"
                node = model.Scalar(kind="int")
                has = None
                so_far += ".count"
                continue
            if isinstance(node, (model.Array, model.Map)):
                self.error(path, f"{text}: {so_far} is a list; use a repeat or sequence over it, "
                                 f"or {so_far}.count for how many it holds")
                return None
            if not isinstance(node, model.Object):
                self.error(path, f"{text}: {so_far} has no fields")
                return None
            fields = dict(node.fields)
            if fname not in fields:
                known = ", ".join(fields) or "none"
                self.error(path, f"{text}: no field {fname!r} (fields: {known})")
                return None
            child = fields[fname]
            has = f"{expr}.has_{fname}" if child.nullable else None
            expr = f"{expr}.{fname}"
            node = child
            so_far += f".{fname}"
        if has and guard:
            has = f"({guard} && {has})"
        return Binding(node, expr, has, text, guard)

    @staticmethod
    def guarded(b: Binding, expr: str, otherwise: str) -> str:
        """expr, or otherwise when b's lookup found nothing."""
        return f"(({b.guard}) ? ({expr}) : ({otherwise}))" if b.guard else expr

    # ---- Conditions ------------------------------------------------------------------

    def conditions(self, value: Any, path: str) -> list[str]:
        items = value if isinstance(value, list) else [value]
        out = []
        for i, text in enumerate(items):
            c = self.condition(str(text), f"{path}[{i}]" if isinstance(value, list) else path)
            out.append(c or "false")
        return out

    def condition(self, text: str, path: str) -> str | None:
        m = CONDITION.match(text)
        if not m:
            self.error(path, f"condition {text!r}: use <ref>, or <ref> <op> <value or ref> with ==, !=, >=, <=, > or <")
            return None
        ref, op, other = m.groups()
        b = self.resolve(ref, path)
        if b is None:
            return None
        node = b.node
        if op is None:
            return self.presence(b, text, path)
        neg = "!" if op == "!=" else ""
        equality = op in ("==", "!=")
        rhs = None
        if re.fullmatch(REF, other):
            rhs = self.resolve(other, path)
            if rhs is None:
                return None
        if isinstance(node, model.Enum) and rhs is None:
            if not equality:
                self.error(path, f"condition {text!r}: {ref} is an enum; compare it with == or !=")
                return None
            if other not in node.values:
                self.error(path, f"condition {text!r}: {other!r} isn't one of {node.values}")
                return None
            return self.guarded(b, f"{neg}(strcmp(to_string({b.expr}), {cstr(other)}) == 0)", "false")
        if isinstance(node, model.Scalar) and node.kind in ("int", "int64", "float"):
            if rhs is not None:
                if not (isinstance(rhs.node, model.Scalar) and rhs.node.kind in ("int", "int64", "float")):
                    self.error(path, f"condition {text!r}: can't compare a number with {other}")
                    return None
                return f"({both(b.guard, b.has, rhs.guard, rhs.has, f'{b.expr} {op} {rhs.expr}')})"
            if re.fullmatch(r"-?\d+", other):
                return f"({both(b.guard, b.has, f'{b.expr} {op} {other}')})"
        if isinstance(node, model.Scalar) and node.kind == "string" and rhs is None and equality:
            return self.guarded(b, f"{neg}(strcmp({b.expr}, {cstr(other)}) == 0)", "false")
        if isinstance(node, model.Scalar) and node.kind == "bool" and other in ("true", "false") and equality:
            return f"({both(b.guard, b.has, f'{b.expr} {op} {other}')})"
        self.error(path, f"condition {text!r}: can't compare {ref} with {other!r}")
        return None

    def presence(self, b: Binding, text: str, path: str) -> str | None:
        node = b.node
        if b.has:
            if isinstance(node, model.Scalar) and node.kind == "string":
                return f"({b.has} && {b.expr}[0] != '\\0')"
            return b.has
        if isinstance(node, model.Scalar):
            if node.kind == "bool":
                return self.guarded(b, b.expr, "false")
            if node.kind in ("string", "tz"):
                return self.guarded(b, f"{b.expr}[0] != '\\0'", "false")
            return self.guarded(b, f"{b.expr} != 0", "false")
        if isinstance(node, (model.Array, model.Map)):
            return self.guarded(b, f"{b.expr}_count > 0", "false")
        if isinstance(node, model.Object) and b.guard:
            return f"({b.guard})"
        self.error(path, f"condition {text!r}: can't test {b.ref} for presence")
        return None

    # ---- Nodes -----------------------------------------------------------------------

    def node(self, node: dict[str, Any], path: str, rect_var: str, rect: Rect, depth: int,
             chosen: str | None = None) -> None:
        kinds = [k for k in node if k not in PLACEMENT]
        if len(kinds) != 1:
            self.error(path, f"needs exactly one container or component (has {kinds or 'none'})")
            return
        kind = kinds[0]
        pad = "  " * depth
        conds = []
        if chosen:
            conds.append(f"!{chosen}")
        if "when" in node:
            conds += self.conditions(node["when"], f"{path}.when")
        if "unless" in node:
            conds += [f"!({c})" for c in self.conditions(node["unless"], f"{path}.unless")]
        lines = self.out.lines
        lines.append(f"{pad}if ({' && '.join(conds)}) {{" if conds else f"{pad}{{")
        inner = pad + "  "
        if chosen:
            lines.append(f"{inner}{chosen} = true;")

        padding = parse_padding(node.get("padding", 0))
        if any(padding):
            var = self.fresh("r")
            lines.append(f"{inner}const Rect {var} = inset({rect_var}, {', '.join(map(str, padding))});")
            rect_var, rect = var, rect.inset(*padding)

        if "gap" in node and kind not in ("row", "column", "repeat"):
            self.error(path, "gap is for row, column and repeat")

        if kind in ("stack", "choose"):
            flag = None
            if kind == "choose":
                flag = self.fresh("chosen")
                lines.append(f"{inner}bool {flag} = false;")
            for i, child in enumerate(node[kind]):
                if "size" in child:
                    self.error(f"{path}.{kind}[{i}]", f"size has no effect inside a {kind} (children share the area)")
                self.node(child, f"{path}.{kind}[{i}]", rect_var, rect, depth + 1, flag)
            if flag:
                lines.append(f"{inner}(void){flag};")
        elif kind in ("row", "column"):
            self.line_container(kind, node, path, rect_var, rect, depth)
        elif kind == "repeat":
            self.repeat(node, path, rect_var, rect, depth)
        elif kind == "sequence":
            self.sequence(node, path, rect_var, rect, depth)
        else:
            self.component(kind, node[kind], f"{path}.{kind}", rect_var, rect, inner)

        lines.append(f"{pad}}}")

    def line_container(self, kind: str, node: dict[str, Any], path: str, rect_var: str, rect: Rect, depth: int) -> None:
        inner = "  " * (depth + 1)
        lines = self.out.lines
        children = node[kind]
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

    def list_binding(self, spec: Any, path: str) -> Binding | None:
        if not isinstance(spec, dict):
            self.error(path, "needs items and each")
            return None
        items = spec.get("items")
        if not (isinstance(items, str) and items.startswith("$")):
            self.error(path, "items must reference a list, such as $content.days")
            return None
        if self.item is not None:
            self.error(path, "a repeat or sequence can't be inside another one")
            return None
        b = self.resolve(items[1:], f"{path}.items")
        if b is None:
            return None
        if not isinstance(b.node, model.Array):
            self.error(f"{path}.items", f"{items} isn't a list")
            return None
        if b.guard:
            self.error(f"{path}.items", "a list can't come from a keyed lookup")
            return None
        if "each" not in spec:
            self.error(path, "needs each: the node drawn for an item")
            return None
        return b

    def repeat(self, node: dict[str, Any], path: str, rect_var: str, rect: Rect, depth: int) -> None:
        spec = node["repeat"]
        path = f"{path}.repeat"
        b = self.list_binding(spec, path)
        if b is None:
            return
        horizontal = spec.get("direction", "row") == "row"
        columns = int(spec.get("columns", 0))
        limit = min(int(spec.get("max", b.node.capacity)), b.node.capacity)
        gap = int(node.get("gap", 0))
        inner = "  " * (depth + 1)
        n, i = self.fresh("n"), self.fresh("i")
        lines = self.out.lines
        lines.append(f"{inner}uint8_t {n} = {b.expr}_count;")
        lines.append(f"{inner}if ({n} > {limit}) {n} = {limit};")
        lines.append(f"{inner}for (uint8_t {i} = 0; {i} < {n}; {i}++) {{")
        lines.append(f"{inner}  const auto& item = {b.expr}[{i}];")
        lines.append(f"{inner}  (void)item;")
        cell_var = self.fresh("r")
        lines.append(f"{inner}  const Rect {cell_var} = cell({rect_var}, {i}, {n}, {columns}, {'true' if horizontal else 'false'}, {gap});")
        # Sizes are checked with the most items there can be.
        most = max(1, limit)
        self.item = b.node.item
        self.node(spec["each"], f"{path}.each", cell_var, cell(rect, 0, most, columns, horizontal, gap), depth + 2)
        self.item = None
        lines.append(f"{inner}}}")

    def int_value(self, value: Any, path: str, what: str) -> str | None:
        """C++ for an int that's a literal or a binding that can't be missing."""
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        if isinstance(value, str) and value.startswith("$"):
            b = self.resolve(value[1:], path)
            if b is None:
                return None
            if not (isinstance(b.node, model.Scalar) and b.node.kind in ("int", "int64")):
                self.error(path, f"{value} isn't a whole number, but {what} must be")
                return None
            if b.has or b.guard:
                self.error(path, f"{value} can be missing, but {what} can't")
                return None
            return b.expr
        self.error(path, f"{value!r}: {what} is a whole number or a $reference")
        return None

    def sequence(self, node: dict[str, Any], path: str, rect_var: str, rect: Rect, depth: int) -> None:
        spec = node["sequence"]
        path = f"{path}.sequence"
        b = self.list_binding(spec, path)
        if b is None:
            return
        self.out.sequences += 1
        inner = "  " * (depth + 1)
        lines = self.out.lines
        each, duration, step = self.fresh("each"), self.fresh("duration"), self.fresh("step")
        transition = spec.get("transition", "cut")

        self.item = b.node.item
        dur = self.int_value(spec.get("duration_s"), f"{path}.duration_s", "duration_s")
        self.item = None
        tms = self.int_value(spec.get("transition_ms", 0), f"{path}.transition_ms", "transition_ms")
        if dur is None or tms is None:
            return

        area = self.fresh("step_area")
        lines.append(f"{inner}auto {duration} = [&](const auto& item) -> uint32_t {{")
        lines.append(f"{inner}  (void)item;")
        lines.append(f"{inner}  const int64_t seconds = {dur};")
        lines.append(f"{inner}  return seconds > 0 ? static_cast<uint32_t>(seconds) * 1000u : 1000u;")
        lines.append(f"{inner}}};")
        lines.append(f"{inner}auto {each} = [&](const auto& item, const Rect& {area}, const Frame& frame) {{")
        lines.append(f"{inner}  (void)item;")
        lines.append(f"{inner}  (void)frame;")
        self.item = b.node.item
        self.node(spec["each"], f"{path}.each", area, rect, depth + 2)
        self.item = None
        lines.append(f"{inner}}};")
        lines.append(f"{inner}const uint8_t {step}_n = {b.expr}_count;")
        lines.append(f"{inner}if ({step}_n > 0) {{")
        lines.append(f"{inner}  const Step {step} = sequence_step({step}_n, frame.elapsed_ms, "
                     f"{'true' if spec.get('loop') else 'false'}, [&](uint8_t k) {{ return {duration}({b.expr}[k]); }});")
        if transition == "slide_up":
            lines += [f"{inner}  {line}" for line in (
                f"const uint32_t {step}_ms = static_cast<uint32_t>({tms});",
                f"if ({step}.has_previous && {step}.elapsed_ms < {step}_ms) {{",
                f"  // Sliding up: the old item leaves through the top as the new one comes in below.",
                f"  const int32_t off = static_cast<int32_t>(static_cast<int64_t>({rect_var}.h) * {step}.elapsed_ms / {step}_ms);",
                f"  Frame old_frame = frame;",
                f"  old_frame.clip = intersect(frame.clip, {rect_var});",
                f"  old_frame.elapsed_ms = {step}.previous_elapsed_ms;",
                f"  Frame new_frame = old_frame;",
                f"  new_frame.elapsed_ms = {step}.elapsed_ms;",
                f"  Rect old_area = {rect_var};",
                f"  old_area.y = static_cast<int16_t>(old_area.y - off);",
                f"  Rect new_area = {rect_var};",
                f"  new_area.y = static_cast<int16_t>(new_area.y + {rect_var}.h - off);",
                f"  {each}({b.expr}[{step}.previous], old_area, old_frame);",
                f"  {each}({b.expr}[{step}.index], new_area, new_frame);",
                f"}} else {{",
                f"  Frame step_frame = frame;",
                f"  step_frame.elapsed_ms = {step}.elapsed_ms;",
                f"  {each}({b.expr}[{step}.index], {rect_var}, step_frame);",
                f"}}",
            )]
        else:
            lines += [f"{inner}  {line}" for line in (
                f"(void)({tms});",
                f"Frame step_frame = frame;",
                f"step_frame.elapsed_ms = {step}.elapsed_ms;",
                f"{each}({b.expr}[{step}.index], {rect_var}, step_frame);",
            )]
        lines.append(f"{inner}}}")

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
        prelude: list[str] = []
        body: list[str] = []
        for input_name in inputs:
            if input_name not in spec["inputs"]:
                self.error(f"{path}.{input_name}", f"{name} has no input {input_name!r} (inputs: {', '.join(spec['inputs'])})")
        for input_name, ispec in spec["inputs"].items():
            if input_name not in inputs:
                if ispec.get("required"):
                    self.error(path, f"{name} needs {input_name}")
                continue
            for line in self.assign(base, input_name, ispec, inputs[input_name], f"{path}.{input_name}"):
                (body if line.startswith(("p.", "if (")) else prelude).append(line)
        lines += [f"{pad}{line}" for line in prelude]
        lines.append(f"{pad}{base}Props p;")
        lines += [f"{pad}{line}" for line in body]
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
        if isinstance(value, str) and value.startswith("$theme."):
            if kind != "color":
                self.error(path, f"{value}: theme references are colors, but {name} takes {kind}")
                return []
            return [f"{target} = theme::{constant(value[len('$theme.'):])};"]
        if isinstance(value, str) and value.startswith("$") and not value.startswith("$$"):
            b = self.resolve(value[1:], path)
            if b is None:
                return []
            return self.assign_binding(base, name, spec, b, path)
        if isinstance(value, str) and value.startswith("$$"):
            value = value[1:]
        elif isinstance(value, str) and kind == "string" and PLACEHOLDER.search(value):
            return self.format(name, value, path)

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

    def format(self, name: str, text: str, path: str) -> list[str]:
        """A text built from values: a TextBuf filled before the props, then pointed at."""
        buf = self.fresh("text")
        adds: list[str] = []
        capacity = 1
        pos = 0
        for m in PLACEHOLDER.finditer(text):
            literal = text[pos:m.start()]
            pos = m.end()
            escaped = m.group(0) in ("{{", "}}")
            if escaped:
                literal += m.group(0)[0]
            if literal:
                adds.append(f"{buf}.add({cstr(literal)});")
                capacity += len(literal)
            if escaped:
                continue
            ref, decimals = m.group(1).strip(), m.group(2)
            b = self.resolve(ref, path)
            if b is None:
                return []
            node = b.node
            has = b.has or (f"({b.guard})" if b.guard else "true")
            is_float = isinstance(node, model.Scalar) and node.kind == "float"
            if decimals and not is_float:
                self.error(path, f"{{{ref}:{decimals}}}: decimal places are for numbers with a fraction")
                return []
            if isinstance(node, model.Enum):
                adds.append(f"{buf}.add({self.guarded(b, f'to_string({b.expr})', 'nullptr')});")
                capacity += max(len(v) for v in node.values)
            elif isinstance(node, model.Scalar) and node.kind in ("string", "tz"):
                value = f"{b.has} ? {b.expr} : nullptr" if b.has else self.guarded(b, b.expr, "nullptr")
                adds.append(f"{buf}.add({value});")
                capacity += max(node.capacity or 64, 2)
            elif isinstance(node, model.Scalar) and node.kind in ("int", "int64"):
                adds.append(f"{buf}.add_int({has}, {self.guarded(b, f'static_cast<int64_t>({b.expr})', '0')});")
                capacity += FORMAT_WIDTH[node.kind]
            elif is_float:
                places = int(decimals[1:-1]) if decimals else 0
                adds.append(f"{buf}.add_float({has}, {self.guarded(b, b.expr, '0.0f')}, {places});")
                capacity += FORMAT_WIDTH["float"]
            else:
                self.error(path, f"{{{ref}}}: {describe(node)} can't go in a text")
                return []
        tail = text[pos:]
        if tail:
            adds.append(f"{buf}.add({cstr(tail)});")
            capacity += len(tail)
        return [f"TextBuf<{capacity}> {buf};", *adds, f"p.{name} = {buf}.c_str();"]

    def assign_binding(self, base: str, name: str, spec: dict[str, Any], b: Binding, path: str) -> list[str]:
        kind = spec["type"]
        node = b.node
        target = f"p.{name}"
        nullable_ok = spec.get("nullable", False)

        def mismatch() -> list[str]:
            self.error(path, f"${b.ref} is {describe(node)}, but {name} takes {kind}")
            return []

        def guard(lines: list[str]) -> list[str]:
            if b.guard and lines:
                return [f"if ({b.guard}) {{ {' '.join(lines)} }}"]
            return lines

        if isinstance(node, model.Scalar):
            text_kinds = {"string": ("string",), "tz": ("string", "tz"), "date": ("string",)}
            if kind in text_kinds and node.kind in text_kinds[kind]:
                # A null string is empty in the struct; nullable inputs get nullptr instead.
                if b.has and nullable_ok:
                    return [f"{target} = {b.has} ? {b.expr} : nullptr;"]
                return guard([f"{target} = {b.expr};"])
            if kind == "bool" and node.kind == "bool":
                return guard([f"{target} = {b.expr};"])
            if kind == "color" and node.kind == "color":
                return guard([f"{target} = {b.expr};"])
            if kind in ("int", "time") and node.kind in ("int", "int64"):
                if (b.has or b.guard) and not nullable_ok:
                    self.error(path, f"${b.ref} can be missing, but {name} can't; put it under a when")
                    return []
                if nullable_ok:
                    has = b.has or (f"({b.guard})" if b.guard else "true")
                    return [f"p.has_{name} = {has};", f"if (p.has_{name}) {target} = {b.expr};"]
                return [f"{target} = {b.expr};"]
            return mismatch()
        if isinstance(node, model.Enum) and kind == "enum":
            unknown = [v for v in node.values if v not in spec["values"]]
            if unknown and "fallback" not in spec:
                self.error(path, f"${b.ref} can be {unknown}, which {name} doesn't have (and it has no fallback)")
                return []
            enum = f"{base}{camel(name)}"
            return guard([f"{target} = {snake(enum)}_from(to_string({b.expr}));"])
        if isinstance(node, model.Object) and kind == "asset" and node.shared == "Asset":
            has = b.has or (f"({b.guard})" if b.guard else None)
            if has:
                return [f"{target} = {has} ? &{b.expr} : nullptr;"]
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


def layout_cpp(layout: dict[str, Any], contract, catalog: dict[str, Any], where: str) -> tuple[list[str], set[str], bool]:
    """The body of draw(): a branch per variant, then the root. Also the components used,
    and whether any tree has a sequence (which changes over time)."""
    content, settings = _models(contract)
    lines: list[str] = []
    components: set[str] = set()
    sequences = False
    for label, root, match in trees(layout):
        compiled = LayoutCompiler(root, label, tuple(layout["reference"]), False,
                                  content, settings, catalog, where).compile(depth=2)
        if compiled.errors:
            raise ValueError("\n".join(compiled.errors))
        components |= compiled.components
        sequences = sequences or compiled.sequences > 0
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
    return lines, components, sequences
