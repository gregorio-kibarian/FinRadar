"""Where a role is: job-board location strings -> cities on the globe.

  "New York, NY"                              -> New York|USA
  "London, United Kingdom; Paris, France"     -> London|GBR, Paris|FRA
  "Mumbai, Maharashtra, India", "Zug, CH"     -> Mumbai|IND, Zug|CHE
  "Remote - US", "2 Locations", "Germany"     -> nothing (a country alone is not a city)

A city resolves through the curated table (config/geo.json), then the geocode cache, then
OpenStreetMap Nominatim - only when the country is known, at most MAX_LOOKUPS new places per
run, cached forever. A geocoded place within 25 km of a curated city is that city (Jersey
City and Canary Wharf count as New York and London), so sticks on the globe do not overlap.
"""
import math
import re
import unicodedata

from common import geo
from places import city_coords, geocode_cache

MAX_LOOKUPS = 300
MERGE_KM = 25

ISO2 = {
    "AD": "AND", "AE": "ARE", "AF": "AFG", "AL": "ALB", "AM": "ARM", "AO": "AGO", "AR": "ARG", "AT": "AUT", "AU": "AUS",
    "AZ": "AZE", "BA": "BIH", "BB": "BRB", "BD": "BGD", "BE": "BEL", "BF": "BFA", "BG": "BGR", "BH": "BHR", "BI": "BDI",
    "BJ": "BEN", "BM": "BMU", "BN": "BRN", "BO": "BOL", "BR": "BRA", "BS": "BHS", "BT": "BTN", "BW": "BWA", "BY": "BLR",
    "BZ": "BLZ", "CA": "CAN", "CD": "COD", "CF": "CAF", "CG": "COG", "CH": "CHE", "CI": "CIV", "CL": "CHL", "CM": "CMR",
    "CN": "CHN", "CO": "COL", "CR": "CRI", "CU": "CUB", "CY": "CYP", "CZ": "CZE", "DE": "DEU", "DJ": "DJI", "DK": "DNK",
    "DO": "DOM", "DZ": "DZA", "EC": "ECU", "EE": "EST", "EG": "EGY", "ER": "ERI", "ES": "ESP", "ET": "ETH", "FI": "FIN",
    "FJ": "FJI", "FR": "FRA", "GA": "GAB", "GB": "GBR", "UK": "GBR", "GE": "GEO", "GG": "GGY", "GH": "GHA", "GI": "GIB",
    "GM": "GMB", "GN": "GIN", "GQ": "GNQ", "GR": "GRC", "GT": "GTM", "GW": "GNB", "GY": "GUY", "HK": "HKG", "HN": "HND",
    "HR": "HRV", "HT": "HTI", "HU": "HUN", "ID": "IDN", "IE": "IRL", "IL": "ISR", "IM": "IMN", "IN": "IND", "IQ": "IRQ",
    "IR": "IRN", "IS": "ISL", "IT": "ITA", "JE": "JEY", "JM": "JAM", "JO": "JOR", "JP": "JPN", "KE": "KEN", "KG": "KGZ",
    "KH": "KHM", "KR": "KOR", "KW": "KWT", "KY": "CYM", "KZ": "KAZ", "LA": "LAO", "LB": "LBN", "LI": "LIE", "LK": "LKA",
    "LR": "LBR", "LS": "LSO", "LT": "LTU", "LU": "LUX", "LV": "LVA", "LY": "LBY", "MA": "MAR", "MC": "MCO", "MD": "MDA",
    "ME": "MNE", "MG": "MDG", "MK": "MKD", "ML": "MLI", "MM": "MMR", "MN": "MNG", "MO": "MAC", "MR": "MRT", "MT": "MLT",
    "MU": "MUS", "MW": "MWI", "MX": "MEX", "MY": "MYS", "MZ": "MOZ", "NA": "NAM", "NE": "NER", "NG": "NGA", "NI": "NIC",
    "NL": "NLD", "NO": "NOR", "NP": "NPL", "NZ": "NZL", "OM": "OMN", "PA": "PAN", "PE": "PER", "PG": "PNG", "PH": "PHL",
    "PK": "PAK", "PL": "POL", "PR": "PRI", "PT": "PRT", "PY": "PRY", "QA": "QAT", "RO": "ROU", "RS": "SRB", "RU": "RUS",
    "RW": "RWA", "SA": "SAU", "SD": "SDN", "SE": "SWE", "SG": "SGP", "SI": "SVN", "SK": "SVK", "SL": "SLE", "SM": "SMR",
    "SN": "SEN", "SO": "SOM", "SR": "SUR", "SV": "SLV", "SY": "SYR", "SZ": "SWZ", "TD": "TCD", "TG": "TGO", "TH": "THA",
    "TJ": "TJK", "TM": "TKM", "TN": "TUN", "TR": "TUR", "TT": "TTO", "TW": "TWN", "TZ": "TZA", "UA": "UKR", "UG": "UGA",
    "US": "USA", "UY": "URY", "UZ": "UZB", "VE": "VEN", "VG": "VGB", "VN": "VNM", "YE": "YEM", "ZA": "ZAF", "ZM": "ZMB",
    "ZW": "ZWE",
}
US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "DC": "district of columbia", "FL": "florida", "GA": "georgia", "HI": "hawaii",
    "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
    "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota", "MS": "mississippi",
    "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada", "NH": "new hampshire", "NJ": "new jersey",
    "NM": "new mexico", "NY": "new york", "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma",
    "OR": "oregon", "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina", "SD": "south dakota",
    "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington",
    "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
}
REGIONS = {  # states and provinces that say which country a city is in
    "CAN": {"on", "ontario", "qc", "quebec", "québec", "bc", "british columbia", "ab", "alberta", "mb", "manitoba",
            "sk", "saskatchewan", "ns", "nova scotia", "nb", "new brunswick", "nl", "pe", "yt", "nt", "nu"},
    "AUS": {"nsw", "new south wales", "vic", "victoria", "qld", "queensland", "western australia", "south australia",
            "tas", "tasmania", "act"},
    "IND": {"maharashtra", "karnataka", "telangana", "tamil nadu", "haryana", "delhi", "delhi ncr", "ncr",
            "uttar pradesh", "west bengal", "gujarat", "kerala"},
    "GBR": {"england", "scotland", "wales", "northern ireland", "greater london"},
    "CHN": {"guangdong", "zhejiang", "jiangsu"},
    "ARE": {"dubai", "abu dhabi"},
}
COUNTRY_ALIASES = {
    "usa": "USA", "us": "USA", "u.s.": "USA", "u.s.a.": "USA", "united states of america": "USA", "america": "USA",
    "uk": "GBR", "u.k.": "GBR", "great britain": "GBR", "britain": "GBR", "uae": "ARE", "u.a.e.": "ARE",
    "emirates": "ARE", "korea": "KOR", "republic of korea": "KOR", "czech republic": "CZE", "holland": "NLD",
    "the netherlands": "NLD", "deutschland": "DEU", "schweiz": "CHE", "suisse": "CHE", "svizzera": "CHE",
    "hong kong sar": "HKG", "hong kong s.a.r.": "HKG", "hong kong sar china": "HKG", "prc": "CHN",
    "mainland china": "CHN", "türkiye": "TUR", "turkiye": "TUR", "russian federation": "RUS", "viet nam": "VNM",
    "españa": "ESP", "italia": "ITA", "brasil": "BRA", "méxico": "MEX", "polska": "POL", "österreich": "AUT",
}
CITY_ALIASES = {
    "nyc": "New York", "new york city": "New York", "manhattan": "New York", "ny": "New York",
    "sf": "San Francisco", "frankfurt am main": "Frankfurt", "münchen": "Munich", "zürich": "Zurich",
    "genève": "Geneva", "geneve": "Geneva", "bangalore": "Bengaluru", "gurgaon": "Gurugram", "delhi": "New Delhi",
    "bombay": "Mumbai", "calcutta": "Kolkata", "saigon": "Ho Chi Minh City", "kiev": "Kyiv", "praha": "Prague",
    "wien": "Vienna", "roma": "Rome", "milano": "Milan", "torino": "Turin", "lisboa": "Lisbon", "köln": "Cologne",
    "den haag": "The Hague", "bogota": "Bogotá", "sao paulo": "São Paulo", "montréal": "Montreal",
    "washington dc": "Washington", "washington d.c.": "Washington", "city of london": "London",
    "canary wharf": "London", "greater london": "London", "st. helier": "St Helier", "saint helier": "St Helier",
    "hong kong island": "Hong Kong", "kowloon": "Hong Kong", "warszawa": "Warsaw", "kraków": "Krakow",
    "wrocław": "Wroclaw", "bucuresti": "Bucharest", "athina": "Athens", "kobenhavn": "Copenhagen",
    "københavn": "Copenhagen", "dusseldorf": "Düsseldorf", "duesseldorf": "Düsseldorf",
}
NOT_A_PLACE = re.compile(r"^(remote|hybrid|on-?site|anywhere|worldwide|global|various|multiple( locations)?|"
                         r"\d+ locations?|locations?|europe|emea|apac|asia|asia pacific|americas|latam|north america|"
                         r"nationwide|field( based)?|home( based)?|headquarters|hq|office|tbd|n/?a|virtual|"
                         r"flexible|other|united states|in office)$", re.I)
NOISE = re.compile(r"\((?:[^)]*)\)|\b(remote|hybrid|on-?site|office|area|metropolitan|metro|region|hq|headquarters)\b",
                   re.I)


CITY_STATES = {"SGP": "Singapore", "HKG": "Hong Kong", "MCO": "Monaco", "LUX": "Luxembourg", "MAC": "Macau"}
# two-letter codes that are both a US state and a country code ("CA" California / Canada)
AMBIGUOUS = {c for c in US_STATES if c in ISO2}


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\bsaint\b", "st", s.replace(".", ""))
    return re.sub(r"\s+", " ", s).strip()


_index = None


def _tables():
    """(curated cities by folded name -> [(City, CC)], country names and codes -> CC)."""
    global _index
    if _index is None:
        cities = {}
        for key in geo()["cities"]:
            city, cc = key.split("|")
            cities.setdefault(fold(city), []).append((city, cc))
        countries = {fold(c["name"]): cc for cc, c in geo()["countries"].items()}
        countries.update({fold(k): v for k, v in COUNTRY_ALIASES.items()})
        countries.update({cc.lower(): cc for cc in geo()["countries"]})
        _index = (cities, countries)
    return _index


def _segments(text: str) -> list[str]:
    parts = re.split(r";|\||\n|/| or |•", text or "")
    return [p.strip() for p in parts if p and p.strip()]


def _tokens(seg: str) -> list[str]:
    seg = NOISE.sub(" ", seg)
    m = re.match(r"^\s*([A-Z]{2,3})-(?:([A-Z]{2})-)?([A-Za-z].*)$", seg)       # "US-NY-New York", "GB-London"
    if m:
        seg = ", ".join(x for x in (m.group(3), m.group(2), m.group(1)) if x)
    tokens = [re.sub(r"\s+", " ", t).strip(" .-") for t in re.split(r",| - | – | — ", seg)]
    return [t for t in tokens if t and not NOT_A_PLACE.match(t)]


def _region(t: str) -> tuple[str, bool] | None:
    """(country, ambiguous) when the token is a country, a country code, a state or a province."""
    _, countries = _tables()
    f = fold(t)
    if len(t) == 2 and t.isupper():
        if t in US_STATES:
            return "USA", t in AMBIGUOUS
        if t in ISO2:
            return ISO2[t], False
    if f in countries and not (len(t) == 2 and not t.isupper()):
        return countries[f], False
    if f in US_STATES.values():
        return "USA", f in ("new york", "washington")
    for cc, names in REGIONS.items():
        if f in names:
            return cc, False
    return None


def parse(text: str) -> list[tuple[str, str | None, str | None]]:
    """(city, country or None, state hint or None) for every place named in a location string."""
    cities, _ = _tables()
    out = []
    for seg in _segments(text):
        tokens = _tokens(seg)
        if not tokens:
            continue
        cc, ambiguous = None, False
        for t in reversed(tokens):
            r = _region(t)
            if r:
                cc, ambiguous = r
                break
        hint = next((t for t in tokens if len(t) == 2 and t in US_STATES), None) if cc == "USA" else None
        place = None
        for t in tokens:                        # a curated city (or a known alias) wins
            f = fold(t)
            name = CITY_ALIASES.get(f)
            if name or f in cities:
                place = (name or t, cc)
                if ambiguous and f in cities and all(c[1] != cc for c in cities[f]):
                    place = (cities[f][0][0], cities[f][0][1])    # "Toronto, CA" is Canada, not California
                break
        if not place and cc:                    # else the place named just before the state / country
            for i, t in enumerate(tokens):
                if _region(t) and not (t == tokens[0] and fold(t) in ("new york", "washington")):
                    if i > 0 and re.fullmatch(r"[^\d@]{2,40}", tokens[i - 1]) and not _region(tokens[i - 1]):
                        place = (tokens[i - 1], cc)
                    break
            if not place and tokens and not _region(tokens[0]) and re.fullmatch(r"[^\d@]{2,40}", tokens[0]):
                place = (tokens[0], cc)
        if not place and cc in CITY_STATES:
            place = (CITY_STATES[cc], cc)
        if place:
            out.append((place[0], place[1], hint if place[1] == "USA" else None))
    return out


def _km(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


class Locator:
    """Resolves (city, country) pairs to curated or geocoded cities, with a lookup budget."""

    def __init__(self, allow_network: bool = True):
        self.allow_network = allow_network
        self.lookups = 0
        self.places: dict[str, dict] = {}      # key -> {city, country, lat, lng}

    def resolve(self, city: str, cc: str | None, hint: str | None = None) -> str | None:
        cities, _ = _tables()
        f = fold(CITY_ALIASES.get(fold(city), city))
        cands = cities.get(f, [])
        hit = next((c for c in cands if c[1] == cc), None) if cc else (cands[0] if len(cands) == 1 else None)
        if hit:
            return self._keep(hit[0], hit[1], *geo()["cities"][f"{hit[0]}|{hit[1]}"])
        if not cc:
            return None
        name = " ".join(w if w.isupper() else w[:1].upper() + w[1:] for w in city.split())
        query = f"{name}, {hint}" if hint else name          # "Dublin, OH", not Dublin in Ireland
        cached = f"{query}|{cc}".lower() in geocode_cache()
        if not cached and (not self.allow_network or self.lookups >= MAX_LOOKUPS):
            return None
        if not cached:
            self.lookups += 1
        pt = city_coords(query, cc, allow_network=self.allow_network)
        if not pt:
            return None
        for key, (lat, lng) in geo()["cities"].items():          # suburbs and districts join the hub
            if key.endswith(f"|{cc}") and _km(pt, (lat, lng)) <= MERGE_KM:
                c, k = key.split("|")
                return self._keep(c, k, lat, lng)
        return self._keep(query, cc, pt[0], pt[1])

    def _keep(self, city, cc, lat, lng) -> str:
        key = f"{city}|{cc}"
        self.places.setdefault(key, {"city": city, "country": cc, "lat": round(lat, 4), "lng": round(lng, 4)})
        return key

    def locate(self, text: str, limit: int = 6) -> list[str]:
        out = []
        for city, cc, hint in parse(text):
            key = self.resolve(city, cc, hint)
            if key and key not in out:
                out.append(key)
            if len(out) >= limit:
                break
        return out
