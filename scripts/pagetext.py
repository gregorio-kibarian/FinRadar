"""HTML -> compact text for Claude, with every link written as `label <absolute url>`,
so the model can only hand back URLs that really are on the page (checked by the caller)."""
import hashlib
import html
import re
from urllib.parse import urljoin

_NOISE = re.compile(r"<(script|style|noscript|svg|template|iframe|head)\b.*?</\1\s*>", re.S | re.I)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_LINK = re.compile(r"<a\b[^>]*?href\s*=\s*[\"']([^\"'#][^\"']*)[\"'][^>]*>(.*?)</a\s*>", re.S | re.I)
_BREAK = re.compile(r"<(br|hr|/p|/li|/h[1-6]|/div|/tr|/td|/section|/article|/ul|/ol|/header|/footer|/nav)\b[^>]*>", re.I)


def page_to_text(page: str, base: str, limit: int = 30000) -> tuple[str, set[str]]:
    """(readable text, set of absolute URLs linked from the page)."""
    page = _COMMENT.sub(" ", _NOISE.sub(" ", page or ""))
    urls: set[str] = set()
    slots: list[str] = []          # link URLs are parked as \x01n\x02 while the tags are stripped

    def as_text(m: re.Match) -> str:
        href = html.unescape(m.group(1).strip())
        label = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))).strip()
        if href.lower().startswith(("mailto:", "tel:", "javascript:", "data:")):
            return f" {label} "
        url = urljoin(base, href)
        urls.add(url)
        slots.append(url)
        return f" {label} \x01{len(slots) - 1}\x02 "

    page = _LINK.sub(as_text, page)
    page = _BREAK.sub("\n", page)
    page = re.sub(r"<li\b[^>]*>", "\n- ", page, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", page))
    text = re.sub(r"\x01(\d+)\x02", lambda m: f"<{slots[int(m.group(1))]}>", text)
    lines = (re.sub(r"[ \t\xa0\u200b]+", " ", line).strip() for line in text.splitlines())
    text = "\n".join(line for line in lines if line)
    return text[:limit], urls


def stable_hash(text: str) -> str:
    """Fingerprint that ignores numbers (dates, counters, cache-busting ids): a page counts as
    changed only when its words change, so unchanged pages are not sent to Claude again."""
    return hashlib.sha256(re.sub(r"\d+", "0", text).encode("utf-8")).hexdigest()[:16]
