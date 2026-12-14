"""Build data/world.json, the country shapes drawn on the globe, from Natural Earth.

Natural Earth's 1:50m "Admin 0 - Countries" with the large lakes cut out (public domain):
https://www.naturalearthdata.com, file geojson/ne_50m_admin_0_countries_lakes.geojson of
https://github.com/nvkelso/natural-earth-vector. Run once, the shapes do not change:

    python scripts/make_world.py path/to/ne_50m_admin_0_countries_lakes.geojson [VERSION]

Countries are keyed by ADM0_A3, the codes used by config/geo.json and the job locations.
Coordinates are rounded to 1/100 degree (about 1 km) and stored as integer deltas: each ring is
[x0, y0, dx1, dy1, ...] with x = round(lon * 100), y = round(lat * 100), without the closing point.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCALE = 100


def ring_ints(ring):
    pts = []
    for lon, lat in ring:
        p = (round(lon * SCALE), round(lat * SCALE))
        if not pts or p != pts[-1]:
            pts.append(p)
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    return pts if len(pts) >= 3 else None


def delta(pts):
    out, px, py = [], 0, 0
    for x, y in pts:
        out += [x - px, y - py]
        px, py = x, y
    return out


def build(src, version=""):
    data = json.loads(Path(src).read_text(encoding="utf-8"))
    countries, edges = [], {}
    for f in data["features"]:
        pr, g = f["properties"], f["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        out = []
        for poly in polys:
            rings = [ring_ints(r) for r in poly]
            if not rings[0]:
                continue                       # an islet smaller than the grid
            rings = [r for r in rings if r]
            out.append([delta(r) for r in rings])
            for r in rings:
                for i, a in enumerate(r):
                    b = r[(i + 1) % len(r)]
                    edges.setdefault((min(a, b), max(a, b)), set()).add(pr["ADM0_A3"])
        if out:
            countries.append({"a3": pr["ADM0_A3"], "name": pr["NAME"], "polys": out})
    countries.sort(key=lambda c: c["a3"])
    shared = sum(1 for v in edges.values() if len(v) > 1)
    world = {
        "source": "Natural Earth 1:50m Admin 0 - Countries (lakes), public domain" + (f", version {version}" if version else ""),
        "scale": SCALE,
        "countries": countries,
    }
    return world, {"countries": len(countries), "edges": len(edges), "borders": shared,
                   "points": sum(len(r) // 2 for c in countries for p in c["polys"] for r in p)}


if __name__ == "__main__":
    world, stats = build(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")
    path = ROOT / "data" / "world.json"
    path.write_text(json.dumps(world, separators=(",", ":")), encoding="utf-8")
    print(f"{path}: {path.stat().st_size:,} bytes", stats)
