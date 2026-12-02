# marquee-templates

The template definitions for [Marquee](https://github.com/mavrck/marquee-api), an LED matrix
display driven by a REST API, and the generators that turn them into code for both sides:

- **[marquee-api](https://github.com/mavrck/marquee-api)** (Laravel) uses the **contracts**:
  what each template's settings and content look like.
- **The firmware** (ESP32, Arduino) uses the contracts plus the **component catalog** and a
  **theme**, and draws each template from components.

Both pin a release tag of this repository, so they always agree on what a template is.

## What's here

```
components.yaml          the component catalog: every drawing piece a layout can use
themes/default.yaml      colors, fonts and the temperature scale
displays.yaml            the display sizes the templates are drawn for: 64 x 64 to 256 x 64, and 128 x 128
shared/types.yaml        types every contract can use (DisplayText, Color, Asset, ...)
templates/
  <key>/v<n>/
    contract.yaml        settings (and which go to the device) and the content schema
    layout.yaml          how the firmware draws it from components (not every template has one yet)
    examples/*.json      example content, checked against the contract
schema/                  the shapes of the files above
previews/                each layout drawn with each example, per display size, committed
generated/               the generators' output, committed with each change
  json/templates.json    every contract in one file, schemas resolved
  cpp/                   structs, ArduinoJson parsers, component props, theme
src/marquee_templates/   the checker and generators (Python)
tests/                   including compiling the generated C++ on a desktop computer
docs/                    reference shared by several templates
```

| Template | Shows | Used for |
|---|---|---|
| `weather.today@1` | Current conditions, high and low, sunrise or sunset, a rotating detail line | playlist |
| `weather.forecast@1` | Five or seven days, one column each | playlist |
| `news.headlines@1` | Headlines with source logos, timed by the server | playlist |
| `clock.cities@1` | The time in one to four cities, analog or digital | playlist |
| `monitor.site@1` | Up or down and response time for up to eight websites | playlist |
| `message.scroll@1` | Your own text scrolling across, with an optional title | playlist |
| `alert@1` | A title and message in a strong color | interruptions |

## Contracts and presentation

Each template has two parts:

| Part | What | Who uses it | Change it in a fork? |
|---|---|---|---|
| **Contract** (`contract.yaml`) | Settings, defaults, which settings go to the device, the content schema, the version | API and firmware | Only with a matching API change: the API builds content from it |
| **Presentation** (layout, theme) | Which components go where, fed by which fields; colors and fonts | Firmware only | Yes: the API never sees it |

So a fork can restyle or rearrange every template without touching the API: add a theme
under `themes/`, or change a template's `layout.yaml`.

### A contract

```yaml
schema: 1
key: message.scroll
version: 1                  # bump when the content or device settings change incompatibly
name: Scrolling message
description: Your own text scrolling across the display, with an optional title above it.
use: playlist               # or interruption

settings:                   # everything a slide stores
  text:
    device: false           # server config: never sent to the device
    default: ''
    schema: { type: string, minLength: 1, maxLength: 500 }
  speed_px_s:
    device: true            # sent in the playlist; the firmware gets it in a Settings struct
    default: 40
    schema: { type: integer, minimum: 10, maximum: 120 }

content:                    # JSON Schema (2020-12) for the view's content
  type: object
  required: [title, text]
  properties:
    text: { $ref: '#/$defs/DisplayText', minLength: 1, maxLength: 500 }
    ...
```

The firmware has no memory to spare for content of unknown size, so every string and list
in the content and device settings needs a limit: `maxLength` / `maxItems`, or
`x-capacity` where the API sets none (the firmware keeps that many and ignores the rest).
Enums can name an `x-fallback` for values the firmware doesn't know yet.

A default must be valid, or empty (`null`, `''`, `[]`) where the person has to fill it in.
Device settings always need a valid default, because the firmware relies on it.

Some rules can't be written as JSON Schema, such as "a news source must belong to the
slide's owner" or "max_s at least min_s". The API keeps checking those itself.

### The component catalog

`components.yaml` is the spec the firmware implements, as `openapi.yaml` is for the API.
For each component the generator writes a props struct and declares a draw function:

```cpp
struct ClockAnalogProps {
  const char* tz = nullptr;
  bool second_hand = false;
  uint16_t face_color = theme::kClockFace;
  ...
};
void draw_clock_analog(Canvas& canvas, const Rect& area, const ClockAnalogProps& props, const Frame& frame);
```

The firmware defines the function. A layout that uses a component the firmware hasn't
implemented fails to link, naming that function, instead of failing on the device.

To add a component: add it to the catalog here, release, then implement it in the firmware.

### Layouts

A layout is a tree of containers and components from the catalog, fed from the
template's content and device settings:

```yaml
schema: 1
template: alert@1
reference: [256, 64]          # the size the checker lays it out at; sizes are relative, so it stretches

root:
  row:
    - size: 6                 # along the parent: pixels, a percentage, fill (the default) or {fill: <weight>}
      bar.color:
        color: $content.color # $ = from data: content., settings., screen. (clock_24h, timezone_posix) or item.
    - padding: [0, 0, 0, 6]   # all, [vertical, horizontal] or [top, right, bottom, left]
      stack:                  # children share the area; use when / unless to pick one
        - when: content.message          # present, true or non-empty; or a comparison (below)
          column:
            - size: 50%
              text.scroll: { text: $content.title, mode: overflow, align: left, font: large, color: $content.color }
            - size: 50%
              text.scroll: { text: $content.message, mode: overflow, align: left, font: medium }
        - unless: content.message
          text.wrap: { text: $content.title, font: xlarge, min_font: small, max_lines: 2, color: $content.color }
```

The containers:

| | |
|---|---|
| `row`, `column` | Divide the area side by side or top to bottom, by each child's `size`, with an optional `gap` |
| `stack` | Children drawn over each other in the same area |
| `choose` | The first child whose conditions hold (a child without `when` always does) |
| `repeat` | `each` once per item of a list, the area divided evenly: in a row (the default), a `column`, or a grid of up to `columns` columns; `max` caps how many |
| `sequence` | `each` for one item at a time, each for its `duration_s`, then holding the last (or `loop: true`); `transition: slide_up` slides the next one in over `transition_ms` |

Inside `repeat` and `sequence`, `item` is the current item:

```yaml
repeat:
  items: $content.days
  max: 5
  each:
    column:
      - size: 9
        choose:
          - when: [item.is_today, settings.highlight_today]   # a list: all of them
            text.label: { text: $item.label, color: $theme.accent }
          - text.label: { text: $item.label, color: $theme.text.secondary }
      - weather.icon: { condition: $item.condition }
      - size: 9
        when: item.precip_chance >= settings.precip_min_pct  # ==, !=, >=, <=, >, < with a value or another ref
        text.label: { text: '{item.precip_chance}%' }       # a format: values in braces, -- for null
```

A list's `.count` is how many it holds, for conditions such as `content.cities.count >= 4`.
A keyed list is looked up with brackets: `$content.sources[item.source].logo`. When there's
no such entry, the input keeps its default (and a condition on it doesn't hold). Color
inputs can name a theme color, `$theme.text.muted`, which every theme must have. Formats
can give decimal places, `{content.today.precip_total:.1f}`; `{{` and `}}` are braces.

A layout can have **variants** for other display sizes. Each has a `match` on the display's
size (`min_width`, `max_width`, `min_height`, `max_height`) and its own `root`; the first
that matches is drawn, otherwise the default `root`:

```yaml
variants:
  - name: One panel
    match: { max_width: 64 }          # 64 x 64: the color bar runs across the top instead
    root:
      column:
        - size: 4
          bar.color: { color: $content.color }
        - ...
  - name: Square
    match: { min_height: 128 }        # 128 x 128
    root: ...
```

Text components can **fit their text**: with a `min_font`, they step down from `font` to
`min_font` until it fits (the rules are at the top of `components.yaml`), so the same
layout works on two panels and on four.

Anything without `$` is a literal (`font: medium`, `align: left`; `$$` for a literal `$`).
Inputs a layout leaves out take the catalog's default or the theme's color. Conditions are
deliberately small: anything more belongs in a component. YAML anchors (`&city`, `*city`,
`<<: *headlines`) are a handy way to share parts between a layout's variants.

The checker lays every layout out at its reference size and at every size in
`displays.yaml` (with the variant drawn at each), and reports unknown components or
inputs, missing required inputs, references to fields that don't exist, bindings of the
wrong type (including a value that can be null going to an input that can't), literals
out of range, regions smaller than their component's minimum (inside a `repeat`, with as
many items as the list can hold), theme colors a theme lacks, and variants no display size
uses. Rows, columns and repeats are divided the same way in Python and C++ (`mt::split`,
`mt::cell`), and a test checks the two agree.

### Themes

A theme is colors (any tree of names), the font for each role in the catalog (`tiny` to
`huge`: Adafruit GFX font names, or `null` for the built-in 5 × 7 font) and the
temperature color scale. Component inputs name a theme color as their default
(`theme: clock.face`). A device setting from the playlist, such as `accent_day`, wins over
the theme.

## Generated code

### C++ (`generated/cpp/`)

| File | What |
|---|---|
| `mt_types.h` | `Canvas`, `Rect`, `Frame`, `Font`, parse helpers, layout helpers (`split`, `cell`, `sequence_step`, `TextBuf`), the sine table components draw angles with (`isin`, from `sine.py`), shared types (`Asset`, `Location`, `WeatherCondition`) |
| `mt_<template>_v<n>.h` | In `mt::<template>_v<n>`: `Content` and `Settings` structs (settings with their defaults), `parse(JsonVariantConst, …)` for each, `kKey` / `kVersion` / `kRef` |
| `mt_templates.h` | Every template header, and `kTemplates[]` |
| `mt_components.h` | Props structs, `draw_*()` declarations and `k…Info` (redraw behavior) per component |
| `mt_<template>_v<n>_layout.h` | For templates with a layout: `draw(canvas, area, content, settings, frame)` and `kRedraw` |
| `mt_renderers.h` | `kRenderers[]`: each template with a layout, type-erased for the player (sizes, `reset`, `parse_content`, `parse_settings`, `draw`, `redraw`); `find_renderer(key, version)`; `kSupportedTemplates`, the `X-Matrix-Templates` header |
| `themes/<name>/mt_theme.{h,cpp}` | Theme colors as RGB565 constants, `font(role)`, `temperature_color()` |

The firmware copies the top-level files and one theme's files into a single folder; they
include each other by bare name. They need ArduinoJson 7 and Adafruit GFX.

Parsing is forgiving, as the API expects of devices: unknown fields are ignored, a missing
or malformed field keeps its default, unknown enum values become their fallback (or
`kUnknown`), and nullable fields get a `has_<name>` flag.

Structs have fixed sizes. Most are small, but `news_headlines_v1::Content` is about 14 KB,
so allocate content in PSRAM, not on the stack.

### JSON (`generated/json/templates.json`)

Every contract in one file with its settings and content schemas resolved, plus the
component list. The API can validate slide settings and test its content against it
without the Python tools.

## Working on it

Needs Python 3.12 or later. With [uv](https://docs.astral.sh/uv/):

```sh
uv run marquee-templates check      # check every definition file
uv run marquee-templates generate   # rewrite generated/ (checks first)
uv run --extra dev pytest           # tests
```

Or with plain pip:

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/marquee-templates generate
.venv/bin/pytest
```

`previews/` holds a PNG of every layout with every example, at every size in
`displays.yaml`, named `<template>-<example>-<W>x<H>.png`. Each shows the display as
LEDs, drawn with the firmware's real fonts and the same row and column splitting as the
generated C++, and the layout's regions underneath. Components are drawn by the rules in
`components.yaml`, at a moment 6 seconds after the item started (where scrolling text is
then, which headline shows, and so on), at 2026-11-28 02:42:05 UTC (9:42 PM in
Cincinnati), on a screen in US Eastern time with a 12-hour clock.

An example can come with device settings, `examples/<name>.settings.json` (such as
`{"style": "analog"}`), and with the bitmaps its assets refer to,
`examples/assets/<hash>.rgb565le`. The logo in the news example is a stand-in.

Next to each PNG, a JSON file holds what it was drawn from (template, size, moment,
content, settings, logos) and the lit LEDs as rows of letters, one letter per color. The firmware's tests
draw the same thing with its own components and check every pixel matches, so the
previews show what the panels will. Redraw them after
changing a layout, an example, the theme or `displays.yaml` (needs the `preview` extra and
the Adafruit GFX library, found like the C++ test's):

```sh
uv run --extra preview marquee-templates preview                 # rewrite previews/ (and remove PNGs nothing produces)
uv run --extra preview marquee-templates preview --size 128x32   # try another size, without adding it to displays.yaml
```

Each PNG stores a fingerprint of what it shows (every lit LED, every region and its
inputs). CI redraws them and fails if a fingerprint differs or a PNG is missing or left
over, so the committed previews always match what the layouts draw.

Commit `generated/` and `previews/` with the change that produced them; CI fails if either is out of date. The
C++ test compiles the generated code on your computer with ArduinoJson and Adafruit GFX
from the Arduino IDE's libraries folder (or `ARDUINOJSON_DIR` / `ADAFRUIT_GFX_DIR`), and is
skipped if they aren't there.

### Forking

1. Fork this repository.
2. Change the presentation: add or edit a theme, or the layouts. Keep the contracts as they
   are unless you also run your own API.
3. `marquee-templates generate`, commit, tag.
4. Point the firmware's `marquee.config.toml` at your fork and tag, pick your theme, build.

## Previews

| | |
|---|---|
| `message.scroll`, with a title | ![](previews/message.scroll-welcome-256x64.png) |
| `message.scroll`, without | ![](previews/message.scroll-no-title-256x64.png) |
| `alert`, title and message | ![](previews/alert-fire-drill-256x64.png) |
| `alert`, title only | ![](previews/alert-title-only-256x64.png) |
| `weather.today`, evening | ![](previews/weather.today-evening-256x64.png) |
| `weather.today`, afternoon | ![](previews/weather.today-afternoon-256x64.png) |
| `weather.forecast` | ![](previews/weather.forecast-three-days-256x64.png) |
| `news.headlines` | ![](previews/news.headlines-two-sources-256x64.png) |
| `clock.cities` | ![](previews/clock.cities-four-cities-256x64.png) |
| `clock.cities`, analog | ![](previews/clock.cities-four-cities-analog-256x64.png) |
| `monitor.site` | ![](previews/monitor.site-three-sites-256x64.png) |

The other sizes are in `previews/`.

## Not here yet

- **`calendar.page` and `text.rotator`** are in the catalog, but no layout uses them yet,
  so the firmware doesn't implement them.
- **PHP** for the API. It may need nothing more than `templates.json`.
- **TypeScript** types for the API's web UI and the previewer.

## License

[MIT](LICENSE).
