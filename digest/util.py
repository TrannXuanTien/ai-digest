"""Small shared helpers (standard library only)."""
import gzip
import html
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

UA = "ai-digest/2.0 (personal reading list)"
ARXIV_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arXiv:\s*)(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
RETRY_CODES = {429, 500, 502, 503, 504}


def fetch(url, timeout=30, headers=None, data=None, retries=2):
    """GET (or POST when data is given) with a few polite retries."""
    h = {"User-Agent": UA}
    h.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            # some servers gzip the body even when we did not ask for it
            return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_CODES:
                raise
            last = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        if attempt < retries:
            time.sleep(2 * (attempt + 1))
    raise last


def strip_html(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def clip(text, n):
    text = text or ""
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def child_text(el, *names):
    for c in el:
        if local(c.tag) in names and (c.text or "").strip():
            return c.text.strip()
    return ""


def arxiv_ids(text):
    """All distinct new-style arXiv ids mentioned in a piece of text or html."""
    return sorted({m.group(1) for m in ARXIV_RE.finditer(text or "")})


def item_key(url):
    """Canonical id: arXiv papers share one key across sources, everything else uses its URL."""
    m = ARXIV_RE.search(url or "")
    return "arxiv:" + m.group(1) if m else url
