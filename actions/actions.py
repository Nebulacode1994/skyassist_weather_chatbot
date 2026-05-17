import os
import re
import sys
import sqlite3
import requests
from datetime import datetime
from typing import Any, Text, Dict, List, Optional, Tuple
from rasa_sdk import Action, Tracker
from rasa_sdk.executor import CollectingDispatcher
from rasa_sdk.events import SessionStarted, SlotSet, FollowupAction, ActionExecuted, AllSlotsReset

# ══════════════════════════════════════════════════════════════
# ENV / API KEY LOADING
# ══════════════════════════════════════════════════════════════

def _load_dotenv_local() -> None:
    roots = []
    here = os.path.dirname(os.path.abspath(__file__))
    roots += [os.path.dirname(here), here, os.getcwd()]
    seen: set = set()
    for root in roots:
        path = os.path.join(root, ".env")
        if path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip().lstrip("\ufeff")
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    if key and not os.environ.get(key, "").strip():
                        os.environ[key] = val
        except OSError:
            pass

_load_dotenv_local()

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"

# ══════════════════════════════════════════════════════════════
# DICTIONARIES FOR VARIANT SPELLINGS & FUZZY RECOVERY
# ══════════════════════════════════════════════════════════════

GERMANY_STATE_MAP = {
    "germany": "Berlin", "deutschland": "Berlin", "bavaria": "Munich", "bayern": "Munich",
    "saxony": "Dresden", "sachsen": "Dresden", "thuringia": "Erfurt", "thueringen": "Erfurt",
    "thüringen": "Erfurt", "hesse": "Frankfurt", "hessen": "Frankfurt", "lower saxony": "Hanover",
    "niedersachsen": "Hanover", "north rhine-westphalia": "Cologne", "nordrhein-westfalen": "Cologne",
    "rhineland-palatinate": "Mainz", "rheinland-pfalz": "Mainz", "saxony-anhalt": "Magdeburg",
    "sachsen-anhalt": "Magdeburg", "mecklenburg-vorpommern": "Rostock", "schleswig-holstein": "Kiel",
    "saarland": "Saarbrucken", "bremen": "Bremen", "hamburg": "Hamburg", "berlin": "Berlin",
    "brandenburg": "Potsdam", "brandenberg": "Potsdam", "baden-wurttemberg": "Stuttgart",
    "baden-württemberg": "Stuttgart", "baden-wuerttemberg": "Stuttgart",
}

GERMAN_CITY_VARIANTS = {
    "munich": "Munich", "munchen": "Munich", "münchen": "Munich", "muenchen": "Munich",
    "cologne": "Cologne", "koln": "Cologne", "köln": "Cologne", "koeln": "Cologne",
    "frankfurt": "Frankfurt", "frankfort": "Frankfurt", "hamburg": "Hamburg",
    "stuttgart": "Stuttgart", "stutgart": "Stuttgart", "dusseldorf": "Dusseldorf",
    "düsseldorf": "Dusseldorf", "dortmund": "Dortmund", "essen": "Essen",
    "leipzig": "Leipzig", "dresden": "Dresden", "hanover": "Hanover", "hannover": "Hanover",
    "nuremberg": "Nuremberg", "nurnberg": "Nuremberg", "nürnberg": "Nuremberg",
    "bremen": "Bremen", "bonn": "Bonn", "mannheim": "Mannheim", "karlsruhe": "Karlsruhe",
    "mainz": "Mainz", "potsdam": "Potsdam", "erfurt": "Erfurt", "rostock": "Rostock",
}

BERLIN_DISTRICT_VARIANTS = {
    "neukoln": "Neukölln", "neukölln": "Neukölln", "neukoeln": "Neukölln",
    "schoneberg": "Schöneberg", "schöneberg": "Schöneberg", "schoenberg": "Schöneberg",
    "kreuzberg": "Kreuzberg", "kreutzberg": "Kreuzberg", "mitte": "Mitte",
    "charlottenburg": "Charlottenburg", "prenzlauer berg": "Prenzlauer Berg",
    "prenzlauerberg": "Prenzlauer Berg", "friedrichshain": "Friedrichshain",
    "wedding": "Wedding", "moabit": "Moabit", "spandau": "Spandau", "pankow": "Pankow",
}

# ══════════════════════════════════════════════════════════════
# LOCATION & SPELLING HANDLING
# ══════════════════════════════════════════════════════════════

def lookup_location_db(city_name: str) -> Optional[Tuple[str, str]]:
    """Safely searches the local SQLite DB for mapped city alternatives."""
    db_path = os.path.expanduser("~/Documents/locations.db")
    if not os.path.exists(db_path):
        return None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT api_name, display_name FROM locations WHERE input_name = ?",
            (city_name.lower().strip(),)
        )
        result = cursor.fetchone()
        conn.close()
        if result and len(result) >= 2:
            return (str(result[0]), str(result[1]))
    except Exception as e:
        print(f"💥 DB Lookup Notice: {e}", file=sys.stderr)
    return None

def resolve_city_for_api(city: str) -> Tuple[str, str]:
    """Resolves spelling variants cleanly, prioritizing DB without crashing."""
    if not city:
        return "Berlin", "Berlin"
    
    city_lower = str(city).lower().strip()
    city_titled = str(city).strip().title()
    
    # 1. Try DB first
    db_res = lookup_location_db(city_lower)
    if db_res and isinstance(db_res, tuple) and len(db_res) >= 2:
        return db_res[0], db_res[1]
        
    # 2. Try Dictionary fallbacks for typos/spelling corrections
    if city_lower in GERMAN_CITY_VARIANTS:
        target = GERMAN_CITY_VARIANTS[city_lower]
        return target, target
    if city_lower in GERMANY_STATE_MAP:
        target = GERMANY_STATE_MAP[city_lower]
        return target, city_titled
    if city_lower in BERLIN_DISTRICT_VARIANTS:
        target = BERLIN_DISTRICT_VARIANTS[city_lower]
        return f"{target},Berlin", target
        
    # 3. Simple Close Matching for basic typos
    try:
        from difflib import get_close_matches
        all_keys = list(GERMAN_CITY_VARIANTS.keys()) + list(GERMANY_STATE_MAP.keys())
        matches = get_close_matches(city_lower, all_keys, n=1, cutoff=0.80)
        if matches:
            matched_key = matches[0]
            if matched_key in GERMAN_CITY_VARIANTS:
                t = GERMAN_CITY_VARIANTS[matched_key]
                return t, t
            if matched_key in GERMANY_STATE_MAP:
                t = GERMANY_STATE_MAP[matched_key]
                return t, t.title()
    except Exception:
        pass

    return city_titled, city_titled

# ══════════════════════════════════════════════════════════════
# OPEN-METEO WEATHER API (free, no key required)
# ══════════════════════════════════════════════════════════════

# WMO weather interpretation codes → (description, emoji)
WMO_CODES: Dict[int, Tuple[str, str]] = {
    0:  ("Clear sky",               "☀️"),
    1:  ("Mainly clear",            "🌤️"),
    2:  ("Partly cloudy",           "⛅"),
    3:  ("Overcast",                "☁️"),
    45: ("Foggy",                   "🌫️"),
    48: ("Rime fog",                "🌫️"),
    51: ("Light drizzle",           "🌦️"),
    53: ("Moderate drizzle",        "🌦️"),
    55: ("Dense drizzle",           "🌧️"),
    61: ("Slight rain",             "🌧️"),
    63: ("Moderate rain",           "🌧️"),
    65: ("Heavy rain",              "🌧️"),
    71: ("Slight snow",             "🌨️"),
    73: ("Moderate snow",           "❄️"),
    75: ("Heavy snow",              "❄️"),
    77: ("Snow grains",             "❄️"),
    80: ("Slight rain showers",     "🌦️"),
    81: ("Moderate rain showers",   "🌧️"),
    82: ("Violent rain showers",    "⛈️"),
    85: ("Slight snow showers",     "🌨️"),
    86: ("Heavy snow showers",      "🌨️"),
    95: ("Thunderstorm",            "⛈️"),
    96: ("Thunderstorm + hail",     "⛈️"),
    99: ("Thunderstorm + heavy hail","⛈️"),
}

def wmo_description(code: int) -> Tuple[str, str]:
    return WMO_CODES.get(code, ("Unknown conditions", "🌡️"))


def reverse_geocode(lat: float, lon: float) -> Optional[Dict]:
    """Resolves lat/lon to city info via Nominatim (OpenStreetMap). No API key required."""
    try:
        r = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"lat": lat, "lon": lon, "format": "json"},
            headers={"User-Agent": "SkyAssist/1.0"},
            timeout=8,
        )
        r.raise_for_status()
        data = r.json()
        address = data.get("address", {})
        city = (
            address.get("suburb")
            or address.get("city_district")
            or address.get("neighbourhood")
            or address.get("town")
            or address.get("village")
            or address.get("municipality")
            or address.get("city")
            or address.get("county")
        )
        if city:
            city = city.strip().title()
        country_code = address.get("country_code", "").upper()
        if city:
            return {"name": city, "country_code": country_code, "lat": lat, "lon": lon}
    except Exception as e:
        print(f"❌ Reverse geocoding error ({lat},{lon}): {e}", file=sys.stderr)
    return None


def geocode_city(city_name: str) -> Optional[Dict]:
    """Resolves a city name to lat/lon via Open-Meteo Geocoding API."""
    if not city_name:
        return None
    try:
        r = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city_name, "count": 1, "language": "en", "format": "json"},
            timeout=8,
        )
        r.raise_for_status()
        results = r.json().get("results", [])
        if results:
            hit = results[0]
            return {
                "lat":          hit["latitude"],
                "lon":          hit["longitude"],
                "name":         hit.get("name", city_name),
                "country":      hit.get("country", ""),
                "country_code": hit.get("country_code", ""),
                "admin1":       hit.get("admin1", ""),
            }
    except Exception as e:
        print(f"❌ Geocoding error for '{city_name}': {e}", file=sys.stderr)
    return None


def get_open_meteo_weather(lat: float, lon: float) -> Optional[Dict]:
    """Fetches current conditions + 24-hour hourly forecast from Open-Meteo."""
    try:
        r = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude":  lat,
                "longitude": lon,
                "current":   "temperature_2m,apparent_temperature,wind_speed_10m,weather_code,relative_humidity_2m",
                "hourly":    "temperature_2m,weather_code,wind_speed_10m",
                "forecast_days": 1,
                "timezone":  "auto",
                "wind_speed_unit": "kmh",
            },
            timeout=8,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print(f"❌ Open-Meteo error ({lat},{lon}): {e}", file=sys.stderr)
    return None


def extract_weather(data: Optional[Dict]) -> Dict:
    """Unpacks an Open-Meteo response into a flat dict with safe defaults."""
    result: Dict[str, Any] = {
        "temp": "N/A", "feels_like": "N/A", "wind": "N/A",
        "humidity": "N/A", "desc": "Unknown conditions",
        "emoji": "🌡️", "code": None, "temp_val": None,
    }
    if data and "current" in data:
        cur = data["current"]
        try:
            result["temp"]       = f"{round(cur['temperature_2m'])}°C"
            result["feels_like"] = f"{round(cur['apparent_temperature'])}°C"
            result["wind"]       = f"{round(cur['wind_speed_10m'])} km/h"
            result["humidity"]   = f"{cur['relative_humidity_2m']}%"
            result["code"]       = cur["weather_code"]
            result["temp_val"]   = cur["temperature_2m"]
            result["desc"], result["emoji"] = wmo_description(cur["weather_code"])
        except (KeyError, TypeError):
            pass
    return result

def extract_1h_forecast(data: Optional[Dict]) -> Dict:
    """Extracts the weather values predicted 1 hour ahead from Open-Meteo hourly arrays."""
    result: Dict[str, Any] = {
        "temp": "N/A", "wind": "N/A", "desc": "Unknown conditions",
        "emoji": "🌡️", "code": None, "temp_val": None, "wind_val": None,
    }
    if not data or "hourly" not in data:
        return result
    hourly   = data["hourly"]
    h_temps  = hourly.get("temperature_2m", [])
    h_codes  = hourly.get("weather_code", [])
    h_winds  = hourly.get("wind_speed_10m", [])
    idx = min(datetime.now().hour + 1, len(h_temps) - 1)
    try:
        temp_val = h_temps[idx]
        code_val = h_codes[idx] if idx < len(h_codes) else 0
        wind_val = h_winds[idx] if idx < len(h_winds) else None
        desc, emoji = wmo_description(code_val)
        result.update({
            "temp":     f"{round(temp_val)}°C",
            "temp_val": temp_val,
            "desc":     desc,
            "emoji":    emoji,
            "code":     code_val,
        })
        if wind_val is not None:
            result["wind"]     = f"{round(wind_val)} km/h"
            result["wind_val"] = wind_val
    except (IndexError, TypeError):
        pass
    return result


def calc_microclimate_deltas(orig: Dict, dest_1h: Dict) -> Dict[str, Optional[float]]:
    """Returns signed temp and wind deltas: positive = destination hotter/windier."""
    dt = dw = None
    if orig.get("temp_val") is not None and dest_1h.get("temp_val") is not None:
        dt = round(dest_1h["temp_val"] - orig["temp_val"], 1)
    orig_wind_val = _parse_wind_kmh(orig.get("wind", ""))
    if orig_wind_val is not None and dest_1h.get("wind_val") is not None:
        dw = round(dest_1h["wind_val"] - orig_wind_val, 1)
    return {"delta_temp": dt, "delta_wind": dw}


# ══════════════════════════════════════════════════════════════
# AVIATION OPERATIONAL SAFETY ASSESSMENT
# ══════════════════════════════════════════════════════════════

# WMO codes that exceed operational safety thresholds
_STORM_CODES = {95, 96, 99}
_HEAVY_RAIN_CODES = {65, 82}
_SNOW_CODES = {71, 73, 75, 77, 85, 86}
_CRITICAL_CODES = _STORM_CODES | _HEAVY_RAIN_CODES | _SNOW_CODES

_WIND_CAUTION_KMH  = 20   # above this → CAUTION
_WIND_OPTIMAL_KMH  = 15   # below this (both cities) → eligible for OPTIMAL
_CLEAR_CODES       = {0, 1, 2, 3}   # clear sky through overcast — acceptable VFR/IFR


def _parse_wind_kmh(wind_str: str) -> Optional[float]:
    """Extract numeric km/h value from strings like '18 km/h'."""
    try:
        return float(str(wind_str).split()[0])
    except (ValueError, IndexError):
        return None


def aviation_safety_assessment(orig: Dict, dest: Dict, disp_origin: str, disp_dest: str) -> str:
    """
    Evaluates origin + destination weather dicts against aviation safety thresholds.
    Returns a formatted markdown block ready to append to the route report.
    """
    orig_code = orig.get("code")
    dest_code = dest.get("code")
    orig_wind = _parse_wind_kmh(orig.get("wind", ""))
    dest_wind = _parse_wind_kmh(dest.get("wind", ""))

    # ── CRITICAL: thunderstorm, heavy rain, or snow at either end ────────────
    critical_city = None
    if orig_code in _CRITICAL_CODES:
        critical_city = disp_origin
    elif dest_code in _CRITICAL_CODES:
        critical_city = disp_dest

    if critical_city:
        if orig_code in _STORM_CODES or dest_code in _STORM_CODES:
            hazard = "**Thunderstorm activity**"
            risk   = "**convective cells**, **lightning strikes**, and severe turbulence"
        elif orig_code in _SNOW_CODES or dest_code in _SNOW_CODES:
            hazard = "**Active snowfall**"
            risk   = "**runway contamination** and **icing on control surfaces**"
        else:
            hazard = "**Heavy precipitation**"
            risk   = "**low-visibility approach** conditions and **hydroplaning risk**"

        return (
            "\n<hr>\n"
            "🔴 **AVIATION SAFETY BRIEF — CRITICAL**\n"
            "<ul>"
            f"<li>**Hazard:** {hazard} detected near **{critical_city}**</li>"
            f"<li>**Risk:** High probability of {risk}</li>"
            "<li>**ATC Impact:** Expect significant **ground delays**, **holding patterns**, and possible **diversions**</li>"
            "<li>**Recommendation:** 🚨 Verify **NOTAMs**, file alternate destination, and await updated **TAF**/**METAR** before departure</li>"
            "</ul>\n"
        )

    # ── CAUTION: elevated wind speed at either end ────────────────────────────
    caution_city = None
    caution_wind = None
    if orig_wind is not None and orig_wind > _WIND_CAUTION_KMH:
        caution_city, caution_wind = disp_origin, orig_wind
    elif dest_wind is not None and dest_wind > _WIND_CAUTION_KMH:
        caution_city, caution_wind = disp_dest, dest_wind

    if caution_city:
        return (
            "\n<hr>\n"
            "⚠️ **AVIATION SAFETY BRIEF — CAUTION**\n"
            "<ul>"
            f"<li>**Advisory:** Surface winds at **{caution_city}** recorded at **{round(caution_wind)} km/h**</li>"
            "<li>**Risk:** Moderate **Clear Air Turbulence (CAT)** probable during approach and initial climb</li>"
            "<li>**Crosswind:** Verify crosswind component against aircraft **POH** limits before final approach</li>"
            "<li>**Recommendation:** Brief cabin crew for **turbulence**; confirm **wind shear** alerts with tower on first contact</li>"
            "</ul>\n"
        )

    # ── OPTIMAL: low wind + acceptable conditions at both ends ───────────────
    orig_clear = orig_code in _CLEAR_CODES or orig_code is None
    dest_clear = dest_code in _CLEAR_CODES or dest_code is None
    orig_calm  = orig_wind is None or orig_wind < _WIND_OPTIMAL_KMH
    dest_calm  = dest_wind is None or dest_wind < _WIND_OPTIMAL_KMH

    if orig_clear and dest_clear and orig_calm and dest_calm:
        return (
            "\n<hr>\n"
            "🟢 **AVIATION SAFETY BRIEF — OPTIMAL**\n"
            "<ul>"
            f"<li>**Routing:** Corridor from **{disp_origin}** → **{disp_dest}** is clear</li>"
            "<li>**Visibility:** Pristine flight deck visibility expected — **VMC** conditions confirmed at both airports</li>"
            "<li>**Winds:** Calm surface winds across the route — nominal crosswind component for all **runway** configurations</li>"
            "<li>**Recommendation:** ✅ Cleared for standard routing. No significant weather deviations anticipated</li>"
            "</ul>\n"
        )

    # ── ADVISORY: mixed/moderate conditions (between caution and optimal) ────
    return (
        "\n<hr>\n"
        "⚠️ **AVIATION SAFETY BRIEF — ADVISORY**\n"
        "<ul>"
        "<li>**Conditions:** Mixed meteorological profile across the route</li>"
        "<li>**Visibility:** Reduced **VMC** margins possible — **IFR** alternate recommended as precaution</li>"
        "<li>**Recommendation:** Monitor **ATIS**/**D-ATIS** at both airports and request updated **PIREPs** from dispatch</li>"
        "</ul>\n"
    )


# ══════════════════════════════════════════════════════════════
# DESTINATION CLASSIFIER — AVIATION HUB vs URBAN DISTRICT
# ══════════════════════════════════════════════════════════════

_AVIATION_HUBS: set = {
    # Airports and their host cities/areas
    "schönefeld", "schonefeld", "ber",
    "tegel", "txl",
    "munich", "münchen", "munchen", "muc",
    "frankfurt", "fra", "frankfurt am main",
    "hamburg", "ham", "fuhlsbüttel", "fuhlsbuttel",
    "düsseldorf", "dusseldorf", "dus",
    "cologne", "köln", "koln", "cgn", "cologne bonn",
    "stuttgart", "str",
    "hannover", "haj",
    "nuremberg", "nürnberg", "nurnberg", "nue",
    "berlin", "sxf", "txl",
    "leipzig", "lej",
    "bremen", "brm",
    "erfurt", "erf",
    "dortmund", "dtn",
    "rostock", "laage",
    "paderborn", "pad",
    "saarbrücken", "saarbrucken",
    "friedrichshafen", "fdh",
    "karlsruhe", "fkb",
}

_URBAN_DISTRICTS: set = {
    # Berlin Bezirke / Kieze
    "neukölln", "neukolln",
    "spandau",
    "gesundbrunnen",
    "kreuzberg",
    "schöneberg", "schoneberg",
    "prenzlauer berg",
    "friedrichshain",
    "charlottenburg",
    "wedding",
    "moabit",
    "pankow",
    "lichtenberg",
    "treptow",
    "köpenick", "kopenick",
    "reinickendorf",
    "steglitz",
    "zehlendorf",
    "mariendorf", "marienfelde",
    "lankwitz", "lichterfelde",
    "wannsee", "gatow",
    # Hamburg districts
    "altona", "eimsbüttel", "eimsbuttel",
    "harburg", "wandsbek", "bergedorf",
    "blankenese", "rahlstedt",
    # Munich districts
    "neuperlach", "schwabing", "maxvorstadt",
    "haidhausen", "sendling", "bogenhausen", "giesing", "pasing",
    # Frankfurt districts
    "sachsenhausen", "bornheim", "bockenheim", "gallus", "nordend",
    # Cologne districts
    "nippes", "ehrenfeld", "lindenthal", "porz",
    # Düsseldorf districts
    "flingern", "derendorf", "bilk",
}


def _name_lower(city: str) -> str:
    return city.lower().strip()


def is_aviation_hub(city: str) -> bool:
    n = _name_lower(city)
    return any(hub in n or n in hub for hub in _AVIATION_HUBS)


def is_urban_district(city: str) -> bool:
    if is_aviation_hub(city):
        return False
    n = _name_lower(city)
    return any(d in n or n in d for d in _URBAN_DISTRICTS)


def commuter_route_brief(
    orig: Dict, dest_1h: Dict, deltas: Dict, disp_origin: str, disp_dest: str
) -> str:
    """
    Practical, jargon-free route brief for urban/neighborhood commutes.
    Fires a Transit Shock Alert when deltas exceed comfort thresholds.
    """
    dt = deltas.get("delta_temp")
    dw = deltas.get("delta_wind")

    temp_shock = dt is not None and abs(dt) > 2
    wind_shock = dw is not None and dw > 10      # only flag stronger winds at dest

    if temp_shock or wind_shock:
        items = ""
        if temp_shock:
            arrow   = "↓" if dt < 0 else "↑"
            feel    = "colder" if dt < 0 else "warmer"
            items  += f"<li>🌡️ **{arrow} {abs(dt)}°C** {feel} when you arrive at **{disp_dest}**</li>"
        if wind_shock:
            items  += f"<li>💨 **↑ {round(dw)} km/h** stronger winds expected at **{disp_dest}**</li>"
        items      += "<li>👕 **Tip:** Dress in adaptable layers before you board — conditions shift along this route</li>"
        return (
            "\n<hr>\n"
            "⚠️ **COMMUTER ROUTE BRIEF — TRANSIT SHOCK ALERT**\n"
            f"<ul>{items}</ul>\n"
        )

    return (
        "\n<hr>\n"
        "🟢 **COMMUTER ROUTE BRIEF — SMOOTH RIDE**\n"
        "<ul>"
        f"<li>**Microclimate:** Minimal weather variation from **{disp_origin}** to **{disp_dest}**</li>"
        "<li>**Comfort:** No significant temperature or wind shift expected on arrival</li>"
        "<li>✅ Standard commute conditions — no weather adaptation required</li>"
        "</ul>\n"
    )


# ══════════════════════════════════════════════════════════════
# RASA CUSTOM ACTIONS — CORE ROUTINES
# ══════════════════════════════════════════════════════════════

class ActionSessionStart(Action):
    """Rule 1: Starts the chat session by auto-introducing itself immediately."""
    def name(self) -> Text:
        return "action_session_start"

    async def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Dict[Text, Any]]:
        dispatcher.utter_message(
            text="👋 Hello! I am **SkyAssist**, your dedicated weather companion.\n"
                 "I can help you look up live weather conditions and forecasts for your upcoming travels!\n"
                 "Before we plan your journey, what may I call you?"
        )
        return [SessionStarted(), ActionExecuted("action_listen")]


class ActionSaveName(Action):
    """Captures the user's name on inform_name, or re-engages gracefully on greet."""
    def name(self) -> Text:
        return "action_save_name"

    async def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Dict[Text, Any]]:
        intent     = tracker.latest_message.get("intent", {}).get("name", "")
        user_name  = tracker.get_slot("user_name")

        # greet mid-conversation: welcome back or re-ask for name
        if intent == "greet":
            if user_name:
                dispatcher.utter_message(
                    text=f"Hello again, **{user_name}**! 👋  What city are you currently in?"
                )
            else:
                dispatcher.utter_message(text="What may I call you? 😊")
            return []

        # inform_name: extract the name and save it
        entities  = tracker.latest_message.get("entities", [])
        raw_text  = tracker.latest_message.get("text", "").strip()

        # 1. Prefer a PERSON entity from spaCy
        name = next((e["value"] for e in entities if e.get("entity") == "PERSON"), None)

        # 2. Strip common prefixes from the raw text as fallback
        if not name:
            cleaned = re.sub(
                r"^(?:my friends call me|people call me|everyone calls me|you can call me|just call me|"
                r"i am known as|i go by|this is|my name is|i am|i'm|call me|it's|its|name is)\s+",
                "", raw_text, flags=re.IGNORECASE,
            ).strip()
            name = cleaned if cleaned else raw_text

        name = name.strip().title()

        if len(name) < 2 or len(name) > 40:
            dispatcher.utter_message(text="Hmm, I didn't quite catch that. What may I call you? 😊")
            return []

        dispatcher.utter_message(
            text=f"Great to meet you, **{name}**! 👋\n"
                 "To start, what city are you **currently in**?"
        )
        return [SlotSet("user_name", name)]


class ActionProcessLocationInput(Action):
    """Processes sequential routing for Origin -> Destination -> Output."""
    def name(self) -> Text:
        return "action_process_location_input"

    async def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Dict[Text, Any]]:
        user_msg = tracker.latest_message.get("text", "").strip()

        # Guard clause against out of scope intents
        intent_name = tracker.latest_message.get("intent", {}).get("name", "")
        if intent_name in ("out_of_scope", "nlu_fallback"):
            dispatcher.utter_message(text="🤖 I am a weather chatbot. Ask me anything about the weather.")
            return []

        entities = tracker.latest_message.get("entities", [])
        origin    = tracker.get_slot("origin_city")
        destination = tracker.get_slot("destination_city")

        _DE_REJECT = (
            "✈️ SkyAssist currently specializes exclusively in travel intelligence within Germany. "
            "Please provide a German city or state to continue!"
        )

        def validate_german_city(raw: str):
            """Geocode raw input and return geo dict if it's in Germany, else None."""
            api_city, _ = resolve_city_for_api(raw)
            geo = geocode_city(api_city) or geocode_city(raw)
            if geo and geo.get("country_code", "").upper() == "DE":
                return geo
            return None

        # ── GPS branch: latitude + longitude entities from "Use My Location" ──
        lat_val = next((e["value"] for e in entities if e.get("entity") == "latitude"), None)
        lon_val = next((e["value"] for e in entities if e.get("entity") == "longitude"), None)

        if lat_val is not None and lon_val is not None:
            geo = reverse_geocode(float(lat_val), float(lon_val))
            if not geo or not geo.get("name"):
                dispatcher.utter_message(
                    text="📡 Couldn't resolve your GPS coordinates to a city. Please type your city name instead."
                )
                return []
            if geo.get("country_code", "").upper() != "DE":
                dispatcher.utter_message(text=_DE_REJECT)
                if not origin:
                    dispatcher.utter_message(text="What city are you **currently in**? 📍")
                else:
                    dispatcher.utter_message(text="Where are you **heading to**? 🎯")
                return []
            city_name = geo["name"]
            if not origin:
                dispatcher.utter_message(
                    text=f"📍 **Origin automatically set to your current location ({city_name}).**\n"
                         "Now, what is your **destination city**?"
                )
                return [SlotSet("origin_city", city_name)]
            if not destination:
                dispatcher.utter_message(
                    text=f"📍 **Destination automatically set to your current location ({city_name}).**\n"
                         "Let me compile the route forecast for you..."
                )
                return [SlotSet("destination_city", city_name), FollowupAction("action_compile_route_forecast")]
            return []

        # ── Text branch: extract city entity or fall back to raw message ───────
        city_entity = next(
            (e["value"] for e in entities if e.get("entity") in ("city", "GPE", "LOC")),
            None,
        )
        input_city = city_entity or user_msg

        # Step 1: Capture Origin
        if not origin:
            geo = validate_german_city(input_city)
            if not geo:
                dispatcher.utter_message(text=_DE_REJECT)
                dispatcher.utter_message(text="What city are you **currently in**? 📍")
                return []
            display_origin = geo["name"]
            dispatcher.utter_message(
                text=f"📍 Origin set to: **{display_origin}**.\nNow, what is your **destination city**?"
            )
            return [SlotSet("origin_city", display_origin)]

        # Step 2: Capture Destination
        if not destination:
            geo = validate_german_city(input_city)
            if not geo:
                dispatcher.utter_message(text=_DE_REJECT)
                dispatcher.utter_message(text="Where are you **heading to**? 🎯")
                return []
            display_dest = geo["name"]
            dispatcher.utter_message(
                text=f"🎯 Destination set to: **{display_dest}**.\nLet me compile the route forecast for you..."
            )
            return [SlotSet("destination_city", display_dest), FollowupAction("action_compile_route_forecast")]

        return []


class ActionCompileRouteForecast(Action):
    """Rule 2: Gathers metrics for origin & destination, prints forecast + tips, then clears slots."""
    def name(self) -> Text:
        return "action_compile_route_forecast"

    async def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Dict[Text, Any]]:
        origin_raw = tracker.get_slot("origin_city")
        dest_raw   = tracker.get_slot("destination_city")

        if not origin_raw or not dest_raw:
            dispatcher.utter_message(text="Let's start fresh. What city are you currently in?")
            return [SlotSet("origin_city", None), SlotSet("destination_city", None)]

        _, disp_origin = resolve_city_for_api(origin_raw)
        _, disp_dest   = resolve_city_for_api(dest_raw)

        # ── Geocode both cities (try display name first, fall back to raw input) ──
        geo_orig = geocode_city(disp_origin) or geocode_city(origin_raw)
        geo_dest = geocode_city(disp_dest)   or geocode_city(dest_raw)

        # Prefer the geocoder's canonical name when available
        if geo_orig:
            disp_origin = geo_orig["name"]
        if geo_dest:
            disp_dest = geo_dest["name"]

        # ── Germany-only restriction ──────────────────────────────────────────
        _DE_MSG = (
            "✈️ SkyAssist currently specializes exclusively in travel intelligence within Germany. "
            "Please provide a German city or state to continue!"
        )
        if not geo_orig or geo_orig.get("country_code", "").upper() != "DE":
            dispatcher.utter_message(text=_DE_MSG)
            dispatcher.utter_message(text="What city are you **currently in**? 📍")
            return [SlotSet("origin_city", None), SlotSet("destination_city", None)]
        if not geo_dest or geo_dest.get("country_code", "").upper() != "DE":
            dispatcher.utter_message(text=_DE_MSG)
            dispatcher.utter_message(text="Where are you **heading to**? 🎯")
            return [SlotSet("origin_city", None), SlotSet("destination_city", None)]

        # ── Fetch live weather ────────────────────────────────────────────────
        wx_orig_raw = get_open_meteo_weather(geo_orig["lat"], geo_orig["lon"]) if geo_orig else None
        wx_dest_raw = get_open_meteo_weather(geo_dest["lat"], geo_dest["lon"]) if geo_dest else None

        orig    = extract_weather(wx_orig_raw)
        dest    = extract_weather(wx_dest_raw)
        dest_1h = extract_1h_forecast(wx_dest_raw)
        deltas  = calc_microclimate_deltas(orig, dest_1h)

        # ── Build the report ─────────────────────────────────────────────────
        out = "📊 **Trip Weather Report:**\n"

        # Origin — current snapshot
        out += f"\n🏠 **{disp_origin} — Current Conditions:**\n"
        out += (
            f"<ul>"
            f"<li>🌡️ **Temp:** **{orig['temp']}** (feels like **{orig['feels_like']}**)</li>"
            f"<li>💨 **Wind:** **{orig['wind']}**  💧 **Humidity:** **{orig['humidity']}**</li>"
            f"<li>{orig['emoji']} **Conditions:** **{orig['desc']}**</li>"
            f"</ul>\n"
        )

        # Destination — 1-hour arrival forecast
        out += f"\n✈️ **{disp_dest} — Arrival Forecast (1-Hour Transit):**\n"
        out += (
            f"<ul>"
            f"<li>🌡️ **Temp:** **{dest_1h['temp']}**</li>"
            f"<li>💨 **Wind:** **{dest_1h['wind']}**</li>"
            f"<li>{dest_1h['emoji']} **Conditions:** **{dest_1h['desc']}**</li>"
            f"</ul>\n"
        )

        # Microclimate delta
        dt = deltas.get("delta_temp")
        dw = deltas.get("delta_wind")
        delta_items = ""
        if dt is not None:
            arrow = "↑" if dt > 0 else ("↓" if dt < 0 else "→")
            feel  = "warmer" if dt > 0 else ("cooler" if dt < 0 else "same temperature")
            delta_items += f"<li>🌡️ **{arrow} {abs(dt)}°C** {feel} at destination vs your current location</li>"
        if dw is not None:
            arrow = "↑" if dw > 0 else ("↓" if dw < 0 else "→")
            feel  = "stronger" if dw > 0 else ("lighter" if dw < 0 else "identical")
            delta_items += f"<li>💨 **{arrow} {abs(round(dw))} km/h** {feel} winds on arrival</li>"
        if not delta_items:
            delta_items = "<li>Delta data unavailable for this route</li>"
        out += f"\n📐 **Microclimate Delta:**\n<ul>{delta_items}</ul>\n"

        # Travel tip (uses 1h forecast code/temp for arrival-relevant advice)
        out += "\n🌤️ **Travel Tip:**\n"
        code = dest_1h["code"]
        tval = dest_1h["temp_val"]
        if code is not None and tval is not None:
            rain_codes  = {51, 53, 55, 61, 63, 65, 80, 81, 82}
            snow_codes  = {71, 73, 75, 77, 85, 86}
            storm_codes = {95, 96, 99}
            if code in rain_codes:
                tip = f"☔ **Rain** expected in **{disp_dest}** on arrival. Pack an umbrella or raincoat."
            elif code in snow_codes:
                tip = f"❄️ **Snow** in **{disp_dest}** on arrival. Wear waterproof boots and warm layers."
            elif code in storm_codes:
                tip = f"⛈️ **Thunderstorms** possible in **{disp_dest}**. Check travel status before departure."
            elif tval > 28:
                tip = f"☀️ Hot on arrival in **{disp_dest}** (**{round(tval)}°C**). Stay hydrated and use sunscreen!"
            elif tval < 5:
                tip = f"🧥 Very cold on arrival in **{disp_dest}** (**{round(tval)}°C**). Pack heavy winter clothing."
            elif tval < 15:
                tip = f"🧤 Cool on arrival in **{disp_dest}** (**{round(tval)}°C**). Bring a jacket."
            else:
                tip = f"👟 Comfortable conditions on arrival in **{disp_dest}**. Light layers will do nicely!"
        else:
            tip = "Stay updated with local weather and transit alerts before departure."
        out += f"<ul><li>{tip}</li></ul>\n"

        # Route brief: aviation hub → full aviation assessment; all others → commuter brief
        if is_aviation_hub(disp_dest):
            out += aviation_safety_assessment(orig, dest, disp_origin, disp_dest)
        else:
            out += commuter_route_brief(orig, dest_1h, deltas, disp_origin, disp_dest)

        dispatcher.utter_message(text=out)
        return [SlotSet("origin_city", None), SlotSet("destination_city", None)]


class ActionCheckWeather(Action):
    """Routes weather/route/forecast queries into the sequential location input flow."""
    def name(self) -> Text:
        return "action_check_weather"

    async def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Dict[Text, Any]]:
        return [FollowupAction("action_process_location_input")]


class ActionLLMFallback(Action):
    """Handles NLU fallback with a helpful redirect message."""
    def name(self) -> Text:
        return "action_llm_fallback"

    async def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Dict[Text, Any]]:
        dispatcher.utter_message(
            text="I didn't quite catch that! 🤔 Try typing a city name (e.g. 'Berlin'), "
                 "asking 'weather in Munich', or saying where you're travelling from."
        )
        return []


class ActionRestart(Action):
    """Wipes all slots and signals the frontend to reset the chat window."""
    def name(self) -> Text:
        return "action_restart"

    async def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Dict[Text, Any]]:
        dispatcher.utter_message(json_message={"restart": True})
        return [AllSlotsReset()]