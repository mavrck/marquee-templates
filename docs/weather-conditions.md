# Weather condition codes

Shared by `weather.today` and `weather.forecast`. The server maps the provider's codes to
this list, so the firmware never sees provider-specific codes and the provider can change.

Each condition comes with a human `label` from the server (≤ 16 characters). Day and
night are handled with a separate `is_day` flag, so `clear` draws a sun by day and a moon
at night, and the label reads "Sunny" or "Clear".

| `condition` | Label examples | Open-Meteo WMO codes | Prototype icon fallback |
|---|---|---|---|
| `clear` | Sunny / Clear | 0 | clear |
| `mostly_clear` | Mostly Sunny / Mostly Clear | 1 | partly cloudy |
| `partly_cloudy` | Partly Cloudy | 2 | partly cloudy |
| `cloudy` | Overcast | 3 | overcast |
| `fog` | Foggy | 45, 48 | fog |
| `drizzle` | Drizzle | 51, 53, 55 | rain |
| `rain` | Light Rain, Rain, Showers | 61, 63, 80, 81 | rain |
| `heavy_rain` | Heavy Rain, Heavy Showers | 65, 82 | rain |
| `freezing_rain` | Freezing Drizzle, Freezing Rain | 56, 57, 66, 67 | rain |
| `snow` | Light Snow, Snow, Snow Grains, Snow Showers | 71, 73, 77, 85, 86 | snow |
| `heavy_snow` | Heavy Snow | 75 | snow |
| `thunderstorm` | Thunderstorm, T-Storm + Hail | 95, 96, 99 | thunder |

The firmware prototype (`weather_arduino`) draws seven icons. A renderer may draw fewer
distinct icons than there are conditions: it uses the fallback column. If a renderer meets
a condition it doesn't know (one added later), it draws `cloudy`.
