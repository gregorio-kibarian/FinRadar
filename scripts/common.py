"""Shared helpers for the FinRadar pipeline. Python standard library only.

Everything the scripts share lives here: HTTP with retries and per-host
politeness, JSON files (written atomically), the sector configuration, and
name / domain normalisation used to match companies across sources and ATS
boards.
"""
import gzip
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG = ROOT / "config"
SEED = ROOT / "seed"
CACHE = DATA / "cache"  # gitignored scratch space

REPO = os.environ.get("GITHUB_REPOSITORY", "finradar")
UA = f"Mozilla/5.0 (compatible; FinRadarBot/1.0; +https://github.com/{REPO}; daily finance careers digest)"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

MAX_BYTES = 12_000_000
RETRY_STATUS = {0, 429, 500, 502, 503, 504}

# ---------------------------------------------------------------- politeness
_host_lock = threading.Lock()
_host_last: dict[str, float] = {}
_host_gap: dict[str, float] = {
    "nominatim.openstreetmap.org": 1.1,   # Nominatim usage policy: max 1 request/second
    "www.wikidata.org": 0.2,
    "en.wikipedia.org": 0.2,
}
DEFAULT_GAP = 0.25


def polite_wait(host: str) -> None:
    """Keep a minimum gap between two requests to the same host (thread-safe)."""
    gap = _host_gap.get(host, DEFAULT_GAP)
    while True:
        with _host_lock:
            now = time.monotonic()
            last = _host_last.get(host, 0.0)
            if now - last >= gap:
                _host_last[host] = now
                return
            wait = gap - (now - last)
        time.sleep(wait)


# ---------------------------------------------------------------------- HTTP
def _decode(raw: bytes, encoding: str | None, charset: str | None) -> str:
    if encoding == "gzip":
        raw = gzip.decompress(raw)
    elif encoding == "deflate":
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw.decode(charset or "utf-8", "replace")


def fetch(url: str, timeout: float = 25.0, accept: str = "*/*", data: bytes | None = None,
          headers: dict | None = None, method: str | None = None, retries: int = 2,
          ua: str | None = None) -> tuple[int, str, str]:
    """Return (status, final_url, text). Never raises for HTTP or network errors:
    status 0 means the request did not complete (DNS, TLS, timeout...)."""
    host = urlparse(url).netloc.lower()
    hdrs = {"User-Agent": ua or UA, "Accept": accept, "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "en-US,en;q=0.8"}
    hdrs.update(headers or {})
    status, final, text = 0, url, ""
    for attempt in range(retries + 1):
        polite_wait(host)
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read(MAX_BYTES)
                text = _decode(raw, r.headers.get("Content-Encoding"), r.headers.get_content_charset())
                return r.status, r.geturl(), text
        except urllib.error.HTTPError as e:
            status, final, text = e.code, url, ""
            try:
                body = e.read(200_000)
                text = _decode(body, e.headers.get("Content-Encoding"), e.headers.get_content_charset())
            except Exception:
                pass
        except Exception as e:  # DNS, TLS, timeout, connection reset...
            status, final, text = 0, url, f"{type(e).__name__}: {e}"
        if status not in RETRY_STATUS or attempt == retries:
            break
        time.sleep(1.5 * (attempt + 1) + (3 if status == 429 else 0))
    return status, final, text


def fetch_json(url: str, timeout: float = 25.0, headers: dict | None = None, ua: str | None = None):
    """GET a JSON document. Returns (status, data or None)."""
    status, _, text = fetch(url, timeout, accept="application/json", headers=headers, ua=ua)
    if status != 200:
        return status, None
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, None


def post_json(url: str, payload, timeout: float = 25.0, headers: dict | None = None, ua: str | None = None):
    """POST a JSON body and parse a JSON answer. Returns (status, data or None)."""
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    status, _, text = fetch(url, timeout, accept="application/json", headers=hdrs, ua=ua,
                            data=json.dumps(payload).encode(), method="POST")
    if status != 200:
        return status, None
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, None


# ---------------------------------------------------------------------- files
def load_json(path: Path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, obj, indent: int | None = 1) -> None:
    """Write JSON atomically (temp file + rename), UTF-8, stable key order as given."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_companies() -> list[dict]:
    return load_json(DATA / "companies.json", [])


def save_companies(companies: list[dict]) -> None:
    companies.sort(key=lambda c: c["name"].lower())
    save_json(DATA / "companies.json", companies)


_sectors = None


def sectors() -> dict:
    """config/sectors.json: categories, role families, vocabularies per sector."""
    global _sectors
    if _sectors is None:
        _sectors = load_json(CONFIG / "sectors.json")
    return _sectors


_geo = None


def geo() -> dict:
    """config/geo.json: {"countries": {ISO3: {name, lat, lng, r}}, "cities": {"City|ISO3": [lat, lng]}}."""
    global _geo
    if _geo is None:
        _geo = load_json(CONFIG / "geo.json")
    return _geo


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def append_run(entry: dict, keep: int = 120) -> None:
    runs = load_json(DATA / "runs.json", [])
    runs.append(entry)
    save_json(DATA / "runs.json", runs[-keep:])


# ---------------------------------------------------------------- names, URLs
def ascii_fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()


def norm(s: str) -> str:
    """'Crédit Agricole CIB' -> 'creditagricolecib' (letters and digits only)."""
    return re.sub(r"[^a-z0-9]+", "", ascii_fold(s).lower())


LEGAL_SUFFIX = re.compile(
    r"\b(inc|incorporated|llc|l\.l\.c|llp|lp|l\.p|ltd|limited|plc|ag|sa|s\.a|sas|nv|n\.v|bv|b\.v|gmbh|"
    r"co|corp|corporation|company|group|holdings?|partners?hip|pte|pty|as|ab|oy|spa|s\.p\.a|kg|kk|"
    r"vof|a\.s|sarl|s\.a\.r\.l)\b\.?", re.I)


def name_key(s: str) -> str:
    """Matching key that ignores legal suffixes and bracketed notes:
    'Optiver US LLC' and 'Optiver' -> 'optiverus' / 'optiver' (see aliases for the rest)."""
    s = re.sub(r"\(.*?\)", " ", ascii_fold(s))
    s = s.replace("&", " and ")
    s = LEGAL_SUFFIX.sub(" ", s)
    return norm(s)


def slugify(name: str) -> str:
    s = re.sub(r"\(.*?\)", "", ascii_fold(name)).lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def host_of(url: str | None) -> str:
    if not url:
        return ""
    if "//" not in url:
        url = "https://" + url
    h = urlparse(url).netloc.lower().split("@")[-1].split(":")[0]
    return h[4:] if h.startswith("www.") else h


# second-level public suffixes common among the companies we track
_SLD = {"co.uk", "org.uk", "ac.uk", "com.au", "net.au", "co.jp", "ne.jp", "or.jp", "com.br", "com.sg",
        "com.hk", "co.in", "co.za", "com.cn", "com.tr", "com.mx", "co.nz", "com.my", "co.kr", "com.tw",
        "com.ar", "com.co", "co.id", "com.pl", "com.es"}


def reg_domain(url_or_host: str | None) -> str:
    """'careers.jpmorgan.com' -> 'jpmorgan.com'; 'www.lseg.co.uk' -> 'lseg.co.uk'."""
    parts = [p for p in host_of(url_or_host).split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if ".".join(parts[-2:]) in _SLD:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def safe_url(u: str | None) -> str | None:
    return u if isinstance(u, str) and re.match(r"^https?://", u, re.I) else None
