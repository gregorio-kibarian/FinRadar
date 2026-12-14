"""Where each company sits on the globe.

Precision ladder, best first:
  city     the HQ city is known: curated in config/geo.json, from Wikidata (P159 + P625),
           or geocoded once with OpenStreetMap Nominatim (cached in data/geocode_cache.json);
  country  only the country is known: a deterministic spot around the country centre;
  approx   nothing is known about the HQ, but the source list or the company's open roles
           name a known city: the pin goes there (the site says the position is approximate);
  None     not on the globe yet (still listed in the Companies and Jobs views).

A small deterministic offset keeps companies in the same city from overlapping.
"""
import hashlib
import math
import re
import urllib.parse
from collections import Counter

from common import DATA, fetch_json, geo, load_json, save_json

_cache = None


def _jitter(cid: str, scale: float = 1 / 2500) -> tuple[float, float]:
    h = int(hashlib.sha1(cid.encode()).hexdigest()[:6], 16)
    return ((h % 100) - 50) * scale, (((h // 100) % 100) - 50) * scale


def _country_spot(cid: str, cc: str):
    c = geo()["countries"].get(cc)
    if not c:
        return None
    h = int(hashlib.sha1(cid.encode()).hexdigest()[:8], 16)
    r = c["r"] * 0.8 * ((h % 1000) / 1000) ** 0.5
    th = math.radians((h // 1000) % 360)
    lat = c["lat"] + r * math.sin(th)
    lng = c["lng"] + r * math.cos(th) / max(0.2, math.cos(math.radians(c["lat"])))
    return round(lat, 4), round(lng, 4)


def geocode_cache() -> dict:
    global _cache
    if _cache is None:
        _cache = load_json(DATA / "geocode_cache.json", {})
    return _cache


def save_geocode_cache() -> None:
    if _cache is not None:
        save_json(DATA / "geocode_cache.json", dict(sorted(_cache.items())))


def city_coords(city: str | None, cc: str | None, allow_network: bool = False):
    """(lat, lng) of a city, from the curated table, the cache, or Nominatim when allowed."""
    if not city or not cc:
        return None
    pt = geo()["cities"].get(f"{city}|{cc}")
    if pt:
        return pt[0], pt[1]
    key = f"{city}|{cc}".lower()
    cache = geocode_cache()
    if key in cache:
        v = cache[key]
        return (v["lat"], v["lng"]) if v else None
    if not allow_network:
        return None
    country = geo()["countries"].get(cc, {}).get("name", cc)
    q = urllib.parse.urlencode({"q": f"{city}, {country}", "format": "json", "limit": 1, "featureType": "settlement"})
    s, d = fetch_json(f"https://nominatim.openstreetmap.org/search?{q}")
    res = None
    if s == 200 and isinstance(d, list) and d:
        try:
            res = {"lat": round(float(d[0]["lat"]), 4), "lng": round(float(d[0]["lon"]), 4)}
        except (KeyError, ValueError):
            res = None
    if s in (200, 404) or res:
        cache[key] = res  # do not cache transient failures
    return (res["lat"], res["lng"]) if res else None


def place(c: dict, allow_network: bool = False) -> None:
    """Set lat / lng / location_precision on a company record (in place)."""
    pt = city_coords(c.get("city"), c.get("country"), allow_network)
    if pt is None and c.get("hq_coords") and c.get("country"):
        pt = tuple(c["hq_coords"])  # coordinates of the HQ city from Wikidata
    if pt:
        dy, dx = _jitter(c["id"])
        c["lat"], c["lng"], c["location_precision"] = round(pt[0] + dy, 4), round(pt[1] + dx, 4), "city"
        return
    if c.get("country"):
        spot = _country_spot(c["id"], c["country"])
        if spot:
            c["lat"], c["lng"], c["location_precision"] = spot[0], spot[1], "country"
            return
    approx = city_coords(c.get("approx_city"), c.get("approx_country"))
    if approx:
        dy, dx = _jitter(c["id"])
        c["lat"], c["lng"], c["location_precision"] = round(approx[0] + dy, 4), round(approx[1] + dx, 4), "approx"
        return
    c["lat"] = c["lng"] = None
    c["location_precision"] = None


_city_index = None


def _cities():
    global _city_index
    if _city_index is None:
        _city_index = {}
        for key in geo()["cities"]:
            city, cc = key.split("|")
            _city_index.setdefault(city.lower(), (city, cc))
        for alias, target in (("nyc", "New York"), ("new york city", "New York"), ("new york, ny", "New York"),
                              ("ny", "New York"), ("sf", "San Francisco"), ("hk", "Hong Kong")):
            for k, v in list(_city_index.items()):
                if v[0] == target:
                    _city_index[alias] = v
                    break
    return _city_index


def city_in_text(text: str | None):
    """First known city named in a free-text location ('London, UK', 'New York, NY')."""
    if not text:
        return None
    t = text.lower()
    idx = _cities()
    for token in re.split(r"[;|/]| - ", t):
        token = token.strip()
        head = token.split(",")[0].strip()
        if head in idx:
            return idx[head]
    for name, v in idx.items():
        if len(name) > 3 and re.search(rf"\b{re.escape(name)}\b", t):
            return v
    return None


def approx_from_text(c: dict, texts: list[str]) -> bool:
    """Approximate pin for a company with no known HQ: the most common known city named in
    the given texts (the source list's location, or the locations of its open roles)."""
    if c.get("city") or c.get("country"):
        return False
    hits = Counter(v for v in (city_in_text(t) for t in texts) if v)
    if not hits:
        return False
    (city, cc), _ = hits.most_common(1)[0]
    if (c.get("approx_city"), c.get("approx_country")) == (city, cc):
        return False
    c["approx_city"], c["approx_country"] = city, cc
    place(c)
    return True
