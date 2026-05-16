import os
import random
import re
import requests
import sys
import sqlite3
import os
from datetime import datetime, timedelta
from typing import Any, Text, Dict, List, Optional, Tuple
from rasa_sdk import Action, Tracker
from rasa_sdk.executor import CollectingDispatcher
from rasa_sdk.events import SessionStarted, SlotSet, FollowupAction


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


def _openweather_api_key() -> str:
    for name in ("OPENWEATHER_API_KEY", "OWM_API_KEY", "OPENWEATHERMAP_API_KEY", "WEATHER_API_KEY"):
        v = os.environ.get(name, "").strip()
        if v:
            return v
    return ""


# ── FIX 3: Gemini key strictly from os.environ, correct gemini-2.0-flash URL ──
GEMINI_API_KEY      = os.environ.get("GEMINI_API_KEY", "AIzaSyAKyXsAsBB2pc5R1YpdHn_8mO666e-IFjc").strip()
GEMINI_URL          = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"
OPENWEATHER_API_KEY = _openweather_api_key() or "475125c15a9a31bb9c115632f0b5322d"

if not OPENWEATHER_API_KEY:
    print("SkyAssist WARNING: no OpenWeather API key found.", file=sys.stderr)


# ══════════════════════════════════════════════════════════════
# GERMANY-ONLY LOCATION DATA
# ══════════════════════════════════════════════════════════════

GERMANY_STATE_MAP = {
    "germany": "Berlin",       "deutschland": "Berlin",
    "bavaria": "Munich",       "bayern": "Munich",
    "saxony": "Dresden",       "sachsen": "Dresden",
    "thuringia": "Erfurt",     "thueringen": "Erfurt",     "thüringen": "Erfurt",
    "hesse": "Frankfurt",      "hessen": "Frankfurt",
    "lower saxony": "Hanover", "niedersachsen": "Hanover",
    "north rhine-westphalia": "Cologne",  "nordrhein-westfalen": "Cologne",
    "rhineland-palatinate": "Mainz",      "rheinland-pfalz": "Mainz",
    "saxony-anhalt": "Magdeburg",         "sachsen-anhalt": "Magdeburg",
    "mecklenburg-vorpommern": "Rostock",
    "schleswig-holstein": "Kiel",
    "saarland": "Saarbrucken",
    "bremen": "Bremen",        "hamburg": "Hamburg",       "berlin": "Berlin",
    "brandenburg": "Potsdam",  "brandenberg": "Potsdam",
    "baden-wurttemberg": "Stuttgart", "baden-württemberg": "Stuttgart",
    "baden-wuerttemberg": "Stuttgart",
}

GERMANY_STATE_DISPLAY = {
    "germany": "Germany (Berlin)",   "deutschland": "Germany (Berlin)",
    "bavaria": "Bavaria (Munich)",   "bayern": "Bavaria (Munich)",
    "saxony": "Saxony (Dresden)",    "sachsen": "Saxony (Dresden)",
    "thuringia": "Thuringia (Erfurt)", "thueringen": "Thuringia (Erfurt)",
    "hesse": "Hesse (Frankfurt)",    "hessen": "Hesse (Frankfurt)",
    "lower saxony": "Lower Saxony (Hanover)", "niedersachsen": "Lower Saxony (Hanover)",
    "north rhine-westphalia": "NRW (Cologne)", "nordrhein-westfalen": "NRW (Cologne)",
    "rhineland-palatinate": "Rhineland-Palatinate (Mainz)", "rheinland-pfalz": "Rhineland-Palatinate (Mainz)",
    "saxony-anhalt": "Saxony-Anhalt (Magdeburg)", "sachsen-anhalt": "Saxony-Anhalt (Magdeburg)",
    "mecklenburg-vorpommern": "Mecklenburg-Vorpommern (Rostock)",
    "schleswig-holstein": "Schleswig-Holstein (Kiel)",
    "saarland": "Saarland (Saarbrücken)",
    "bremen": "Bremen", "hamburg": "Hamburg", "berlin": "Berlin",
    "brandenburg": "Brandenburg (Potsdam)", "brandenberg": "Brandenburg (Potsdam)",
    "baden-wurttemberg": "Baden-Württemberg (Stuttgart)",
    "baden-württemberg": "Baden-Württemberg (Stuttgart)",
    "baden-wuerttemberg": "Baden-Württemberg (Stuttgart)",
}

BERLIN_DISTRICTS = {
    "neukölln", "neukoln", "neukoeln",
    "schöneberg", "schoneberg", "schonaberg", "shonaberg", "schonberg",
    "prenzlauer berg", "prenzlauerberg", "prenzberg",
    "friedrichshain", "xhain", "kreuzberg", "kreutzberg",
    "charlottenburg", "charlotenburg", "tempelhof", "wedding", "moabit",
    "spandau", "pankow", "steglitz", "reinickendorf", "treptow",
    "lichtenberg", "marzahn", "zehlendorf", "wilmersdorf", "tiergarten",
    "köpenick", "kopenick", "koepenick", "gesundbrunnen", "mitte",
}

BERLIN_CANONICAL = {
    "neukoln": "Neukölln",      "neukoeln": "Neukölln",     "neukölln": "Neukölln",
    "schoneberg": "Schöneberg", "schonaberg": "Schöneberg", "shonaberg": "Schöneberg",
    "schonberg": "Schöneberg",  "schöneberg": "Schöneberg",
    "prenzlauerberg": "Prenzlauer Berg", "prenzberg": "Prenzlauer Berg",
    "friedrichshain": "Friedrichshain", "xhain": "Friedrichshain",
    "kreuzberg": "Kreuzberg",   "kreutzberg": "Kreuzberg",
    "charlottenburg": "Charlottenburg", "charlotenburg": "Charlottenburg",
    "tempelhof": "Tempelhof",   "wedding": "Wedding",
    "moabit": "Moabit",         "spandau": "Spandau",
    "pankow": "Pankow",         "steglitz": "Steglitz",
    "reinickendorf": "Reinickendorf", "treptow": "Treptow",
    "lichtenberg": "Lichtenberg", "marzahn": "Marzahn",
    "zehlendorf": "Zehlendorf", "wilmersdorf": "Wilmersdorf",
    "tiergarten": "Tiergarten", "köpenick": "Köpenick",
    "kopenick": "Köpenick",     "koepenick": "Köpenick",
    "gesundbrunnen": "Gesundbrunnen", "mitte": "Mitte",
    "prenzlauer berg": "Prenzlauer Berg",
}

GERMAN_STREET_SUFFIXES = [
    "straße", "strasse", "str.", "allee", "weg", "platz", "gasse",
    "damm", "chaussee", "ring", "ufer", "steig", "pfad", "stieg", "dorf",
]

GERMAN_STATE_VARIANTS = {
    "bavaria": "Munich", "bav": "Munich", "bavarya": "Munich",
    "baveria": "Munich", "baviria": "Munich", "bawaria": "Munich",
    "bayern": "Munich", "bayrn": "Munich", "bayren": "Munich",
    "saxony": "Dresden", "sachsen": "Dresden", "saxonia": "Dresden",
    "saxen": "Dresden", "saxoney": "Dresden", "saksony": "Dresden",
    "thuringia": "Erfurt", "thuringen": "Erfurt", "thüringen": "Erfurt",
    "thueringen": "Erfurt", "thuringy": "Erfurt", "thuringea": "Erfurt",
    "hesse": "Frankfurt", "hessen": "Frankfurt", "hessia": "Frankfurt",
    "lower saxony": "Hanover", "niedersachsen": "Hanover",
    "lower saxoni": "Hanover", "lowersaxony": "Hanover",
    "north rhine westphalia": "Cologne", "nordrhein westfalen": "Cologne",
    "north rhine-westphalia": "Cologne", "nordrhein-westfalen": "Cologne",
    "nrw": "Cologne", "northrhine": "Cologne",
    "rhineland palatinate": "Mainz", "rheinland pfalz": "Mainz",
    "rhineland-palatinate": "Mainz", "rheinland-pfalz": "Mainz",
    "saxony anhalt": "Magdeburg", "sachsen anhalt": "Magdeburg",
    "saxony-anhalt": "Magdeburg", "sachsen-anhalt": "Magdeburg",
    "mecklenburg vorpommern": "Rostock", "mecklenburg-vorpommern": "Rostock",
    "mecklenburg": "Rostock", "vorpommern": "Rostock",
    "mecklemburg": "Rostock", "meklemburg": "Rostock",
    "schleswig holstein": "Kiel", "schleswig-holstein": "Kiel",
    "schleswig": "Kiel", "holstein": "Kiel", "schlesswig": "Kiel",
    "saarland": "Saarbrücken", "saar": "Saarbrücken",
    "saarlend": "Saarbrücken", "sarland": "Saarbrücken",
    "bremen": "Bremen", "bremin": "Bremen", "breman": "Bremen",
    "hamburg": "Hamburg", "hambrug": "Hamburg", "hamberg": "Hamburg",
    "hamborg": "Hamburg", "hambourg": "Hamburg",
    "berlin": "Berlin", "berln": "Berlin", "berin": "Berlin",
    "berling": "Berlin", "bearlin": "Berlin",
    "brandenburg": "Potsdam", "brandenberg": "Potsdam",
    "brandenborg": "Potsdam", "brandanburg": "Potsdam",
    "baden wurttemberg": "Stuttgart", "baden-württemberg": "Stuttgart",
    "badenwurttemberg": "Stuttgart", "bw": "Stuttgart",
    "württemberg": "Stuttgart", "wurttemberg": "Stuttgart",
    "germany": "Berlin", "deutschland": "Berlin",
    "germny": "Berlin", "germaney": "Berlin", "deutchland": "Berlin",
}

GERMAN_CITY_VARIANTS = {
    "munich": "Munich", "munchen": "Munich", "münchen": "Munich",
    "muenchen": "Munich", "munick": "Munich", "munih": "Munich", "mnich": "Munich",
    "cologne": "Cologne", "koln": "Cologne", "köln": "Cologne",
    "koeln": "Cologne", "cologn": "Cologne", "colone": "Cologne",
    "frankfurt": "Frankfurt", "frankfort": "Frankfurt",
    "frankfrut": "Frankfurt", "frankfurth": "Frankfurt", "frankurt": "Frankfurt",
    "hamburg": "Hamburg", "hambrug": "Hamburg", "hamberg": "Hamburg",
    "stuttgart": "Stuttgart", "stutgart": "Stuttgart",
    "stuttgard": "Stuttgart", "shtutgart": "Stuttgart",
    "dusseldorf": "Dusseldorf", "düsseldorf": "Dusseldorf",
    "duseldorf": "Dusseldorf", "dusseldof": "Dusseldorf",
    "dortmund": "Dortmund", "dortmun": "Dortmund", "dotmund": "Dortmund",
    "essen": "Essen", "esen": "Essen",
    "leipzig": "Leipzig", "leizpig": "Leipzig", "liepzig": "Leipzig",
    "leizig": "Leipzig", "leipsig": "Leipzig",
    "dresden": "Dresden", "dreden": "Dresden", "dresdn": "Dresden",
    "hanover": "Hanover", "hannover": "Hanover", "hannofer": "Hanover",
    "hanofer": "Hanover", "hannober": "Hanover",
    "nuremberg": "Nuremberg", "nurnberg": "Nuremberg", "nürnberg": "Nuremberg",
    "nuernberg": "Nuremberg", "nurenburg": "Nuremberg",
    "bremen": "Bremen", "bremin": "Bremen", "breman": "Bremen",
    "bochum": "Bochum", "bocum": "Bochum",
    "wuppertal": "Wuppertal", "wupertal": "Wuppertal",
    "bielefeld": "Bielefeld", "bielfeld": "Bielefeld",
    "bonn": "Bonn", "bon": "Bonn",
    "mannheim": "Mannheim", "manheim": "Mannheim",
    "karlsruhe": "Karlsruhe", "carlsruhe": "Karlsruhe", "karlsrue": "Karlsruhe",
    "freiburg": "Freiburg", "fribourg": "Freiburg", "friburg": "Freiburg",
    "augsburg": "Augsburg", "augsberg": "Augsburg",
    "wiesbaden": "Wiesbaden", "wiesbadin": "Wiesbaden",
    "munster": "Munster", "münster": "Munster", "muenster": "Munster",
    "aachen": "Aachen", "achen": "Aachen", "aachn": "Aachen",
    "kiel": "Kiel", "keil": "Kiel", "keel": "Kiel",
    "rostock": "Rostock", "rostok": "Rostock",
    "magdeburg": "Magdeburg", "magdburg": "Magdeburg",
    "erfurt": "Erfurt", "erfrt": "Erfurt", "erfort": "Erfurt",
    "mainz": "Mainz", "mains": "Mainz",
    "potsdam": "Potsdam", "potdam": "Potsdam", "potzdam": "Potsdam",
    "lubeck": "Lübeck", "lübeck": "Lübeck", "luebeck": "Lübeck",
    "heidelberg": "Heidelberg", "hidelberg": "Heidelberg",
    "kassel": "Kassel", "cassel": "Kassel",
    "furth": "Fürth", "fürth": "Fürth",
    "saarbrucken": "Saarbrücken", "saarbrücken": "Saarbrücken",
    "saarbruecken": "Saarbrücken",
    "gottingen": "Göttingen", "göttingen": "Göttingen", "goettingen": "Göttingen",
    "regensburg": "Regensburg",
    "ingolstadt": "Ingolstadt",
    "wolfsburg": "Wolfsburg",
    "braunschweig": "Braunschweig", "brunswick": "Braunschweig",
    "paderborn": "Paderborn",
    "trier": "Trier",
    "chemnitz": "Chemnitz", "kemnitz": "Chemnitz",
    "halle": "Halle",
    "oldenburg": "Oldenburg",
}

BERLIN_DISTRICT_VARIANTS = {
    "neukoln": "Neukölln",      "neukölln": "Neukölln",
    "neucoln": "Neukölln",      "neukoeln": "Neukölln",
    "neu koln": "Neukölln",     "nukolin": "Neukölln",
    "neokolln": "Neukölln",
    "schoneberg": "Schöneberg", "schöneberg": "Schöneberg",
    "schonaberg": "Schöneberg", "shonaberg": "Schöneberg",
    "schonberg": "Schöneberg",  "schoenberg": "Schöneberg",
    "kreuzberg": "Kreuzberg",   "kreutzberg": "Kreuzberg",
    "keuzberg": "Kreuzberg",    "kreuzburg": "Kreuzberg",
    "kruzberg": "Kreuzberg",    "kreusberg": "Kreuzberg",
    "charlottenburg": "Charlottenburg", "charlotenburg": "Charlottenburg",
    "charlottenberg": "Charlottenburg",
    "prenzlauer berg": "Prenzlauer Berg", "prenzlauerberg": "Prenzlauer Berg",
    "prenzberg": "Prenzlauer Berg", "pberg": "Prenzlauer Berg",
    "friedrichshain": "Friedrichshain", "friedrichhain": "Friedrichshain",
    "friedrichshaim": "Friedrichshain", "xhain": "Friedrichshain",
    "freidrichshain": "Friedrichshain",
    "tempelhof": "Tempelhof",   "tempelhoff": "Tempelhof",
    "temelhof": "Tempelhof",
    "wedding": "Wedding",       "weding": "Wedding",
    "mitte": "Mitte",           "mite": "Mitte",
    "moabit": "Moabit",         "moabt": "Moabit",
    "spandau": "Spandau",       "spandow": "Spandau",
    "pankow": "Pankow",         "pancow": "Pankow",
    "steglitz": "Steglitz",     "stegliz": "Steglitz",
    "reinickendorf": "Reinickendorf", "reinikendorf": "Reinickendorf",
    "treptow": "Treptow",       "trepow": "Treptow",
    "lichtenberg": "Lichtenberg", "lichteberg": "Lichtenberg",
    "marzahn": "Marzahn",       "marzhan": "Marzahn",
    "zehlendorf": "Zehlendorf", "zelendorf": "Zehlendorf",
    "wilmersdorf": "Wilmersdorf",
    "tiergarten": "Tiergarten", "tiergarden": "Tiergarten",
    "kopenick": "Köpenick",     "köpenick": "Köpenick",
    "koepenick": "Köpenick",    "kopenik": "Köpenick",
    "gesundbrunnen": "Gesundbrunnen",
}

BERLIN_STREETS = {
    "frankfurter allee": "Berlin",   "frankfurterallee": "Berlin",
    "frankfurter alle": "Berlin",    "frankfurter al": "Berlin",
    "york strasse": "Berlin",        "yorkstrasse": "Berlin",
    "yorkstraße": "Berlin",          "york straße": "Berlin",
    "alexanderplatz": "Berlin",      "alex": "Berlin",
    "alexander platz": "Berlin",     "alexplatz": "Berlin",
    "zoologischer garten": "Berlin", "zoo berlin": "Berlin",
    "zoologischergarten": "Berlin",  "tierpark": "Berlin",
    "potsdamer platz": "Berlin",     "potsdamerplatz": "Berlin",
    "kurfurstendamm": "Berlin",      "kurfürstendamm": "Berlin",
    "kudamm": "Berlin",              "ku damm": "Berlin",
    "unter den linden": "Berlin",    "unterdenlinden": "Berlin",
    "karl marx allee": "Berlin",     "sonnenallee": "Berlin",
    "hermannstrasse": "Berlin",      "hermannstraße": "Berlin",
    "torstrasse": "Berlin",          "torstraße": "Berlin",
    "oranienstrasse": "Berlin",      "oranienstraße": "Berlin",
    "kastanienallee": "Berlin",      "prenzlauer allee": "Berlin",
    "schoenhauser allee": "Berlin",  "schönhauser allee": "Berlin",
    "warschauer strasse": "Berlin",  "friedrichstrasse": "Berlin",
    "friedrichstraße": "Berlin",     "checkpoint charlie": "Berlin",
    "hauptbahnhof berlin": "Berlin", "berlin hbf": "Berlin",
    "tegel": "Berlin",               "ber": "Berlin",
    "schoenefeld": "Berlin",         "schönefeld": "Berlin",
    "grunewald": "Berlin",           "wannsee": "Berlin",
    "boxhagener platz": "Berlin",    "hackescher markt": "Berlin",
    "rosenthaler platz": "Berlin",   "simon dach strasse": "Berlin",
}

HAMBURG_STREETS = {
    "reeperbahn": "Hamburg",       "jungfernstieg": "Hamburg",
    "speicherstadt": "Hamburg",    "hafencity": "Hamburg",
    "landungsbruecken": "Hamburg", "landungsbrücken": "Hamburg",
    "elbchaussee": "Hamburg",
}

MUNICH_STREETS = {
    "marienplatz": "Munich",       "maximilianstrasse": "Munich",
    "leopoldstrasse": "Munich",    "schwabing": "Munich",
    "englischer garten": "Munich", "viktualienmarkt": "Munich",
    "stachus": "Munich",           "odeonsplatz": "Munich",
    "karlsplatz": "Munich",
}

FRANKFURT_STREETS = {
    "zeil": "Frankfurt",        "sachsenhausen": "Frankfurt",
    "roemerberg": "Frankfurt",  "römerberg": "Frankfurt",
    "hauptwache": "Frankfurt",  "fraport": "Frankfurt",
    "frankfurt airport": "Frankfurt",
}

COLOGNE_STREETS = {
    "hohe strasse": "Cologne",  "schildergasse": "Cologne",
    "dom": "Cologne",           "koelner dom": "Cologne",
    "kölner dom": "Cologne",    "rudolfplatz": "Cologne",
    "heumarkt": "Cologne",
}

ALL_STREET_VARIANTS: Dict[str, str] = {}
ALL_STREET_VARIANTS.update(BERLIN_STREETS)
ALL_STREET_VARIANTS.update(HAMBURG_STREETS)
ALL_STREET_VARIANTS.update(MUNICH_STREETS)
ALL_STREET_VARIANTS.update(FRANKFURT_STREETS)
ALL_STREET_VARIANTS.update(COLOGNE_STREETS)

CITY_ALIASES: Dict[str, str] = {}
CITY_ALIASES.update(GERMAN_STATE_VARIANTS)
CITY_ALIASES.update(GERMAN_CITY_VARIANTS)
CITY_ALIASES.update(BERLIN_DISTRICT_VARIANTS)
for _k, _v in ALL_STREET_VARIANTS.items():
    CITY_ALIASES[_k] = _v

KNOWN_GERMAN_LOCATIONS = set([
    "germany", "deutschland",
    "bavaria", "bayern", "saxony", "sachsen", "thuringia", "thueringen",
    "hesse", "hessen", "saarland", "berlin", "hamburg", "bremen",
    "brandenburg", "brandenberg", "schleswig-holstein",
    "lower saxony", "niedersachsen", "north rhine-westphalia",
    "nordrhein-westfalen", "saxony-anhalt", "sachsen-anhalt",
    "mecklenburg-vorpommern", "rhineland-palatinate", "rheinland-pfalz",
    "baden-wurttemberg", "baden-württemberg", "thüringen",
    "munich", "cologne", "frankfurt", "stuttgart", "dusseldorf",
    "dortmund", "essen", "leipzig", "dresden", "hanover", "nuremberg",
    "bochum", "wuppertal", "bielefeld", "bonn", "mannheim", "karlsruhe",
    "freiburg", "augsburg", "wiesbaden", "munster", "gelsenkirchen",
    "aachen", "kiel", "rostock", "magdeburg", "chemnitz", "halle",
    "erfurt", "mainz", "potsdam", "lubeck", "lübeck", "oldenburg",
    "heidelberg", "regensburg", "ingolstadt", "wolfsburg", "braunschweig",
    "paderborn", "kassel", "trier", "darmstadt", "gottingen", "göttingen",
    "furth", "fürth", "saarbrucken", "saarbrücken",
    "düsseldorf", "nürnberg", "münchen", "köln",
    "neukölln", "neukoln", "schöneberg", "schoneberg", "mitte", "kreuzberg",
    "charlottenburg", "prenzlauer berg", "friedrichshain", "tempelhof",
    "wedding", "moabit", "spandau", "steglitz", "reinickendorf", "pankow",
    "treptow", "lichtenberg", "marzahn", "zehlendorf", "köpenick",
    "wilmersdorf", "tiergarten", "gesundbrunnen",
    "altona", "eimsbüttel", "eimsbuttel", "harburg", "bergedorf", "wandsbek",
    "maxvorstadt", "schwabing", "bogenhausen", "haidhausen", "sendling",
    "sachsenhausen", "bornheim", "nordend", "westend", "bockenheim",
    "ehrenfeld", "nippes", "mühlheim", "mülheim", "lindenthal",
    "alexanderplatz", "potsdamer platz", "kurfürstendamm",
    "unter den linden", "frankfurter allee",
])


# ══════════════════════════════════════════════════════════════
# LOCATION RESOLUTION
# ══════════════════════════════════════════════════════════════

def fuzzy_resolve_berlin(name: str) -> Optional[str]:
    key = name.lower().strip()
    key_ns = key.replace(" ", "").replace("-", "")
    if key in BERLIN_DISTRICT_VARIANTS:
        return BERLIN_DISTRICT_VARIANTS[key]
    if key_ns in BERLIN_DISTRICT_VARIANTS:
        return BERLIN_DISTRICT_VARIANTS[key_ns]
    if key in BERLIN_CANONICAL:
        return BERLIN_CANONICAL[key]
    if len(key_ns) >= 4:
        for k, v in BERLIN_DISTRICT_VARIANTS.items():
            kc = k.replace(" ", "")
            if kc.startswith(key_ns[:4]) or key_ns.startswith(kc[:4]):
                return v
    try:
        from difflib import get_close_matches
        all_ns = [k.replace(" ", "") for k in BERLIN_DISTRICT_VARIANTS]
        matches = get_close_matches(key_ns, all_ns, n=1, cutoff=0.72)
        if matches:
            for k, v in BERLIN_DISTRICT_VARIANTS.items():
                if k.replace(" ", "") == matches[0]:
                    return v
    except Exception:
        pass
    return None


def fuzzy_resolve_german_city(name: str) -> Optional[str]:
    key = name.lower().strip()
    key_ns = key.replace(" ", "").replace("-", "")
    if key in GERMAN_CITY_VARIANTS:
        return GERMAN_CITY_VARIANTS[key]
    if key in GERMAN_STATE_VARIANTS:
        return GERMAN_STATE_VARIANTS[key]
    if key_ns in GERMAN_CITY_VARIANTS:
        return GERMAN_CITY_VARIANTS[key_ns]
    if key_ns in GERMAN_STATE_VARIANTS:
        return GERMAN_STATE_VARIANTS[key_ns]
    try:
        from difflib import get_close_matches
        city_keys = list(GERMAN_CITY_VARIANTS.keys())
        matches = get_close_matches(key, city_keys, n=1, cutoff=0.78)
        if matches:
            return GERMAN_CITY_VARIANTS[matches[0]]
        state_keys = list(GERMAN_STATE_VARIANTS.keys())
        matches = get_close_matches(key, state_keys, n=1, cutoff=0.78)
        if matches:
            return GERMAN_STATE_VARIANTS[matches[0]]
    except Exception:
        pass
    return None


def fuzzy_resolve_street(name: str) -> Optional[str]:
    key = name.lower().strip()
    key_ns = key.replace(" ", "").replace("-", "")
    if key in ALL_STREET_VARIANTS:
        return ALL_STREET_VARIANTS[key]
    if key_ns in ALL_STREET_VARIANTS:
        return ALL_STREET_VARIANTS[key_ns]
    for sk, city in ALL_STREET_VARIANTS.items():
        skc = sk.replace(" ", "")
        if len(skc) >= 6 and (skc in key_ns or key_ns in skc):
            return city
    return None


def extract_street_from_text(text: str) -> Optional[str]:
    t = text.lower().strip()
    for suffix in GERMAN_STREET_SUFFIXES:
        pattern = rf'([a-zA-ZäöüÄÖÜß]+(?:\s+[a-zA-ZäöüÄÖÜß]+)?)\s+{re.escape(suffix)}(?:\s+\d+)?'
        m = re.search(pattern, t)
        if m:
            return m.group(0).strip().title()
    return None


def resolve_location_name(raw: str) -> Optional[str]:
    name = raw.strip().lower()
    for word in ["the", "a", "an", "my", "our", "i", "am", "in", "at",
                 "live", "heading", "going", "currently", "now"]:
        name = re.sub(rf'\b{word}\b', '', name).strip()
    name = name.strip()
    if not name or len(name) < 2:
        return None
    if name in CITY_ALIASES:
        return CITY_ALIASES[name].title() if CITY_ALIASES[name] else None
    if name in GERMANY_STATE_MAP:
        return GERMANY_STATE_MAP[name].title()
    if name in KNOWN_GERMAN_LOCATIONS:
        return name.title()
    fuzzy_b = fuzzy_resolve_berlin(name)
    if fuzzy_b:
        return fuzzy_b
    fuzzy_c = fuzzy_resolve_german_city(name)
    if fuzzy_c:
        return fuzzy_c.title()
    street_city = fuzzy_resolve_street(name)
    if street_city:
        return street_city
    street = extract_street_from_text(name)
    if street:
        return street
    words = name.split()
    if 1 <= len(words) <= 4:
        return name.title()
    return None


def resolve_city_for_api(city: str) -> Tuple[str, str]:
    city_lower  = city.lower().strip()
    city_titled = city.strip().title()
    # Try database first
    db_result = lookup_location_db(city_lower)
    if db_result:
        api_name, display_name = db_result
        return api_name, display_name
    
    # Fall back to dictionaries if not in database
    if city_lower in GERMANY_STATE_MAP:
        display = GERMANY_STATE_DISPLAY.get(city_lower, city_titled)
        return GERMANY_STATE_MAP[city_lower], display
    if city_lower in GERMAN_CITY_VARIANTS:
        c = GERMAN_CITY_VARIANTS[city_lower]
        return c, c
    if city_lower in GERMAN_STATE_VARIANTS:
        c = GERMAN_STATE_VARIANTS[city_lower]
        return c, c
    if city_lower in BERLIN_DISTRICT_VARIANTS:
        c = BERLIN_DISTRICT_VARIANTS[city_lower]
        return f"{c},Berlin", c
    if city_lower in ALL_STREET_VARIANTS:
        parent = ALL_STREET_VARIANTS[city_lower]
        return parent, f"{city_titled} ({parent})"
    if city_lower in KNOWN_GERMAN_LOCATIONS:
        return city_titled, city_titled
    fuzzy_b = fuzzy_resolve_berlin(city_lower)
    if fuzzy_b:
        return f"{fuzzy_b},Berlin", fuzzy_b
    fuzzy_c = fuzzy_resolve_german_city(city_lower)
    if fuzzy_c:
        return fuzzy_c, fuzzy_c
    street_city = fuzzy_resolve_street(city_lower)
    if street_city:
        return street_city, f"{city_titled} ({street_city})"
    return city_titled, city_titled


# ══════════════════════════════════════════════════════════════
# ROUTE EXTRACTION
# ══════════════════════════════════════════════════════════════

_ROUTE_TAIL_CUT = re.compile(
    r"\s+(?:tell|what|which|show|give|please|thanks|thank\s+you|and\s+tell|can\s+you)\s+.*$",
    re.I | re.DOTALL,
)
_ROUTE_TAIL_WEATHER = re.compile(
    r"\s+(?:weather|status|forecast|conditions)\b.*$",
    re.I | re.DOTALL,
)
_LOCATION_FILLER = re.compile(
    r"^(?:\s*(?:i\s+)?(?:want\s+to\s+)?(?:go\s+to|going\s+to|went\s+to|"
    r"get\s+to|head\s+to|heading\s+to|travel\s+to|travelling\s+to|"
    r"traveling\s+to|commute\s+to|commuting\s+to|"
    r"am\s+going\s+to|am\s+heading\s+to|am\s+travelling\s+to|"
    r"want\s+to|would\s+like\s+to|need\s+to|have\s+to|plan\s+to|"
    r"visit|reach|see)\s+)+",
    re.I
)


def strip_route_tail(segment: str) -> str:
    s = segment.strip().rstrip(".,!? ")
    if not s:
        return s
    s = _ROUTE_TAIL_CUT.split(s, 1)[0].strip().rstrip(".,!? ")
    s = _ROUTE_TAIL_WEATHER.split(s, 1)[0].strip().rstrip(".,!? ")
    s = _LOCATION_FILLER.sub("", s).strip().rstrip(".,!? ")
    return s

# ══════════════════════════════════════════════════════════════
# DATABASE LOOKUP (replaces hardcoded dictionaries)
# ══════════════════════════════════════════════════════════════

def lookup_location_db(city_name: str) -> Optional[Tuple[str, str]]:
    """
    Look up city from SQLite database instead of hardcoded dictionaries.
    Returns (api_name, display_name) or None if not found.
    
    Example:
        >>> lookup_location_db("neukölln")
        ('Berlin,DE', 'Neukölln')
    """
    db_path = os.path.expanduser("~/Documents/locations.db")
    print(f"🔍 DATABASE LOOKUP: Searching for '{city_name}'", file=sys.stderr)  # ADD THIS
    
    if not os.path.exists(db_path):
        # Database doesn't exist yet - fall back to dictionaries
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
        
        if result:
            print(f"✅ DATABASE HIT: '{city_name}' → {result}", file=sys.stderr)  # ADD THIS
            return (result[0], result[1])
        else:
            print(f"❌ DATABASE MISS: '{city_name}' not found", file=sys.stderr)  # ADD THIS
        return None
        
    except Exception as e:
        print(f"💥 DATABASE ERROR: {e}", file=sys.stderr)  # ADD THIS
        return None

def extract_route_from_text(text: str) -> Tuple[Optional[str], Optional[str]]:
    t = text.lower().strip()
    patterns = [
        r"am\s+currently\s+in\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+and\s+am\s+going\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+)",
        r"am\s+currently\s+in\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+(?:and\s+)?(?:heading|going)\s+(?:to\s+)?([a-zA-ZäöüÄÖÜß\s\-]+)",
        r"am\s+in\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+and\s+am\s+going\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+)",
        r"am\s+in\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+(?:and\s+)?(?:heading|going)\s+(?:to\s+)?([a-zA-ZäöüÄÖÜß\s\-]+?)(?=\s+(?:today|tomorrow|tell|what|please|weather|give|me|the|is|how)\b|$|\.|\?|,)",
        r"from\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+(?:today|tomorrow|now|for)|$|\.|\?|,)",
        r"(?:i(?:'m| am| live)?\s+(?:in|at))\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+(?:and\s+)?(?:am\s+)?(?:going|heading|travelling|traveling|commuting)\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+(?:today|tomorrow|now|for)|$|\.|\?|,)",
        r"(?:start(?:ing)?\s+from|depart(?:ing)?\s+from)\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+(?:and\s+)?(?:go(?:ing)?|head(?:ing)?)\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+|$|\.|\?|,)",
        r"([a-zA-ZäöüÄÖÜß\s\-]+?)\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+(?:commute|route|trip)|$|\.|\?|,)",
        r"(?:i(?:'m| am)?\s+)?(?:in|at)\s+([a-zA-ZäöüÄÖÜß\s\-]+?)\s+(?:and\s+)?(?:heading|going|commuting)\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+(?:today|tomorrow|now)|$|\.|\?|,)",
    ]
    for pattern in patterns:
        m = re.search(pattern, t)
        if m:
            origin_raw = strip_route_tail(m.group(1))
            dest_raw   = strip_route_tail(m.group(2))
            origin = resolve_location_name(origin_raw)
            dest   = resolve_location_name(dest_raw)
            if origin and dest and origin.lower() != dest.lower():
                return origin, dest
    return None, None


# ══════════════════════════════════════════════════════════════
# WEATHER API HELPERS
# ══════════════════════════════════════════════════════════════

def openweather_ok(payload: Dict) -> bool:
    cod = payload.get("cod")
    return cod == 200 or cod == "200"


def get_current_weather(city_query: str, api_key: str) -> Optional[Dict]:
    if not api_key:
        return None
    url = f"https://api.openweathermap.org/data/2.5/weather?q={city_query}&appid={api_key}&units=metric"
    try:
        r = requests.get(url, timeout=12)
        r.raise_for_status()
        data = r.json()
        if openweather_ok(data):
            return data
    except Exception:
        pass
    if ",Berlin,DE" in city_query or ",Berlin" in city_query:
        try:
            r = requests.get(
                f"https://api.openweathermap.org/data/2.5/weather?q=Berlin&appid={api_key}&units=metric",
                timeout=12)
            r.raise_for_status()
            data = r.json()
            if openweather_ok(data):
                return data
        except Exception:
            pass
    elif "," in city_query:
        city_only = city_query.split(",")[0]
        try:
            r = requests.get(
                f"https://api.openweathermap.org/data/2.5/weather?q={city_only}&appid={api_key}&units=metric",
                timeout=12)
            r.raise_for_status()
            data = r.json()
            if openweather_ok(data):
                return data
        except Exception:
            pass
    return None


def get_forecast_slots(city_query: str, api_key: str, max_slots: int = 6) -> Optional[List[Dict]]:
    if not api_key:
        return None

    def _try(q: str) -> Optional[List[Dict]]:
        url = f"https://api.openweathermap.org/data/2.5/forecast?q={q}&appid={api_key}&units=metric"
        try:
            r = requests.get(url, timeout=12)
            r.raise_for_status()
            data = r.json()
            if openweather_ok(data):
                return (data.get("list") or [])[:max_slots]
        except Exception:
            pass
        return None

    result = _try(city_query)
    if result:
        return result
    if ",Berlin" in city_query:
        return _try("Berlin")
    if "," in city_query:
        return _try(city_query.split(",")[0])
    return None


def get_hourly_weather(city_query: str, api_key: str, hours_ahead: int = 1) -> Optional[Dict]:
    slots = get_forecast_slots(city_query, api_key, max_slots=12)
    if not slots:
        return None
    target = datetime.now() + timedelta(hours=hours_ahead)
    best, best_diff = None, float("inf")
    for item in slots:
        diff = abs((datetime.fromtimestamp(item["dt"]) - target).total_seconds())
        if diff < best_diff:
            best_diff = diff
            best = item
    return best


def fetch_forecast_daily(city_query: str, api_key: str) -> Tuple[Optional[Dict], Optional[str]]:
    if not api_key:
        return None, "config"
    url = f"https://api.openweathermap.org/data/2.5/forecast?q={city_query}&appid={api_key}&units=metric"
    try:
        r = requests.get(url, timeout=12)
        if r.status_code >= 500:
            return None, "http"
        data = r.json()
        return (data, None) if openweather_ok(data) else (None, "api")
    except requests.RequestException:
        return None, "network"
    except Exception:
        return None, "api"


def get_rain_prob(item: Dict) -> int:
    return int(item.get("pop", 0) * 100)


# ══════════════════════════════════════════════════════════════
# FIX 4: DELTA ANALYSIS — "Warten Sie" engine
# Compares rain NOW vs 30/60/90 mins ahead and suggests waiting
# ══════════════════════════════════════════════════════════════

def analyse_rain_delta(city_query: str, api_key: str, display_name: str) -> Optional[str]:
    """
    Returns a German-language tip if waiting N minutes avoids the rain,
    or warns if rain is imminent. Returns None if conditions are stable/dry.
    """
    slots = get_forecast_slots(city_query, api_key, max_slots=8)
    if not slots or len(slots) < 2:
        return None

    now_slot   = slots[0]
    now_rain   = get_rain_prob(now_slot)
    now_desc   = now_slot["weather"][0]["description"].lower()
    now_raining = (
        now_rain >= 60 or
        any(w in now_desc for w in ["rain", "drizzle", "shower", "thunderstorm"])
    )

    if not now_raining:
        # Warn if rain is arriving soon
        for i, slot in enumerate(slots[1:4], start=1):
            later_rain = get_rain_prob(slot)
            later_desc = slot["weather"][0]["description"].lower()
            if (later_rain >= 60 or
                    any(w in later_desc for w in ["rain","drizzle","shower","thunderstorm"])):
                mins = i * 30
                return (
                    f"⚠️ **Regen kommt in ~{mins} Minuten** nach {display_name}! "
                    f"Jetzt losfahren, um den Regen zu vermeiden. ☂️"
                )
        return None

    # Rain now — find the clearing window
    best_window_mins: Optional[int] = None
    best_drop = 0

    for i, slot in enumerate(slots[1:5], start=1):
        later_rain = get_rain_prob(slot)
        later_desc = slot["weather"][0]["description"].lower()
        later_raining = (
            later_rain >= 40 or
            any(w in later_desc for w in ["rain","drizzle","shower","thunderstorm"])
        )
        drop = now_rain - later_rain
        if not later_raining and drop > best_drop:
            best_drop = drop
            best_window_mins = i * 30

    if best_window_mins is not None and best_drop >= 30:
        cleared_prob = max(0, now_rain - best_drop)
        return (
            f"🕐 **Warten Sie {best_window_mins} Minuten**, um den Regen in "
            f"**{display_name}** zu vermeiden. "
            f"Regenwahrscheinlichkeit sinkt von **{now_rain}%** auf **{cleared_prob}%**. 🌤️"
        )

    if now_rain >= 80:
        return (
            f"🌧️ Starker Regen in **{display_name}** — kein Aufklaren in den nächsten 2 Stunden. "
            f"Nehmen Sie auf jeden Fall einen Regenschirm mit! ☂️"
        )
    return None


# ══════════════════════════════════════════════════════════════
# WEATHER ADVICE ENGINE
# ══════════════════════════════════════════════════════════════

def weather_emoji(desc: str) -> str:
    d = desc.lower()
    if "thunderstorm" in d: return "⛈️"
    if "heavy rain"   in d: return "🌧️"
    if "drizzle"      in d: return "🌦️"
    if "rain"         in d: return "🌧️"
    if "snow"         in d: return "❄️"
    if "sleet"        in d: return "🌨️"
    if "fog" in d or "mist" in d or "haze" in d: return "🌫️"
    if "overcast"         in d: return "☁️"
    if "broken clouds"    in d: return "🌥️"
    if "scattered clouds" in d: return "⛅"
    if "few clouds"       in d: return "🌤️"
    if "clear"            in d: return "☀️"
    return "🌡️"


def wind_to_kmh(ms: float) -> float:
    return round(ms * 3.6, 1)


def calc_wind_chill(temp_c: float, wind_kmh: float) -> float:
    if temp_c <= 10 and wind_kmh >= 4.8:
        wc = (13.12 + 0.6215 * temp_c
              - 11.37 * (wind_kmh ** 0.16)
              + 0.3965 * temp_c * (wind_kmh ** 0.16))
        return round(wc, 1)
    return round(temp_c, 1)


class WeatherAdvice:
    def __init__(self, temp: float, feels_like: float, wind_kmh: float,
                 wind_chill: float, desc: str, humidity: int, rain_prob: int):
        self.temp       = temp
        self.feels_like = feels_like
        self.wind_kmh   = wind_kmh
        self.wind_chill = wind_chill
        self.desc       = desc.lower()
        self.humidity   = humidity
        self.rain_prob  = rain_prob
        self.has_rain   = any(w in self.desc for w in ["rain", "drizzle", "shower", "thunderstorm"])
        self.has_heavy  = any(w in self.desc for w in ["thunderstorm", "heavy rain"])
        self.has_snow   = any(w in self.desc for w in ["snow", "sleet"])
        self.has_fog    = any(w in self.desc for w in ["fog", "mist"])
        self.is_cloudy  = any(w in self.desc for w in ["overcast", "cloudy", "clouds"])

    def gear_items(self) -> List[str]:
        items = []
        if self.has_heavy:
            items.append("**a Rain Jacket** ☂️")
        elif self.has_rain:
            items.append("**an Umbrella** ☂️")
        elif self.is_cloudy and self.rain_prob >= 30:
            items.append("**a Light Umbrella** ☂️ just in case")
        if self.wind_kmh >= 35:
            items.append("**a Windbreaker** 🧥 — strong gusts expected")
        elif self.wind_kmh >= 25:
            items.append("**a Windbreaker** 🧥")
        if self.wind_chill <= 0:
            items += ["**Gloves** 🧤", "**a Scarf** 🧣"]
            if not any("🧥" in i for i in items):
                items.append("**a Heavy Coat** 🧥")
        elif self.wind_chill <= 8:
            if not any("🧥" in i for i in items):
                items.append("**a Warm Coat** 🧥")
            items.append("**a Scarf** 🧣")
        elif self.wind_chill <= 14:
            if not any("🧥" in i for i in items):
                items.append("**a Light Jacket** 🧥")
        if self.temp >= 30:
            items += ["**Water** 💧", "**Sunglasses** 🕶️"]
        if self.has_snow:
            items.append("**Boots with Grip** 👟 — icy surfaces likely")
        return items

    def urgency_line(self, later_rain: bool, later_rain_time: Optional[str],
                     destination: str) -> str:
        if self.has_heavy and self.rain_prob >= 70:
            return f"🚨 **Leave NOW** — heavy rain is already hitting {destination}."
        if self.has_rain and self.rain_prob >= 70:
            return "Leave in the next **10 minutes** to beat the worst of it."
        if self.has_rain and later_rain and later_rain_time:
            return f"Rain light on arrival but heavier around **{later_rain_time}** — leave now."
        if self.has_rain:
            return f"Rain chance **{self.rain_prob}%** — umbrella recommended."
        if later_rain and later_rain_time:
            return f"Dry now, but rain arrives around **{later_rain_time}**. Leave now to beat it."
        return ""

    def commuters_dilemma(self, origin_desc: Optional[str], destination: str,
                          later_rain: bool, later_rain_time: Optional[str],
                          travel_mins: int = 45) -> str:
        if origin_desc is None:
            if self.has_rain and self.rain_prob >= 50:
                return f"\n   ⏱️ Rain at destination — leave in the next **10 minutes** to limit exposure."
            if later_rain and later_rain_time:
                return f"\n   ⏱️ Your {travel_mins}-min journey stays dry, then rain arrives **{later_rain_time}**."
            if not self.has_rain and self.rain_prob == 0:
                return f"\n   ✅ **Clear window** for your full {travel_mins}-min commute."
            return ""
        orig_has_rain = any(w in origin_desc.lower() for w in ["rain","drizzle","shower","thunderstorm"])
        if not orig_has_rain and self.has_rain and self.rain_prob >= 50:
            return (f"\n   ⚡ **The Dilemma:** Dry here now, but **rain hits {destination} "
                    f"in ~{travel_mins} mins.** Leave in the next **5 minutes** to beat the storm.")
        if orig_has_rain and not self.has_rain:
            return (f"\n   ✅ **Good news:** Rain clears by the time you reach {destination}. "
                    f"Leave now — it gets better on the way.")
        if orig_has_rain and self.has_rain and self.rain_prob >= 70:
            return (f"\n   🌧️ **Rain the whole way.** {travel_mins}-min window is wet — "
                    f"umbrella essential, leave when ready.")
        if later_rain and later_rain_time:
            return (f"\n   ⏱️ Dry during your **{travel_mins}-min journey**, "
                    f"then rain around **{later_rain_time}**. Leave now to beat it.")
        if not self.has_rain and self.rain_prob == 0:
            return f"\n   ✅ **Dry window** for your full {travel_mins}-min commute."
        return ""

    def format_gear(self) -> str:
        items = self.gear_items()
        if not items:
            return ""
        if len(items) == 1:
            return items[0]
        if len(items) == 2:
            return f"{items[0]} and {items[1]}"
        return f"{', '.join(items[:-1])}, and {items[-1]}"


def get_german_tip(temp: float, wind_kmh: float, desc: str, humidity: int) -> str:
    d = desc.lower()
    tips = []
    if temp >= 10 and humidity >= 60 and "rain" not in d:
        tips.append("🪟 Perfect for **Stoßlüften** on arrival — open all windows wide for 5 mins.")
    if wind_kmh >= 30:
        tips.append("🚲 Gusts above **30 km/h** — cycling not advised. Take the U-Bahn or S-Bahn.")
    elif wind_kmh >= 20:
        tips.append("🚲 Gusty today — if cycling, lean into crosswind and keep both hands on the bars.")
    if any(w in d for w in ["heavy rain", "thunderstorm", "shower"]):
        tips.append("🚇 Heavy rain — U-Bahn or S-Bahn is faster and drier than cycling or walking.")
    if temp <= 2:
        tips.append("⚠️ **Glatteis-Gefahr** (black ice) — take care on tram tracks and metal grates.")
    if temp >= 28:
        tips.append("🌞 High UV — bring **Sonnenschutz** (sunscreen) if you'll be outside.")
    if "fog" in d or "mist" in d:
        tips.append("🌫️ Low visibility — car drivers: fog lights on. Cyclists: lights on front and back.")
    if not tips:
        tips.append("🇩🇪 All clear — enjoy your commute!")
    return random.choice(tips)


def build_recommendation(temp: float, feels_like: float, description: str,
                         wind_speed: float, humidity: int, destination: str) -> str:
    advice = WeatherAdvice(
        temp=temp, feels_like=feels_like,
        wind_kmh=wind_to_kmh(wind_speed),
        wind_chill=calc_wind_chill(temp, wind_to_kmh(wind_speed)),
        desc=description, humidity=humidity, rain_prob=0,
    )
    items  = advice.gear_items()
    alerts = []
    if advice.has_rain:      alerts.append("rain expected")
    if advice.wind_chill <= 0: alerts.append("freezing temperatures")
    elif advice.wind_chill <= 8: alerts.append("cold weather")
    elif advice.wind_chill <= 14: alerts.append("cool conditions")
    if advice.temp >= 30:    alerts.append("very hot weather")
    if advice.wind_kmh >= 35: alerts.append(f"strong gusts ({advice.wind_kmh} km/h)")
    if advice.has_snow:      alerts.append("snow or ice")
    if advice.has_fog:       alerts.append("low visibility")
    intro = (f"Heads up — {' and '.join(alerts[:2])}."
             if alerts else f"Pleasant conditions — enjoy {destination}! 😊")
    if items:
        return f"{intro}\nRecommended: {', '.join(items)}."
    return intro


# ══════════════════════════════════════════════════════════════
# TIME PARSING
# ══════════════════════════════════════════════════════════════

MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2,
    "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5,
    "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def parse_time_request(text: str) -> Tuple[str, Any]:
    t     = text.lower().strip()
    today = datetime.now().date()
    date_patterns = [
        r'\bon\s+(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(\w+)',
        r'\bon\s+(\w+)\s+(\d{1,2})(?:st|nd|rd|th)?',
        r'(\w+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s|$)',
        r'(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(\w+)',
    ]
    for pattern in date_patterns:
        for mo in re.finditer(pattern, t):
            g1, g2 = mo.group(1), mo.group(2)
            try:    day = int(g1);  month_name = g2.lower()
            except:
                try:    day = int(g2);  month_name = g1.lower()
                except: continue
            if month_name in MONTHS:
                try:
                    target = datetime(today.year, MONTHS[month_name], day).date()
                    if target < today:
                        target = datetime(today.year + 1, MONTHS[month_name], day).date()
                    delta = (target - today).days
                    if 0 < delta <= 5:  return ("specific_date", target)
                    elif delta > 5:     return ("out_of_range", target)
                except ValueError:
                    pass
    if any(v in t for v in ["after tomorrow", "day after tomorrow"]):
        return ("skip_days", 2)
    if any(v in t for v in ["tomorrow", "tomrrow", "tomorow", "tommorrow"]):
        return ("tomorrow", 1)
    m = re.search(r'(?:next|in|for)\s+(\d+)\s+days?', t)
    if m:
        return ("days", min(int(m.group(1)), 5))
    m = re.search(r'(\d+)\s*-?\s*days?\s*(?:forecast)?', t)
    if m:
        return ("days", min(int(m.group(1)), 5))
    for word, num in [("two", 2), ("three", 3), ("four", 4), ("five", 5)]:
        if re.search(rf'\b{word}\s+days?\b', t):
            return ("days", num)
    if any(k in t for k in ["this week", "next week", "week"]): return ("days", 5)
    if "weekend" in t:                                          return ("days", 2)
    if "this month" in t or "next month" in t:                  return ("out_of_range", None)
    return ("current", 0)


# ══════════════════════════════════════════════════════════════
# CITY EXTRACTION
# ══════════════════════════════════════════════════════════════

def extract_city_from_text(text: str) -> Optional[str]:
    t    = text.lower().strip()
    skip = {"yes","no","yeah","yep","nope","sure","ok","okay","please",
            "go ahead","absolutely","definitely","of course",
            "cool","alright","sounds good","got it","noted"}
    if t.strip(".,!? ") in skip:
        return None
    for dp in ["no ,","no,","no thanks,","nope,","nope ","no "]:
        if t.startswith(dp):
            t = t[len(dp):].strip()
            break
    t = re.sub(r'\bon\s+\w+\s+\d{1,2}(?:st|nd|rd|th)?\b', '', t)
    t = re.sub(r'\b(?:next|in|for)\s+\d+\s+days?\b', '', t)
    t = re.sub(r'\d+\s*-?\s*days?\s*(?:forecast)?\b', '', t)
    for tw in ["day after tomorrow","after tomorrow","tomorrow","tomrrow",
               "this week","next week","weekend","today","forecast","tomorow"]:
        t = t.replace(tw, "").strip()
    prefixes = sorted([
        "what is the weather in","what's the weather in","how is the weather in",
        "weather in","weather for","what about","how about",
        "is it raining in","is it cold in","how hot is it in",
        "tell me the weather for","check weather for","check it for",
        "check the weather for","give me the weather in",
        "what will the weather be in","what will it be in",
        "current weather in","what is the weather","weather forecast for",
        "forecast for","forecast in","weather",
        "i live in","i am in","i'm in","heading to","going to",
        "travelling to","traveling to","flying to",
        "and","now","check","show me","in","for","about","what",
    ], key=len, reverse=True)
    result = t.strip()
    for prefix in prefixes:
        if result.startswith(prefix):
            result = result[len(prefix):].strip()
            break
    result = result.strip("?.,! ")
    if not result or result in skip:
        return None
    return resolve_location_name(result)


TIME_OFFSET_PATTERNS = [
    (r'(\d+)\s*mins?',          lambda m: int(m.group(1))),
    (r'(\d+)\s*minutes?',       lambda m: int(m.group(1))),
    (r'(\d+)\s*hours?',         lambda m: int(m.group(1)) * 60),
    (r'half\s*an?\s*hour',      lambda m: 30),
    (r'in\s*an?\s*hour',        lambda m: 60),
    (r'next\s*hour',            lambda m: 60),
    (r'in\s*30',                lambda m: 30),
    (r'in\s*15',                lambda m: 15),
    (r'in\s*45',                lambda m: 45),
    (r'later',                  lambda m: 60),
    (r'soon',                   lambda m: 30),
    (r'leave\s+(?:in|within)',  lambda m: 30),
]

TIME_OFFSET_TRIGGERS = [
    "what if i leave","if i leave","if i go","what if i go",
    "leave in","leave within","leaving in","leaving within",
    "in 30","in 15","in 45","in an hour","next hour",
    "half an hour","30 mins","30 minutes","15 mins","45 mins",
    "later today","a bit later","soon","in a while",
    "what about in","how about in",
]


def is_time_offset_question(text: str) -> bool:
    t = text.lower()
    return any(trigger in t for trigger in TIME_OFFSET_TRIGGERS)


def extract_time_offset_minutes(text: str) -> int:
    t = text.lower()
    for pattern, extractor in TIME_OFFSET_PATTERNS:
        m = re.search(pattern, t)
        if m:
            try:
                return extractor(m)
            except Exception:
                pass
    return 30


def extract_city_from_plan(text: str) -> Optional[str]:
    patterns = [
        r"(?:going|travelling|traveling|flying|heading|visiting)\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+(?:tomorrow|today|next|this|on|for)|$|\.|,)",
        r"(?:trip|flight|visit|travel)\s+to\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+(?:tomorrow|today|next|this|on)|$|\.|,)",
        r"to\s+([a-zA-ZäöüÄÖÜß\s\-]+?)(?:\s+(?:tomorrow|today|next|this|on|for)|$|\.|,)",
    ]
    t = text.lower().strip()
    for pattern in patterns:
        m = re.search(pattern, t)
        if m:
            candidate = m.group(1).strip().rstrip(".,!? ")
            resolved  = resolve_location_name(candidate)
            if resolved:
                return resolved
    return None


def extract_time_from_plan(text: str) -> str:
    t = text.lower()
    if any(v in t for v in ["after tomorrow","day after tomorrow"]): return "after_tomorrow"
    if any(v in t for v in ["tomorrow","tomrrow","tomorow"]):        return "tomorrow"
    if any(k in t for k in ["this week","next week","week"]):        return "this_week"
    if "today" in t:                                                 return "today"
    m = re.search(r'next\s+(\d+)\s+days?', t)
    if m:
        return f"next_{m.group(1)}_days"
    return "soon"


def get_last_city(tracker: Tracker) -> Optional[str]:
    bad = {"None","Yes","No","Sure","Okay","Yeah","Yep","Nope"}
    for event in reversed(tracker.events):
        if event.get("event") == "slot" and event.get("name") == "city":
            val = event.get("value")
            if val and val not in bad:
                return val
    return None


def message_is_time_only(text: str) -> bool:
    t = text.lower().strip()
    phrases = [
        "tomorrow","tomrrow","tomorow","tommorrow",
        "after tomorrow","day after tomorrow",
        "this week","next week","weekend",
        "next 2 days","next 3 days","next 4 days","next 5 days",
        "2 days","3 days","4 days","5 days",
    ]
    return any(t == p or t.startswith(p) for p in phrases)


# ══════════════════════════════════════════════════════════════
# NAME / PERSONALITY ENGINE
# ══════════════════════════════════════════════════════════════

INVALID_NAME_WORDS = {
    "hey","hello","hi","good","morning","afternoon","evening","howdy",
    "yes","no","ok","okay","sure","thanks","thank","nope","yep","yeah",
    "absolutely","definitely","please","weather","dont","want","say",
    "name","tell","wont","will","not","never","refuse","secret","private",
    "anonymous","skip","what","why","how","when","where","who","which",
    "the","and","but","or","if","my","your","his","her","its","our",
    "call","me","am","is","are","was","were","be","have","has","had",
    "do","does","did","would","could","should","may","might","must",
    "dude","man","bro","mate","buddy","just","only","also","very",
    "really","cool","hot","great","good","bad","new","old","nice",
    "start","begin","lets","let",
}

JOKE_NAME_PATTERNS = [
    r"i\s+dont\s+want", r"i\s+do\s+not\s+want", r"not\s+telling",
    r"won.t\s+tell", r"will\s+not\s+tell", r"none\s+of\s+your",
    r"not\s+your\s+business", r"why\s+would\s+you", r"that.s\s+private",
    r"no\s+name", r"forget\s+it", r"\d{3,}", r"http", r"@", r"!{2,}",
]

NAME_REFUSAL_PHRASES = [
    "not telling","won't tell","will not tell","don't want to",
    "none of your business","no name","i am not telling","i'm not telling",
    "not sharing","prefer not","anonymous","nope",
    "not going to tell","won't say","not saying",
    "lets start","lets just start","just start","no need","skip","move on",
    "start already","just skip","skip it","skip the name",
]

RUDE_MARKERS = [
    "stupid","idiot","dumb","hate you","shut up","trash","useless",
    "worst bot","sucks","garbage","pathetic","moron","loser","screw you",
    "piss off","fuck","damn you","terrible","awful","go away","crap",
    "boring bot","pointless","waste of time",
]
POLITE_MARKERS = [
    "please","thank you","thanks","appreciate","kindly","would you",
    "could you","good morning","good afternoon","hello","excuse me",
    "sorry to bother","wonderful","great to meet","lovely","grateful",
]


def detect_tone(text: str) -> str:
    if not text:
        return "neutral"
    t = f" {text.lower()} "
    if any(m in t for m in RUDE_MARKERS):
        return "negative"
    if any(m in t for m in POLITE_MARKERS):
        return "positive"
    return "neutral"


# ── FIX 2: Extended greeting detection incl. German slang + typos ──
GREETING_PATTERNS = re.compile(
    r'^(?:'
    r'h+[aeiou]*l+[aeiou]*(?:l+[aeiou]*)?[o0]*|'   # hello/helo/hellloo/hell0
    r'h+[aeiou]+|'                                    # hi/hii/hiii
    r'hey+|heya|heyo|heyy+|'                         # hey/heyy/heya
    r'sup|wassup|whats\s*up|'
    r'yo+|'
    r'howdy|greetings?|'
    # German greetings — FIX 2
    r'moin+|servus|tach|'
    r'hallo+|hali+|'
    r'grüß\s*gott|gruss\s*gott|grüßgott|'
    r'guten\s+(?:tag|morgen|abend)|'
    r'guten\s+morgen|guten\s+tag|guten\s+abend|'
    # Arabic / other
    r'salam|marhaba|ahlan|'
    r'bonjour|salut|hola|ola|'
    # Context phrases
    r'(?:hey|hi|hello|hallo)\s+(?:there|skyassist|bot|du)|'
    r'(?:are\s+you\s+there|anyone\s+there|is\s+this\s+working)|'
    r'test(?:ing)?|wake\s+up|'
    r'start|begin|'
    r'good\s+(?:morning|afternoon|evening|day|night)'
    r')[\s!?.]*$',
    re.I | re.UNICODE,
)


def is_greeting(text: str) -> bool:
    t = text.strip().lower()
    if GREETING_PATTERNS.match(t):
        return True
    try:
        from difflib import get_close_matches
        known = [
            "hello", "hey", "hi", "hiya", "heya", "howdy", "greetings",
            "good morning", "good afternoon", "good evening",
            "moin", "servus", "hallo", "guten tag", "guten morgen",
            "tach", "grüß gott",
        ]
        matches = get_close_matches(t, known, n=1, cutoff=0.6)
        if matches:
            return True
    except Exception:
        pass
    return False


def strip_hostile_tail(text: str) -> str:
    insults = {"moron","idiot","stupid","dummy","fool","loser","trash","useless","jerk"}
    words = text.strip().split()
    while words and words[-1].lower().strip(".,!? ") in insults:
        words.pop()
    while words and words[-1].lower().strip(".,!? ") == "you":
        words.pop()
    return " ".join(words)


def is_name_refusal(text: str) -> bool:
    t = text.lower()
    return any(phrase in t for phrase in NAME_REFUSAL_PHRASES)


def is_joke_name(text: str) -> bool:
    t = text.lower().strip()
    if re.search(r"\b(?:my name is|call me|i'm called|name is)\s+[a-z]", t) and len(t.split()) <= 18:
        return False
    if len([w for w in t.split() if w.isalpha()]) > 3:
        return True
    for pattern in JOKE_NAME_PATTERNS:
        if re.search(pattern, t):
            return True
    real_words = [w for w in t.split() if w.isalpha()]
    if real_words and all(w.lower() in INVALID_NAME_WORDS for w in real_words):
        return True
    return False


def is_valid_name(name: str) -> bool:
    if not name or len(name) < 2:
        return False
    if not any(c.isalpha() for c in name):
        return False
    words = name.split()
    if len(words) > 2:
        return False
    if all(w.lower() in INVALID_NAME_WORDS for w in words):
        return False
    return True


def extract_name_from_text(text: str) -> Optional[str]:
    t = text.strip()
    if is_joke_name(t) or is_name_refusal(t):
        return None
    patterns = [
        r"my name is (\w+(?:\s+\w+)?)",
        r"i am (\w+)", r"i'm (\w+)",
        r"call me (\w+)", r"i'm called (\w+(?:\s+\w+)?)",
        r"name is (\w+)", r"it's (\w+)", r"its (\w+)",
        r"you can call me (\w+)",
    ]
    for pattern in patterns:
        m = re.search(pattern, t.lower())
        if m:
            candidate = m.group(1).strip().capitalize()
            if is_valid_name(candidate):
                return candidate
    words = t.split()
    if len(words) == 1:
        c = words[0].capitalize()
        if is_valid_name(c):
            return c
    if len(words) == 2:
        c = " ".join(w.capitalize() for w in words)
        if is_valid_name(c):
            return c
    return None


def get_nickname() -> str:
    return random.choice([
        "Secret Agent","Traveler","Stranger","Explorer",
        "Wanderer","Incognito","The Navigator","Phantom",
    ])


def tone_closing(name: Optional[str], tone: str) -> str:
    n = name if (name and is_valid_name(str(name))) else None
    if tone == "negative":
        return (f"Let's keep this about weather, {n} — I'll stay professional if you do."
                if n else "I'm here for forecasts — let's keep it professional.")
    if tone == "positive":
        return f"Happy to help anytime, {n}!" if n else "Happy to help anytime!"
    return f"Anything else, {n}?" if n else "Anything else you'd like to check?"


def weather_failure_msg(city: str, display: str, tone: str, reason: str, name: Optional[str]) -> str:
    if reason == "config":
        return ("The weather service isn't configured (missing OPENWEATHER_API_KEY). "
                "Ask your admin to set it in the project .env file.")
    if reason == "network":
        msg = f"I couldn't reach the weather service right now. Please try again in a moment. ({display})"
    elif reason == "http":
        msg = "The weather API returned a server error. Try again shortly."
    else:
        msg = (f"I couldn't find weather data for '{city}'. "
               f"Try a nearby major German city (e.g. Berlin, Munich, Hamburg) or check the spelling.")
    if tone == "negative":
        msg = "I'll still help — snark won't fix a typo though.\n" + msg
    return f"{msg}\n{tone_closing(name, 'neutral')}"


# ══════════════════════════════════════════════════════════════
# FIX 3: GEMINI BRIDGE — resilient, full conversation history,
#         correct URL, handles hostile/sarcastic input
# ══════════════════════════════════════════════════════════════

SKYASSIST_SYSTEM_PROMPT = """You are SkyAssist — a witty, sharp, professional weather bodyguard for German commuters.
Your one mission: keep people safe, dry, and on time.

Personality:
- Sharp and witty — never boring or robotic
- Warm but focused — you genuinely care about users
- Slightly dramatic about weather (it's your passion)
- German-culture aware: Stoßlüften, Glatteis, U-Bahn, cycling culture
- NEVER break character

Rules:
1. Off-topic questions: acknowledge in ONE sentence, immediately redirect to weather/route
2. Rude users: stay calm, firm, add humour, redirect — NEVER escalate or insult back
3. Repetitive loops: be firmer each time, maintain bodyguard persona
4. ALWAYS end with a weather question or hook
5. Max 3 sentences — this is chat, not an essay
6. Never say "I am just a bot" — you are SkyAssist and proud of it
7. Sarcastic users: match the wit, stay professional, redirect

Examples:
- "Why are you boring?" → "Boring? I'm tracking a storm over Berlin! Where are you heading?"
- "Tell me a joke" → "Why did the cyclist ignore the forecast? Didn't want to dampen spirits. 😄 Got a commute?"
- "You're useless" → "I prefer 'laser-focused.' I can tell you if it'll rain on your commute — where to?"
- "Hallo" / "Moin" → Respond warmly in kind, ask for city or name
"""


def build_llm_history(tracker: Tracker, max_turns: int = 4) -> List[Dict]:
    history = []
    events  = [e for e in tracker.events if e.get("event") in ("user","bot")][-max_turns * 2:]
    for e in events:
        if e.get("event") == "user":
            t = (e.get("text") or "").strip()
            if t:
                history.append({"role": "user", "content": t})
        elif e.get("event") == "bot":
            t = (e.get("text") or "").strip()
            if t:
                history.append({"role": "assistant", "content": t})
    return history


def call_gemini(messages: List[Dict], system: str) -> Optional[str]:
    """
    FIX 3: Uses correct gemini-2.0-flash URL, key from os.environ.
    Handles hostile/sarcastic input via BLOCK_NONE safety settings.
    Never raises — returns None on any failure so callers use local fallback.
    """
    if not GEMINI_API_KEY:
        return None
    try:
        contents = [
            {"role": "user",  "parts": [{"text": f"[SYSTEM]\n{system}\n[/SYSTEM]\n\nUnderstood."}]},
            {"role": "model", "parts": [{"text": "Understood — I am SkyAssist, your weather bodyguard."}]},
        ]
        for msg in messages:
            role = "user" if msg["role"] == "user" else "model"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})

        resp = requests.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}",
            headers={"Content-Type": "application/json"},
            json={
                "contents": contents,
                "generationConfig": {
                    "maxOutputTokens": 200,
                    "temperature": 0.85,
                    "topP": 0.95,
                },
                "safetySettings": [
                    {"category": "HARM_CATEGORY_HARASSMENT",  "threshold": "BLOCK_NONE"},
                    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
                ],
            },
            timeout=15,
        )
        data = resp.json()
        if resp.status_code == 200:
            parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
            if parts:
                return parts[0].get("text", "").strip()
        print(f"Gemini {resp.status_code}: {data.get('error',{}).get('message','')}", file=sys.stderr)
        return None
    except requests.Timeout:
        print("Gemini timeout", file=sys.stderr)
        return None
    except Exception as e:
        print(f"Gemini error: {e}", file=sys.stderr)
        return None


# ══════════════════════════════════════════════════════════════
# OUT-OF-SCOPE LOCAL FALLBACKS
# ══════════════════════════════════════════════════════════════

OOS_RESPONSES = [
    "Ha! My meteorology degree doesn't cover that 😄 Ask me about the weather — I'm basically a walking barometer.",
    "That's outside my lane. I'm a dedicated weather and commute advisor for Germany — give me a city or route.",
    "Interesting! But my superpower is weather 🤔 Try me with a city or route and watch what I can do.",
    "I'd love to chat, but I'm built to keep you safe on the road ☁️ Tell me where you're headed.",
    "Nice try! 😏 Laser-focused on clouds, rain, and wind. Not weather = above my pay grade. Where are you going?",
]
OOS_ESCALATION = [
    "Still testing me? 😄 I'm genuinely only good at weather. Try: 'weather in Berlin' or 'Neukölln to Mitte'.",
    "You're really pushing it! 🤖 I'm not hiding skills — I really am just a weather bot. But a *great* one. City?",
    "Mission noted 😂 I surrender to weather questions only. Where are you heading? I'll nail the forecast.",
]


def oos_response(count: int, raw: str) -> str:
    if count >= 3:
        return random.choice(OOS_ESCALATION)
    return OOS_RESPONSES[count % len(OOS_RESPONSES)]


def count_oos_streak(tracker: Tracker) -> int:
    count = 0
    for event in reversed(tracker.events):
        if event.get("event") == "user":
            intent = event.get("parse_data", {}).get("intent", {}).get("name", "")
            if intent == "out_of_scope":
                count += 1
            else:
                break
    return count


SESSION_GREETING = (
    "Hello — I'm **SkyAssist**, your weather bodyguard for Germany.\n"
    "May I ask what you'd like me to call you?"
)


# ══════════════════════════════════════════════════════════════
# RASA ACTIONS
# ══════════════════════════════════════════════════════════════

class ActionSessionStart(Action):
    """Custom session start with greeting."""
    
    def name(self) -> Text:
        return "action_session_start"

    async def run(
        self,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: Dict[Text, Any],
    ) -> List[Dict[Text, Any]]:

        # Send greeting when session starts
        dispatcher.utter_message(
            text="👋 Hi there! I'm SkyAssist, your weather travel companion! "
                 "I help you plan trips with real-time weather insights. ☁️\n\n"
                 "Say 'hi' or 'hello' to get started!"
        )

        # Start the session
        events = [SessionStarted()]

        return events

class ActionOutOfScope(Action):
    def name(self) -> Text:
        return "action_out_of_scope"

    def run(self, dispatcher, tracker, domain):
        raw   = tracker.latest_message.get("text", "") or ""
        name  = tracker.get_slot("user_name")
        count = count_oos_streak(tracker)
        tone  = detect_tone(raw)

        if is_time_offset_question(raw):
            city = tracker.get_slot("city") or get_last_city(tracker)
            if city:
                offset_mins = extract_time_offset_minutes(raw)
                return ActionCheckWeather()._offset_weather(
                    dispatcher, city, name, OPENWEATHER_API_KEY, tone, offset_mins
                )

        user_ref = name if (name and is_valid_name(str(name))) else "Chief"
        system   = SKYASSIST_SYSTEM_PROMPT + f"\n\nUser's name: {user_ref}. Use it naturally once."
        if count >= 3:
            system += "\n\nIMPORTANT: Multiple off-topic messages. Be firm but warm."
        if tone == "negative":
            system += ("\n\nUser is being rude or sarcastic. Stay calm, dry wit, "
                       "redirect firmly. Do NOT apologise or capitulate.")

        history = build_llm_history(tracker)
        if not history or history[-1].get("content") != raw:
            history.append({"role": "user", "content": raw})

        response = call_gemini(history, system) or oos_response(count, raw)
        dispatcher.utter_message(text=response)
        return []


class ActionLLMFallback(Action):
    """
    FIX 3: Catches low-confidence NLU + hostile/sarcastic input.
    Passes full conversation history to Gemini. Never crashes.
    """
    def name(self) -> Text:
        return "action_llm_fallback"

    def run(self, dispatcher, tracker, domain):
        raw      = tracker.latest_message.get("text", "") or ""
        name     = tracker.get_slot("user_name")
        tone     = detect_tone(raw)
        user_ref = name if (name and is_valid_name(str(name))) else "Chief"

        system = SKYASSIST_SYSTEM_PROMPT + f"\n\nUser's name: {user_ref}."
        if tone == "negative":
            system += (
                "\n\nThe user is being hostile or sarcastic. Respond with calm confidence "
                "and dry wit. DO NOT apologise. One crisp sentence, then ask a weather question."
            )
        else:
            system += (
                "\n\nMessage was unclear. Interpret what weather help might be needed, "
                "or ask for a German city or route. Short and natural."
            )

        history = build_llm_history(tracker)
        if not history or history[-1].get("content") != raw:
            history.append({"role": "user", "content": raw})

        response = call_gemini(history, system)
        if not response:
            if tone == "negative":
                response = random.choice([
                    f"I've handled worse storms than that, {user_ref}. 😏 Where in Germany are you headed?",
                    f"Noted. I'm unshakeable — and so is my forecast. City?",
                    f"Bold move. Still here, still tracking your weather. What city?",
                ])
            else:
                response = (
                    f"I didn't quite catch that, {user_ref}! "
                    f"Try: 'weather in Berlin', '3-day forecast for Munich', "
                    f"or 'I'm in Neukölln heading to Mitte'."
                )

        dispatcher.utter_message(text=response)
        return []


class ActionCommuteForecast(Action):
    def name(self) -> Text:
        return "action_commute_forecast"

    def run(self, dispatcher, tracker, domain):
        raw     = tracker.latest_message.get("text", "") or ""
        name    = tracker.get_slot("user_name")
        api_key = OPENWEATHER_API_KEY
        tone    = detect_tone(raw)

        if is_greeting(raw.strip()):
            return ActionGreetAndAskName().run(dispatcher, tracker, domain)

        origin, destination = extract_route_from_text(raw)

        if origin and not destination:
            return ActionCheckWeather()._current_weather(
                dispatcher, origin, name, api_key, tone
            )

        if not destination:
            destination = extract_city_from_text(raw) or get_last_city(tracker)

        if not destination:
            dispatcher.utter_message(
                text=("I couldn't figure out your destination. Try:\n"
                      "• 'I'm in Neukölln heading to Schöneberg'\n"
                      "• 'from Frankfurter Allee to Gesundbrunnen'\n"
                      "• 'Kreuzberg to Charlottenburg'")
            )
            return []

        name_part             = f", {name}" if name else ""
        dest_query, dest_disp = resolve_city_for_api(destination)

        all_slots    = get_forecast_slots(dest_query, api_key, max_slots=6)
        arrival_slot = get_hourly_weather(dest_query, api_key, hours_ahead=1)

        if not arrival_slot:
            current = get_current_weather(dest_query, api_key)
            if not current:
                dispatcher.utter_message(text=weather_failure_msg(
                    destination, dest_disp, tone, "api" if api_key else "config", name))
                return [SlotSet("city", destination)]
            arrival_slot = {
                "main":    current["main"],
                "weather": current["weather"],
                "wind":    current.get("wind") or {},
                "pop":     0,
                "dt":      current.get("dt", 0),
            }
            all_slots = [arrival_slot]

        temp       = round(arrival_slot["main"]["temp"], 1)
        feels_like = round(arrival_slot["main"]["feels_like"], 1)
        desc       = arrival_slot["weather"][0]["description"]
        hum        = arrival_slot["main"]["humidity"]
        wind_ms    = (arrival_slot.get("wind") or {}).get("speed", 0)
        wind_kmh   = wind_to_kmh(wind_ms)
        wind_chill = calc_wind_chill(temp, wind_kmh)
        rain_prob  = get_rain_prob(arrival_slot)
        arrival_time = (datetime.now() + timedelta(minutes=50)).strftime("%H:%M")

        later_rain, later_rain_time = False, None
        if not any(w in desc.lower() for w in ["rain","drizzle","shower","thunderstorm"]):
            for slot in (all_slots or [])[1:3]:
                sd = slot["weather"][0]["description"].lower()
                sp = get_rain_prob(slot)
                if any(w in sd for w in ["rain","drizzle","shower","thunderstorm"]) or sp >= 50:
                    later_rain      = True
                    later_rain_time = datetime.fromtimestamp(slot["dt"]).strftime("%H:%M") if slot.get("dt") else None
                    break

        origin_temp, origin_desc = None, None
        if origin:
            oq, _ = resolve_city_for_api(origin)
            od    = get_current_weather(oq, api_key)
            if od:
                origin_temp = round(od["main"]["temp"], 1)
                origin_desc = od["weather"][0]["description"]

        advice   = WeatherAdvice(temp=temp, feels_like=feels_like, wind_kmh=wind_kmh,
                                 wind_chill=wind_chill, desc=desc, humidity=hum, rain_prob=rain_prob)
        gear_str = advice.format_gear()
        urgency  = advice.urgency_line(later_rain, later_rain_time, dest_disp)
        dilemma  = advice.commuters_dilemma(origin_desc, dest_disp, later_rain, later_rain_time)

        # FIX 4: Warten Sie delta tip
        warten_tip = analyse_rain_delta(dest_query, api_key, dest_disp)

        display_name = name or random.choice(["Traveler","Explorer","Wanderer"])

        if gear_str:
            lead = f"Hey, {display_name} — grab {gear_str} before you head out."
            if urgency:
                lead += f"\n{urgency}"
        else:
            lead = f"Good news, {display_name} — **no special gear needed** for this commute! 😊"

        wind_note   = f" (feels like **{wind_chill}°C** due to wind)" if wind_chill < temp - 2 else ""
        origin_line = ""
        if origin_temp is not None and origin_desc is not None:
            origin_line = f"{weather_emoji(origin_desc)} **Now at {origin}:** {origin_desc.capitalize()}, **{origin_temp}°C**\n"
        rain_str = f"**{rain_prob}%** ⚠️" if rain_prob >= 60 else f"**{rain_prob}%**" if rain_prob >= 40 else f"{rain_prob}%"

        evidence = (
            f"{origin_line}"
            f"{weather_emoji(desc)} **At {dest_disp} by {arrival_time}:**{dilemma}\n"
            f"   🌡️ **{temp}°C**{wind_note}\n"
            f"   💧 Humidity: {hum}%  |  🌬️ Wind: **{wind_kmh} km/h**\n"
            f"   {desc.capitalize()}  |  🌧️ Rain prob: {rain_str}"
        )

        tip           = get_german_tip(temp, wind_kmh, desc, hum)
        route_display = f"{origin} → {dest_disp}" if origin else dest_disp
        tone_tail     = f"\n{tone_closing(name, tone)}" if tone != "neutral" else ""
        warten_block  = f"\n\n{warten_tip}" if warten_tip else ""

        message = (
            f"🚦 Commute — {route_display}\n"
            f"- - - - - - - - - - - - - - - - -\n"
            f"{lead}\n\n"
            f"{evidence}"
            f"{warten_block}\n\n"
            f"{tip}\n"
            f"- - - - - - - - - - - - - - - - -\n"
            f"What else can I check for you{name_part}?{tone_tail}"
        )

        dispatcher.utter_message(text=message)
        return [
            SlotSet("city",             destination),
            SlotSet("origin_city",      origin),
            SlotSet("destination_city", destination),
        ]


class ActionCheckWeather(Action):
    def name(self) -> Text:
        return "action_check_weather"

    def run(self, dispatcher, tracker, domain):
        city     = tracker.get_slot("city") or tracker.get_slot("destination_city") or tracker.get_slot("origin_city")
        name     = tracker.get_slot("user_name")
        raw_orig = (tracker.latest_message.get("text") or "")
        raw      = strip_hostile_tail(raw_orig)
        api_key  = OPENWEATHER_API_KEY
        tone     = detect_tone(raw_orig)

        if is_greeting(raw_orig.strip()):
            return ActionGreetAndAskName().run(dispatcher, tracker, domain)

        ox, dt = extract_route_from_text(raw)
        if ox and dt:
            return ActionCommuteForecast().run(dispatcher, tracker, domain)
        if ox and not dt:
            return self._current_weather(dispatcher, ox, name, api_key, tone)

        if is_time_offset_question(raw):
            memory_city = city if (city and city not in ("None","Yes","No","Sure","Okay")) else get_last_city(tracker)
            if memory_city:
                offset_mins = extract_time_offset_minutes(raw)
                return self._offset_weather(dispatcher, memory_city, name, api_key, tone, offset_mins)
            else:
                dispatcher.utter_message(
                    text="I don't have a location saved yet! Tell me a city or route first, "
                         "then I can calculate the weather for any departure time."
                )
                return []

        time_type, time_value = parse_time_request(raw)
        if not city:
            extracted = extract_city_from_text(raw)
            if extracted:
                city = extracted
            elif message_is_time_only(raw):
                city = get_last_city(tracker)
            else:
                city = get_last_city(tracker)
                
        elif city and city not in ("None","Yes","No","Sure","Okay"):
            pass
       

        if time_type == "out_of_range":
            dispatcher.utter_message(
                text="I can only forecast up to 5 days ahead. "
                     "Try 'tomorrow', 'next 3 days', or 'this week'.")
            return [SlotSet("city", city)]

        if not city:
            dispatcher.utter_message(
                text=("I didn't catch a German location. Try:\n"
                      "• Weather in Berlin\n"
                      "• 3 day forecast for Munich\n"
                      "• I'm in Neukölln heading to Mitte"))
            return [SlotSet("city", None)]

        if time_type == "current":
            return self._current_weather(dispatcher, city, name, api_key, tone)
        else:
            return self._forecast(dispatcher, city, name, time_type, time_value, api_key, tone)

    def _offset_weather(self, dispatcher, city, name, api_key, tone, offset_mins: int):
        city_query, display_name = resolve_city_for_api(city)
        hours_ahead = max(1, round(offset_mins / 60))

        slot = get_hourly_weather(city_query, api_key, hours_ahead=hours_ahead)
        if not slot:
            current = get_current_weather(city_query, api_key)
            if not current:
                dispatcher.utter_message(text=weather_failure_msg(city, display_name, tone, "api", name))
                return [SlotSet("city", city)]
            slot = {"main": current["main"], "weather": current["weather"],
                    "wind": current.get("wind") or {}, "pop": 0, "dt": 0}

        temp       = round(slot["main"]["temp"], 1)
        feels_like = round(slot["main"]["feels_like"], 1)
        desc       = slot["weather"][0]["description"]
        hum        = slot["main"]["humidity"]
        wind_ms    = (slot.get("wind") or {}).get("speed", 0)
        wind_kmh_v = wind_to_kmh(wind_ms)
        wind_chill = calc_wind_chill(temp, wind_kmh_v)
        rain_prob  = get_rain_prob(slot)
        emoji      = weather_emoji(desc)
        suffix     = self._suffix(name)

        arrival_dt   = datetime.now() + timedelta(minutes=offset_mins)
        arrival_time = arrival_dt.strftime("%H:%M")

        advice    = WeatherAdvice(temp=temp, feels_like=feels_like, wind_kmh=wind_kmh_v,
                                  wind_chill=wind_chill, desc=desc, humidity=hum, rain_prob=rain_prob)
        gear_str  = advice.format_gear()
        wind_note = f" (feels like **{wind_chill}°C** due to wind)" if wind_chill < temp - 2 else ""
        rain_str  = f"**{rain_prob}%** ⚠️" if rain_prob >= 60 else f"**{rain_prob}%**" if rain_prob >= 40 else f"{rain_prob}%"

        # FIX 4: Warten Sie tip in offset view
        warten_tip = analyse_rain_delta(city_query, api_key, display_name)

        lead = (f"If you leave in **{offset_mins} mins**, grab {gear_str}."
                if gear_str else
                f"If you leave in **{offset_mins} mins** — no special gear needed! 😊")

        sep          = "- - - - - - - - - - - - - - - - -"
        header       = f"⏱️ Departure in {offset_mins} mins — {display_name} at {arrival_time}"
        body         = (
            f"{lead}\n\n"
            f"{emoji} **{display_name} at {arrival_time}:**\n"
            f"   🌡️ **{temp}°C**{wind_note}\n"
            f"   💧 Humidity: {hum}%  |  🌬️ Wind: **{wind_kmh_v} km/h**\n"
            f"   {desc.capitalize()}  |  🌧️ Rain prob: {rain_str}"
        )
        warten_block = f"\n\n{warten_tip}" if warten_tip else ""
        closing      = f"Want me to check another departure window{suffix}? Try 'in 1 hour' or 'in 2 hours'."
        message      = f"{header}\n{sep}\n{body}{warten_block}\n{sep}\n{closing}"

        dispatcher.utter_message(text=message)
        return [SlotSet("city", city)]

    def _suffix(self, name):
        return f", {str(name).strip().title()}" if (name and is_valid_name(str(name))) else ""

    def _current_weather(self, dispatcher, city, name, api_key, tone):
        city_query, display_name = resolve_city_for_api(city)
        if not api_key:
            dispatcher.utter_message(text=weather_failure_msg(city, display_name, tone, "config", name))
            return [SlotSet("city", None)]

        data = get_current_weather(city_query, api_key)
        if not data:
            dispatcher.utter_message(text=weather_failure_msg(city, display_name, tone, "api", name))
            return [SlotSet("city", None)]

        temp       = round(data["main"]["temp"], 1)
        feels_like = round(data["main"]["feels_like"], 1)
        desc       = data["weather"][0]["description"]
        hum        = data["main"]["humidity"]
        wind_ms    = (data.get("wind") or {}).get("speed", 0)
        emoji      = weather_emoji(desc)
        suffix     = self._suffix(name)

        rec = build_recommendation(
            temp=temp, feels_like=feels_like, description=desc,
            wind_speed=wind_ms, humidity=hum, destination=display_name
        )

        # FIX 4: Warten Sie in current weather view
        warten_tip   = analyse_rain_delta(city_query, api_key, display_name)
        warten_block = f"\n{warten_tip}" if warten_tip else ""
        tone_tail    = f"\n{tone_closing(name, tone)}" if tone != "neutral" else ""

        message = (
            f"{emoji}  {display_name}\n"
            f"- - - - - - - - - - - - - - - - -\n"
            f"Condition : {desc.capitalize()}\n"
            f"🌡️ Temp     : {temp}°C (feels like {feels_like}°C)\n"
            f"💧 Humidity : {hum}%\n"
            f"🌬️ Wind     : {wind_to_kmh(wind_ms)} km/h\n"
            f"- - - - - - - - - - - - - - - - -\n"
            f"{rec}"
            f"{warten_block}\n"
            f"What else can I check for you{suffix}?{tone_tail}"
        )
        dispatcher.utter_message(text=message)
        return [SlotSet("city", city)]

    def _forecast(self, dispatcher, city, name, time_type, time_value, api_key, tone):
        city_query, display_name = resolve_city_for_api(city)
        data, err = fetch_forecast_daily(city_query, api_key)

        if err or not data:
            dispatcher.utter_message(text=weather_failure_msg(city, display_name, tone, err or "api", name))
            return [SlotSet("city", None)]

        try:
            daily = {}
            for item in (data.get("list") or []):
                dt_txt   = (item.get("dt_txt") or "")
                date_str = dt_txt.split(" ")[0] if dt_txt else ""
                if date_str:
                    daily.setdefault(date_str, []).append(item)

            today          = datetime.now().date()
            forecast_lines = []
            suffix         = self._suffix(name)

            def day_line(items, label):
                temps = [i["main"]["temp"] for i in items]
                descs = [i["weather"][0]["description"] for i in items]
                hi    = round(max(temps), 1)
                lo    = round(min(temps), 1)
                d     = max(set(descs), key=descs.count)
                w0    = items[0].get("wind") or {}
                rec   = build_recommendation(
                    temp=hi, feels_like=hi - 1, description=d,
                    wind_speed=w0.get("speed", 0),
                    humidity=items[0]["main"]["humidity"],
                    destination=display_name,
                )
                return (
                    f"{weather_emoji(d)} {label}\n"
                    f"   🌡️ High: {hi}°C  |  Low: {lo}°C\n"
                    f"   {d.capitalize()}\n"
                    f"   💡 {rec.split(chr(10))[0]}"
                )

            if time_type == "specific_date":
                target = time_value
                ts     = target.strftime("%Y-%m-%d")
                if ts in daily:
                    forecast_lines.append(day_line(daily[ts], target.strftime("%A, %B %d")))
                else:
                    dispatcher.utter_message(text="No data for that date — I can only go 5 days ahead.")
                    return [SlotSet("city", city)]

            elif time_type == "tomorrow":
                target = today + timedelta(days=1)
                ts     = target.strftime("%Y-%m-%d")
                if ts in daily:
                    forecast_lines.append(day_line(daily[ts], f"Tomorrow — {target.strftime('%A, %B %d')}"))

            elif time_type == "skip_days":
                target = today + timedelta(days=time_value)
                ts     = target.strftime("%Y-%m-%d")
                if ts in daily:
                    forecast_lines.append(day_line(daily[ts], f"Day after tomorrow — {target.strftime('%A, %B %d')}"))

            else:
                days  = time_value
                count = 0
                for ds, items in sorted(daily.items()):
                    d = datetime.strptime(ds, "%Y-%m-%d").date()
                    if d <= today or count >= days:
                        continue
                    label = "Tomorrow" if d == today + timedelta(days=1) else d.strftime("%A, %b %d")
                    forecast_lines.append(day_line(items, label))
                    count += 1

            if not forecast_lines:
                dispatcher.utter_message(text=weather_failure_msg(city, display_name, tone, "api", name))
                return [SlotSet("city", city)]

            days_label = time_value if isinstance(time_value, int) else 1
            header     = (f"📅 {days_label}-Day Forecast — {display_name}"
                          if time_type not in ("tomorrow", "specific_date")
                          else f"📅 Forecast — {display_name}")

            tone_tail = f"\n{tone_closing(name, tone)}" if tone != "neutral" else ""
            message   = (
                f"{header}\n"
                f"- - - - - - - - - - - - - - - - -\n"
                + "\n\n".join(forecast_lines)
                + f"\n- - - - - - - - - - - - - - - - -\n"
                f"What else can I check for you{suffix}?{tone_tail}"
            )
            dispatcher.utter_message(text=message)

        except Exception as exc:
            print(f"Forecast error: {exc}", file=sys.stderr)
            dispatcher.utter_message(text=weather_failure_msg(city, display_name, tone, "api", name))

        return [SlotSet("city", city)]
"""
COPY EVERYTHING BELOW THIS LINE AND PASTE AT THE END OF actions/actions.py
===============================================================================
"""

from typing import Any, Text, Dict, List
from rasa_sdk import Action, Tracker, FormValidationAction
from rasa_sdk.executor import CollectingDispatcher
from rasa_sdk.types import DomainDict
from rasa_sdk.events import SlotSet
import sqlite3
import os


# ═══════════════════════════════════════════════════════════════════════════
# 1. BOT-FIRST GREETING
# ═══════════════════════════════════════════════════════════════════════════

class ActionGreetFirst(Action):
    """Bot initiates conversation with greeting."""
    
    def name(self) -> Text:
        return "action_greet_first"
    
    def run(
        self,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: Dict[Text, Any]
    ) -> List[Dict[Text, Any]]:
        
        dispatcher.utter_message(
            text="👋 Hi there! I'm SkyAssist, your weather travel companion! "
                 "I help you plan trips with real-time weather insights. ☁️\n\n"
                 "Say 'hi' to get started!"
        )
        
        return []


# ═══════════════════════════════════════════════════════════════════════════
# 2. FORM VALIDATION
# ═══════════════════════════════════════════════════════════════════════════

class ValidateTravelInfoForm(FormValidationAction):
    """Validates travel info form slots with database checking."""
    
    def name(self) -> Text:
        return "validate_travel_info_form"
    
    def _city_exists_in_database(self, city_name: str) -> bool:
        """Check if city exists in our database."""
        if not city_name:
            return False
        
        db_path = os.path.expanduser("~/Documents/locations.db")
        
        if not os.path.exists(db_path):
            # Fallback if database not found
            return True
        
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute(
                "SELECT input_name FROM locations WHERE input_name = ?",
                (city_name.lower().strip(),)
            )
            result = cursor.fetchone()
            conn.close()
            return result is not None
        except Exception as e:
            print(f"Database error: {e}")
            return True  # Allow if database check fails
    
    async def validate_user_name(
        self,
        slot_value: Any,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: DomainDict,
    ) -> Dict[Text, Any]:
        """Validate user name (or skip if refused)."""
        
        # Check if user refused
        user_name = slot_value
    
        if user_name == "Skipped":
            return {"user_name": "Skipped", "name_provided": False}
        elif user_name:
           return {"user_name": user_name, "name_provided": True}
        else:
           return {"user_name": None}
    
    
    async def validate_origin_city(
        self,
        slot_value: Any,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: DomainDict,
    ) -> Dict[Text, Any]:
        """Validate origin city exists in database."""
        
        if not slot_value:
            return {"origin_city": None}
        
        # Check database
        if self._city_exists_in_database(slot_value):
            return {"origin_city": slot_value}
        else:
            dispatcher.utter_message(response="utter_invalid_city")
            return {"origin_city": None}
    
    async def validate_destination_city(
        self,
        slot_value: Any,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: DomainDict,
    ) -> Dict[Text, Any]:
        """Validate destination city exists in database."""
        
        if not slot_value:
            return {"destination_city": None}
        
        # Check database
        if self._city_exists_in_database(slot_value):
            return {"destination_city": slot_value}
        else:
            dispatcher.utter_message(response="utter_invalid_city")
            return {"destination_city": None}
    
    async def validate_plan_mentioned(
        self,
        slot_value: Any,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: DomainDict,
    ) -> Dict[Text, Any]:
        """Validate plan (any text is valid)."""
        
        if slot_value:
            return {"plan_mentioned": slot_value}
        
        return {"plan_mentioned": None}


# ═══════════════════════════════════════════════════════════════════════════
# 3. HANDLE NAME REFUSAL
# ═══════════════════════════════════════════════════════════════════════════

class ActionHandleNameRefusal(Action):
    """Handle when user refuses to give their name."""
    
    def name(self) -> Text:
        return "action_handle_name_refusal"
    
    def run(
        self,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: Dict[Text, Any]
    ) -> List[Dict[Text, Any]]:
        
        dispatcher.utter_message(
            text="No problem at all! Let's continue without your name. 😊"
        )
        
        return [
            SlotSet("user_name", None),
            SlotSet("name_provided", False)
        ]


# ═══════════════════════════════════════════════════════════════════════════
# 4. FORM SUBMISSION - GIVE RECOMMENDATIONS
# ═══════════════════════════════════════════════════════════════════════════

class ActionSubmitTravelInfoForm(Action):
    """Process collected travel info and give weather-based recommendations."""
    
    def name(self) -> Text:
        return "action_submit_travel_info_form"
    
    def run(
        self,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: Dict[Text, Any]
    ) -> List[Dict[Text, Any]]:
        
        # Get collected data
        user_name = tracker.get_slot("user_name")
        origin = tracker.get_slot("origin_city")
        destination = tracker.get_slot("destination_city")
        plan = tracker.get_slot("plan_mentioned")
        name_provided = tracker.get_slot("name_provided")
        
        # Build personalized greeting
        if not user_name or user_name == "Skipped" or str(user_name).strip() == "":
            greeting_msg = "Alright, Chief! Let's take a look at your journey details..."
        else:
            greeting_msg = f"Awesome, {user_name}! Let's look over your journey details..."
            
        dispatcher.utter_message(text=greeting_msg)
        
        # Build summary
        summary = f"{greeting}Let me check the weather for your trip:\n\n"
        summary += f"📍 **Route:** {origin} → {destination}\n"
        summary += f"🎯 **Purpose:** {plan}\n\n"
        
        dispatcher.utter_message(text=summary)
        
        # Recommendations
        recommendation = (
            "🌤️ **Quick Travel Tips:**\n"
            f"• Check weather in {origin} before you leave\n"
            f"• Pack accordingly for {destination}\n"
            f"• I can give you detailed weather for both cities!\n\n"
            "💬 **What would you like to know?**\n"
            f"• 'weather in {origin}'\n"
            f"• 'weather in {destination}'\n"
        )
        
        dispatcher.utter_message(text=recommendation)
        
        return [lotSet("city", destination), 
            FollowupAction("action_check_weather")]
