// Compiles every generated header and parses each template's examples.
// Run by tests/test_cpp.py; prints one line per check and exits non-zero on a failure.

#include <stdio.h>

#include <fstream>
#include <sstream>
#include <string>

#include <vector>

#include "mt_components.h"
#include "mt_renderers.h"
#include "mt_templates.h"

static int failures = 0;

// What the stub components below were asked to draw.
struct Call {
  std::string component;
  mt::Rect area;
  std::string text;
  uint16_t color;
};
static std::vector<Call> calls;

static bool drew(size_t i, const char* component, mt::Rect r, const char* text = nullptr) {
  if (i >= calls.size()) {
    printf("  missing call %zu (%s)\n", i, component);
    return false;
  }
  const Call& c = calls[i];
  bool ok = c.component == component && c.area.x == r.x && c.area.y == r.y && c.area.w == r.w &&
            c.area.h == r.h && (text == nullptr || c.text == text);
  if (!ok) {
    printf("  call %zu: %s (%d, %d, %d, %d) \"%s\"\n", i, c.component.c_str(), c.area.x, c.area.y,
           c.area.w, c.area.h, c.text.c_str());
  }
  return ok;
}

#define CHECK(cond)                                              \
  do {                                                           \
    if (!(cond)) {                                               \
      printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);     \
      failures++;                                                \
    }                                                            \
  } while (0)

static JsonDocument load(const std::string& path) {
  std::ifstream f(path);
  std::stringstream s;
  s << f.rdbuf();
  JsonDocument doc;
  DeserializationError e = deserializeJson(doc, s.str());
  if (e) {
    printf("FAIL can't read %s: %s\n", path.c_str(), e.c_str());
    failures++;
  }
  return doc;
}

// Every component's draw function, so this file also proves the declarations link. They
// record what they were asked to draw.
namespace mt {
#define STUB(name, Props) \
  void draw_##name(Canvas&, const Rect& area, const Props&, const Frame&) { calls.push_back({#name, area, "", 0}); }
#define TEXT_STUB(name, Props)                                                  \
  void draw_##name(Canvas&, const Rect& area, const Props& p, const Frame&) {   \
    calls.push_back({#name, area, p.text ? p.text : "", p.color});              \
  }
TEXT_STUB(text_label, TextLabelProps)
TEXT_STUB(text_wrap, TextWrapProps)
TEXT_STUB(text_scroll, TextScrollProps)
TEXT_STUB(text_scroll_up, TextScrollUpProps)
void draw_bar_color(Canvas&, const Rect& area, const BarColorProps& p, const Frame&) {
  calls.push_back({"bar_color", area, "", p.color});
}
void draw_text_pair(Canvas&, const Rect& area, const TextPairProps& p, const Frame&) {
  calls.push_back({"text_pair", area, std::string(p.label ? p.label : "") + "|" + (p.value ? p.value : ""), p.color});
}
STUB(text_relative_time, TextRelativeTimeProps)
STUB(text_rotator, TextRotatorProps)
STUB(temperature, TemperatureProps)
STUB(temperature_high_low, TemperatureHighLowProps)
STUB(weather_precip, WeatherPrecipProps)
STUB(weather_icon, WeatherIconProps)
STUB(clock_digital, ClockDigitalProps)
STUB(clock_analog, ClockAnalogProps)
STUB(calendar_page, CalendarPageProps)
STUB(image_asset, ImageAssetProps)
void draw_bar_timer(Canvas&, const Rect& area, const BarTimerProps& p, const Frame& frame) {
  calls.push_back({"bar_timer", area, std::to_string(frame.elapsed_ms), p.color});
}
void draw_status_dot(Canvas&, const Rect& area, const StatusDotProps& p, const Frame&) {
  calls.push_back({"status_dot", area, to_string(p.status), 0});
}
}  // namespace mt

int main(int argc, char** argv) {
  if (argc < 2) {
    printf("usage: parse_examples <templates dir>\n");
    return 2;
  }
  const std::string dir = argv[1];
  using namespace mt;

  {
    namespace t = weather_today_v1;
    auto doc = load(dir + "/weather.today/v1/examples/evening.json");
    auto* c = new t::Content();
    parse(doc.as<JsonVariantConst>(), *c);
    CHECK(strcmp(c->location.name, "CINCINNATI") == 0);
    CHECK(c->units.temp == t::UnitsTemp::kF);
    CHECK(c->units.speed == t::UnitsSpeed::kMph);
    CHECK(c->current.has_temp && c->current.temp == 55);
    CHECK(c->current.condition == WeatherCondition::kClear);
    CHECK(!c->current.is_day);
    CHECK(c->current.wind.dir == t::CurrentWindDir::kE);
    CHECK(c->current.wind.has_gust && c->current.wind.gust == 9);
    CHECK(c->today.has_precip_total && c->today.precip_total == 0.0f);
    CHECK(strcmp(c->today.sunset, "5:14PM") == 0);
    printf("weather.today: content %zu bytes\n", sizeof(t::Content));
    delete c;

    // Device settings: defaults, then a playlist's settings over them.
    t::Settings s;
    CHECK(s.details_count == 3 && s.details[0] == t::Detail::kFeelsLike);
    CHECK(s.accent_day == rgb565(0xFF, 0xAA, 0x28));
    JsonDocument settings;
    deserializeJson(settings, R"({"accent_day":"#00FF00","details":["uv_index","bogus"],"show_clock":false,"new_setting":1})");
    parse(settings.as<JsonVariantConst>(), s);
    CHECK(s.accent_day == rgb565(0, 255, 0));
    CHECK(s.accent_night == rgb565(0xAA, 0x96, 0xFF));  // untouched
    CHECK(s.details_count == 2 && s.details[0] == t::Detail::kUvIndex && s.details[1] == t::Detail::kUnknown);
    CHECK(!s.show_clock);
    CHECK(s.detail_cycle_s == 4);
  }

  {
    namespace t = weather_forecast_v1;
    auto doc = load(dir + "/weather.forecast/v1/examples/three-days.json");
    auto* c = new t::Content();
    parse(doc.as<JsonVariantConst>(), *c);
    CHECK(c->days_count == 3);
    CHECK(c->days[0].is_today && strcmp(c->days[0].label, "TODAY") == 0);
    CHECK(c->days[2].condition == WeatherCondition::kPartlyCloudy);
    CHECK(c->days[1].has_high && c->days[1].high == 52);
    printf("weather.forecast: content %zu bytes\n", sizeof(t::Content));
    delete c;
  }

  {
    namespace t = news_headlines_v1;
    auto doc = load(dir + "/news.headlines/v1/examples/two-sources.json");
    auto* c = new t::Content();
    parse(doc.as<JsonVariantConst>(), *c);
    CHECK(c->sources_count == 2);
    CHECK(c->headlines_count == 3);
    const auto* ars = find_entry(c->sources, c->sources_count, "nws_6vr3d7");
    CHECK(ars && ars->value.has_logo && ars->value.logo.width == 40);
    CHECK(ars && strcmp(ars->value.logo.hash, "9c1e04a7d2b35f60") == 0);
    const auto* cbs = find_entry(c->sources, c->sources_count, "nws_k2m8xq");
    CHECK(cbs && !cbs->value.has_logo);
    CHECK(c->headlines[0].has_published_at && c->headlines[0].published_at == 1795833000);
    CHECK(!c->headlines[2].has_published_at);
    CHECK(c->headlines[0].position.index == 3 && c->headlines[0].display_s == 15);
    printf("news.headlines: content %zu bytes\n", sizeof(t::Content));
    delete c;

    t::Settings s;
    CHECK(s.slide_ms == 700 && s.timer_bar);
  }

  {
    namespace t = clock_cities_v1;
    auto doc = load(dir + "/clock.cities/v1/examples/four-cities.json");
    t::Content c;
    parse(doc.as<JsonVariantConst>(), c);
    CHECK(c.cities_count == 4);
    CHECK(strcmp(c.cities[3].timezone_posix, "JST-9") == 0 && c.cities[3].has_timezone_posix);
    CHECK(c.cities[0].utc_offset_s == -18000);

    t::Settings s;
    CHECK(s.style == t::Style::kDigital);
    JsonDocument settings;
    deserializeJson(settings, R"({"style":"sundial"})");
    parse(settings.as<JsonVariantConst>(), s);
    CHECK(s.style == t::Style::kDigital);  // unknown values fall back
    printf("clock.cities: content %zu bytes\n", sizeof(t::Content));
  }

  {
    namespace t = monitor_site_v1;
    auto doc = load(dir + "/monitor.site/v1/examples/three-sites.json");
    t::Content c;
    parse(doc.as<JsonVariantConst>(), c);
    CHECK(c.sites_count == 3);
    CHECK(c.sites[0].status == t::SiteStatus::kUp && c.sites[0].has_response_ms && c.sites[0].response_ms == 182);
    CHECK(c.sites[1].status == t::SiteStatus::kDown && !c.sites[1].has_response_ms);
    CHECK(c.sites[2].status == t::SiteStatus::kUnknown);
  }

  {
    namespace t = message_scroll_v1;
    t::Content c;
    parse(load(dir + "/message.scroll/v1/examples/welcome.json").as<JsonVariantConst>(), c);
    CHECK(c.has_title && strcmp(c.title, "WELCOME") == 0);
    t::Content n;
    parse(load(dir + "/message.scroll/v1/examples/no-title.json").as<JsonVariantConst>(), n);
    CHECK(!n.has_title && strcmp(n.text, "Happy Friday!") == 0);
    t::Settings s;
    CHECK(s.speed_px_s == 40 && s.text_color == 0xFFFF);
  }

  {
    namespace t = alert_v1;
    t::Content c;
    parse(load(dir + "/alert/v1/examples/fire-drill.json").as<JsonVariantConst>(), c);
    CHECK(c.level == t::Level::kDanger);
    CHECK(c.color == rgb565(0xFF, 0x3B, 0x30));
    CHECK(c.has_message);
    JsonDocument odd;
    deserializeJson(odd, R"({"title":"x","level":"catastrophic"})");
    t::Content u;
    parse(odd.as<JsonVariantConst>(), u);
    CHECK(u.level == t::Level::kInfo);  // unknown levels draw as info
  }

  // Components: defaults come from the catalog and the theme.
  {
    ClockAnalogProps p;
    CHECK(p.face_color == theme::kClockFace && !p.second_hand && p.tz == nullptr);
    WeatherIconProps w;
    CHECK(w.condition == WeatherIconCondition::kCloudy && w.animate);
    CHECK(kTextScrollInfo.redraw.frame_synced && kTextScrollInfo.redraw.animates && !kTextScrollInfo.redraw.ticks);
    CHECK(font(Font::kTiny) == nullptr && font(Font::kLarge) != nullptr);
    CHECK(temperature_color(-10, false) == rgb565(0xAA, 0x6E, 0xFF));
    CHECK(temperature_color(40, true) == rgb565(0xFF, 0x46, 0x28));  // 104 F
  }

  CHECK(kTemplateCount == 7);

  // ---- Layouts: the C++ lays out the same rectangles as the checker (layout.py) ----
  GFXcanvas16 canvas(256, 64);
  const Rect screen{0, 0, 256, 64};
  Frame frame;

  {
    namespace t = message_scroll_v1;
    t::Settings s;
    t::Content titled;
    parse(load(dir + "/message.scroll/v1/examples/welcome.json").as<JsonVariantConst>(), titled);
    calls.clear();
    t::draw(canvas, screen, titled, s, frame);
    CHECK(calls.size() == 2);
    CHECK(drew(0, "text_label", {6, 0, 244, 32}, "WELCOME"));
    CHECK(drew(1, "text_scroll", {0, 32, 256, 32}));
    CHECK(calls.size() == 2 && calls[0].color == s.title_color && calls[1].color == s.text_color);

    t::Content plain;
    parse(load(dir + "/message.scroll/v1/examples/no-title.json").as<JsonVariantConst>(), plain);
    calls.clear();
    t::draw(canvas, screen, plain, s, frame);
    CHECK(calls.size() == 1);
    CHECK(drew(0, "text_scroll", {0, 0, 256, 64}, "Happy Friday!"));
    CHECK(t::kRedraw.frame_synced && !t::kRedraw.ticks);
  }

  {
    namespace t = alert_v1;
    t::Settings s;
    t::Content both;
    parse(load(dir + "/alert/v1/examples/fire-drill.json").as<JsonVariantConst>(), both);
    calls.clear();
    t::draw(canvas, screen, both, s, frame);
    CHECK(calls.size() == 3);
    CHECK(drew(0, "bar_color", {0, 0, 6, 64}));
    CHECK(drew(1, "text_scroll", {12, 0, 244, 32}, "Fire drill"));
    CHECK(drew(2, "text_scroll", {12, 32, 244, 32}, "Fire drill at 2:00. Please leave by the east stairs."));
    CHECK(calls.size() == 3 && calls[0].color == both.color && calls[1].color == both.color);

    t::Content title_only;
    parse(load(dir + "/alert/v1/examples/title-only.json").as<JsonVariantConst>(), title_only);
    calls.clear();
    t::draw(canvas, screen, title_only, s, frame);
    CHECK(calls.size() == 2);
    CHECK(drew(1, "text_wrap", {12, 0, 244, 64}, "Standup in 5 minutes"));

    // One panel: the color bar runs across the top (the "One panel" variant).
    calls.clear();
    t::draw(canvas, Rect{0, 0, 64, 64}, both, s, frame);
    CHECK(drew(0, "bar_color", {0, 0, 64, 4}));
    CHECK(drew(1, "text_scroll", {2, 6, 60, 29}, "Fire drill"));

    // Square: the bar across the top, and the title wraps (the "Square" variant).
    calls.clear();
    t::draw(canvas, Rect{0, 0, 128, 128}, both, s, frame);
    CHECK(drew(0, "bar_color", {0, 0, 128, 6}));
    CHECK(drew(1, "text_wrap", {4, 10, 120, 59}, "Fire drill"));

    // A size no variant matches stretches the default layout.
    calls.clear();
    t::draw(canvas, Rect{0, 0, 128, 32}, both, s, frame);
    CHECK(drew(1, "text_scroll", {12, 0, 116, 16}));
    CHECK(drew(2, "text_scroll", {12, 16, 116, 16}));
  }

  {
    namespace t = monitor_site_v1;
    t::Settings s;
    t::Content c;
    parse(load(dir + "/monitor.site/v1/examples/three-sites.json").as<JsonVariantConst>(), c);
    calls.clear();
    t::draw(canvas, screen, c, s, frame);
    // A row per site (64 / 3 = 21 px, the last 22): dot, name, then the time or DOWN.
    CHECK(calls.size() == 9);
    CHECK(drew(0, "status_dot", {4, 0, 11, 21}, "up"));
    CHECK(drew(2, "text_label", {187, 0, 66, 21}, "182 ms"));
    CHECK(drew(5, "text_label", {187, 21, 66, 21}, "DOWN"));
    CHECK(drew(8, "text_label", {187, 42, 66, 22}, "--"));
    CHECK(calls.size() == 9 && calls[5].color == theme::kStatusDown);

    s.show_response_time = false;
    calls.clear();
    t::draw(canvas, screen, c, s, frame);
    CHECK(drew(2, "text_label", {187, 0, 66, 21}, "UP"));
    CHECK(calls.size() == 9 && calls[2].color == theme::kStatusUp);
  }

  {
    namespace t = news_headlines_v1;
    t::Settings s;
    auto* c = new t::Content();
    parse(load(dir + "/news.headlines/v1/examples/two-sources.json").as<JsonVariantConst>(), *c);
    Frame at;
    at.elapsed_ms = 26500;  // the second headline (15 s, then 12 s), 500 ms before the third
    calls.clear();
    t::draw(canvas, screen, *c, s, at);
    CHECK(calls.size() == 5);
    CHECK(drew(0, "image_asset", {2, 2, 60, 42}));
    CHECK(drew(1, "text_label", {0, 44, 64, 9}, "4/5"));
    CHECK(drew(3, "text_wrap", {66, 2, 186, 58}, "Google ships a smaller Pixel"));
    CHECK(drew(4, "bar_timer", {0, 62, 256, 2}, "11500"));
    CHECK(calls.size() == 5 && calls[4].color == rgb565(0xFF, 0x5A, 0x23));   // the source's accent

    at.elapsed_ms = 27000 + 350;  // half way through the slide to the third: CBS News has no logo
    calls.clear();
    t::draw(canvas, screen, *c, s, at);
    CHECK(calls.size() == 10);
    CHECK(drew(3, "text_wrap", {66, 2 - 32, 186, 58}, "Google ships a smaller Pixel"));
    CHECK(drew(5, "text_wrap", {2, 2 + 32, 60, 42}, "CBS News"));
    CHECK(drew(9, "bar_timer", {0, 62 + 32, 256, 2}, "350"));
    delete c;
  }

  {
    namespace t = weather_forecast_v1;
    t::Settings s;
    auto* c = new t::Content();
    parse(load(dir + "/weather.forecast/v1/examples/three-days.json").as<JsonVariantConst>(), *c);
    calls.clear();
    t::draw(canvas, screen, *c, s, frame);
    // Three days: label, icon, high and low, and the chance of rain only when it's 20% or more.
    CHECK(calls.size() == 11);
    CHECK(drew(0, "text_label", {0, 1, 85, 8}, "TODAY"));
    CHECK(calls.size() == 11 && calls[0].color == theme::kAccent && calls[4].color == theme::kTextSecondary);
    CHECK(drew(2, "temperature_high_low", {1, 46, 83, 9}, ""));
    CHECK(drew(3, "weather_precip", {0, 55, 85, 9}, ""));
    CHECK(drew(10, "weather_precip", {170, 55, 86, 9}, ""));
    delete c;
  }

  // ---- The renderer registry, as the player uses it ----
  {
    CHECK(kRendererCount == 7);
    CHECK(strcmp(kSupportedTemplates,
                 "alert@1, clock.cities@1, message.scroll@1, monitor.site@1, news.headlines@1, "
                 "weather.forecast@1, weather.today@1") == 0);
    CHECK(find_renderer("weather.radar", 1) == nullptr);
    CHECK(find_renderer("news.headlines", 1)->redraw.animates);
    CHECK(find_renderer("alert", 2) == nullptr);
    const Renderer* r = find_renderer("message.scroll", 1);
    CHECK(r != nullptr);
    if (r) {
      void* content = malloc(r->content_size);
      void* settings = malloc(r->settings_size);
      r->reset(content, settings);
      JsonDocument doc;
      deserializeJson(doc, R"({"title":null,"text":"From the registry"})");
      r->parse_content(doc.as<JsonVariantConst>(), content);
      JsonDocument set;
      deserializeJson(set, R"({"speed_px_s":80})");
      r->parse_settings(set.as<JsonVariantConst>(), settings);
      CHECK(static_cast<message_scroll_v1::Settings*>(settings)->speed_px_s == 80);
      calls.clear();
      r->draw(canvas, screen, content, settings, frame);
      CHECK(drew(0, "text_scroll", {0, 0, 256, 64}, "From the registry"));
      CHECK(r->redraw.frame_synced && r->use == Use::kPlaylist);
      free(content);
      free(settings);
    }
  }

  if (failures) {
    printf("%d check(s) failed\n", failures);
    return 1;
  }
  printf("all checks passed\n");
  return 0;
}
