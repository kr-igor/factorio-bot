"""Read-only access to the official Factorio wiki (https://wiki.factorio.com), through its MediaWiki API.

The host is fixed here: page titles and queries are API parameters, never URLs, and redirects
(HTTP ones included) are not followed off-site. The tools built on this (`wiki_search`, `wiki` in
tools.py) count lookups per run (cap AUTOPILOT_WIKI_LOOKUPS), keep fetched pages on disk for
CACHE_TTL_S and return compact plain text. The wiki may describe another game version than the
running one; `data` is exact.

`http_get(params)` is the only network call; tests replace it.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOST = "wiki.factorio.com"
API_URL = f"https://{HOST}/api.php"
USER_AGENT = "claude-autopilot-factorio/1.0"
TIMEOUT_S = 10
MAX_RESPONSE_BYTES = 4_000_000
CACHE_TTL_S = 7 * 24 * 3600
SEARCH_LIMIT = 8
LEAD_CHARS = 3000
SECTION_CHARS = 4000
SECTION_LIST_MAX = 60
MAX_TITLE = 200
MAX_QUERY = 200
SNIPPET_CHARS = 160
SCHEMES = ("http", "https", "ftp", "file", "javascript", "data", "mailto", "ws", "wss")
LANG_SUBPAGE = re.compile(r"/[a-z]{2,3}(-[a-z]+)?$")


class WikiError(Exception):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http_get(params: dict[str, str]) -> bytes:
    """GET the wiki API with these query parameters; at most MAX_RESPONSE_BYTES. The host is
    constant and an HTTP redirect is an error."""
    url = API_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT_S) as r:
            return r.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as e:
        raise WikiError("wiki_unreachable", f"the wiki answered HTTP {e.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise WikiError("wiki_unreachable", f"{type(e).__name__}: {e}") from None


def _api(params: dict[str, str]) -> dict:
    raw = http_get({**params, "format": "json"})
    try:
        data = json.loads(raw)
    except ValueError:
        raise WikiError("wiki_unreachable", "the wiki answered something that is not JSON") from None
    if not isinstance(data, dict):
        raise WikiError("wiki_unreachable", "unexpected answer from the wiki")
    return data


def check_title(title) -> str:
    """A page title usable as an API parameter, or WikiError bad_args."""
    if not isinstance(title, str) or not title.strip():
        raise WikiError("bad_args", "page must be a non-blank string, e.g. \"Pollution\"")
    t = title.strip()
    low = t.lower()
    if (len(t) > MAX_TITLE or "//" in t or re.search(r"[\x00-\x1f<>\[\]{}|#\\]", t)
            or any(low.startswith(s + ":") for s in SCHEMES)):
        raise WikiError("bad_args", "page must be a page title like \"Pollution\" or "
                        "\"Transport belts\", not a URL or markup")
    return t


def check_query(query) -> str:
    if not isinstance(query, str) or not query.strip():
        raise WikiError("bad_args", "query must be a non-blank string")
    q = re.sub(r"\s+", " ", query.strip())
    if len(q) > MAX_QUERY or re.search(r"[\x00-\x1f]", q) or "//" in q:
        raise WikiError("bad_args", f"query must be plain words, at most {MAX_QUERY} characters")
    return q


# ------------------------------------------------------------------ cache

def _key(kind: str, name: str) -> str:
    return hashlib.sha256(f"{kind}\0{name.lower()}".encode()).hexdigest()[:32] + ".json"


def cache_get(cache_dir: Path | None, kind: str, name: str, now: float | None = None):
    if cache_dir is None:
        return None
    try:
        entry = json.loads((Path(cache_dir) / _key(kind, name)).read_text(encoding="utf-8"))
        if (time.time() if now is None else now) - entry["fetched"] <= CACHE_TTL_S:
            return entry["data"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def cache_put(cache_dir: Path | None, kind: str, name: str, data) -> None:
    if cache_dir is None:
        return
    try:
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
        (Path(cache_dir) / _key(kind, name)).write_text(
            json.dumps({"fetched": time.time(), "data": data}), encoding="utf-8")
    except OSError:
        pass  # a cache that cannot be written is only a cache miss next time


# ------------------------------------------------------------------ wikitext -> text

_DROP_TEMPLATES = ("languages", "about", "translation", "stub", "clear", "navbox", "nav",
                   "sidebar", "disambig", "dablink", "see also", "main", "otheruses",
                   "outdated", "mainpage", "category", "tocright", "toc", "!", "-")


def _template(inner: str) -> str:
    """Plain text for one template body (without the braces); '' for noise."""
    parts = [p.strip() for p in inner.split("|")]
    name = parts[0].lower().lstrip(":")
    args = [p for p in parts[1:] if p]
    positional = [p for p in args if not re.match(r"^[\w -]+=", p)]
    if name.startswith(("infobox", "nav", "about")) or name in _DROP_TEMPLATES:
        return ""
    if name.startswith("icon"):
        first = positional[0] if positional else ""
        count = positional[1] if len(positional) > 1 else ""
        return f"{first} x{count}" if count else first
    if name == "history":
        return f"[{positional[0]}] " + " ".join(positional[1:]).replace("\n", " ").replace("* ", "").strip() if positional else ""
    return " ".join(positional)


_CELL_ATTRS = re.compile(r"^(?:\s*[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s|]+))+\s*\|(?!\|)")


def _cell(text: str) -> str:
    return _CELL_ATTRS.sub("", text, count=1).strip()


def _tables(text: str) -> str:
    """Wikitext tables to rows 'a | b | c', one line each."""
    out: list[str] = []
    row: list[str] = []
    in_table = 0

    def flush():
        nonlocal row
        cells = [c for c in (re.sub(r"\s+", " ", x).strip() for x in row) if c]
        if cells:
            out.append(" | ".join(cells))
        row = []

    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("{|"):
            in_table += 1
            flush()
        elif not in_table:
            out.append(line)
        elif s.startswith("|}"):
            flush()
            in_table -= 1
        elif s.startswith("|-"):
            flush()
        elif s.startswith("|+"):
            flush()
            out.append(_cell(s[2:]))
        elif s.startswith("!") or s.startswith("|"):
            for piece in re.split(r"\|\||!!", s[1:]):
                row.append(_cell(piece))
        elif row and s:
            s = s.lstrip("*#: ")
            row[-1] = f"{row[-1]}; {s}" if row[-1] else s
    flush()
    return "\n".join(out)


def clean(wikitext: str) -> str:
    """Compact plain text from MediaWiki markup: templates, links, tables and tags flattened."""
    t = re.sub(r"<!--.*?-->", "", wikitext, flags=re.S)
    t = re.sub(r"<(gallery|ref|noinclude|references|math|syntaxhighlight|pre)\b[^>]*?(/>|>.*?</\1>)",
               "", t, flags=re.S | re.I)
    t = re.sub(r"\[\[(?:File|Image|Category):[^\[\]]*\]\]", "", t, flags=re.I)
    t = re.sub(r"\[\[([^\[\]|]*)\|([^\[\]]*)\]\]", r"\2", t)
    t = re.sub(r"\[\[([^\[\]]*)\]\]", lambda m: m.group(1).lstrip(":"), t)
    t = re.sub(r"\[(?:https?:)?//\S+\s+([^\]]*)\]", r"\1", t)
    t = re.sub(r"\[(?:https?:)?//\S+\]", "", t)
    for _ in range(8):  # innermost templates first
        n = re.sub(r"\{\{([^{}]*)\}\}", lambda m: _template(m.group(1)), t)
        if n == t:
            break
        t = n
    t = _tables(t)
    t = re.sub(r"<br\s*/?>", " ", t, flags=re.I)
    t = re.sub(r"</?[a-zA-Z][^>]*>", "", t)
    t = re.sub(r"'{2,5}", "", t)
    t = html.unescape(t).replace("\xa0", " ")
    lines = []
    for line in t.split("\n"):
        line = line.strip()
        m = _HEADING.match(line)
        if m:
            line = "#" * (len(m.group(1)) - 1) + " " + m.group(2)
        elif line[:1] in ("*", "#", ":", ";"):
            bullet = "*" in line[:3] or "#" in line[:3]
            line = ("- " if bullet else "") + line.lstrip("*#:; ")
        line = re.sub(r"[ \t]+", " ", line)
        if line in ("__NOTOC__", "__TOC__"):
            continue
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


_HEADING = re.compile(r"^(={2,6})\s*(.*?)\s*\1$")


def split_sections(wikitext: str):
    """(lead, [(level, title, body)]) from raw wikitext; a section's body runs to the next
    heading of any level."""
    lead: list[str] = []
    secs: list[list] = []
    in_table = 0
    for line in wikitext.split("\n"):
        s = line.strip()
        if s.startswith("{|"):
            in_table += 1
        elif s.startswith("|}"):
            in_table = max(0, in_table - 1)
        m = None if in_table else _HEADING.match(s)
        if m:
            secs.append([len(m.group(1)), clean(m.group(2)) or m.group(2), []])
        else:
            (secs[-1][2] if secs else lead).append(line)
    return "\n".join(lead), [(lv, ti, "\n".join(b)) for lv, ti, b in secs]


def find_section(secs, wanted) -> int | None:
    """Index into secs for a heading text (case-insensitive) or a 1-based number."""
    w = str(wanted).strip().lstrip("#").strip()
    if w.isdigit() and 1 <= int(w) <= len(secs):
        return int(w) - 1
    for i, (_, title, _) in enumerate(secs):
        if title.lower() == w.lower():
            return i
    for i, (_, title, _) in enumerate(secs):
        if w.lower() in title.lower():
            return i
    return None


def section_text(secs, i: int) -> str:
    """A section with its subsections (up to the next heading of the same or higher level)."""
    level = secs[i][0]
    parts = [clean(secs[i][2])]
    for lv, title, body in secs[i + 1:]:
        if lv <= level:
            break
        parts.append("#" * (lv - 1) + " " + title + "\n" + clean(body))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(p for p in parts if p)).strip()


def _slice(text: str, start: int, size: int) -> tuple[str, str | None]:
    chunk = text[start:start + size]
    more = None
    if start + size < len(text):
        more = (f"characters {start + size} to {len(text)} not shown: call again with "
                f"from_char {start + size}")
    return chunk, more


# ------------------------------------------------------------------ lookups

def search(query: str, cache_dir: Path | None) -> tuple[dict, bool]:
    """({status, results [{title, snippet}]}, cached)."""
    q = check_query(query)
    hit = cache_get(cache_dir, "search", q)
    if hit is not None:
        return hit, True
    data = _api({"action": "query", "list": "search", "srsearch": q, "srlimit": "20",
                 "srprop": "snippet", "srnamespace": "0"})
    if "error" in data:
        raise WikiError("wiki_error", str(data["error"].get("info", "search failed"))[:200])
    rows = []
    for r in (data.get("query") or {}).get("search") or []:
        title = r.get("title")
        if not isinstance(title, str) or LANG_SUBPAGE.search(title):
            continue
        snip = clean(html.unescape(re.sub(r"</?span[^>]*>", "", r.get("snippet") or "")))
        rows.append({"title": title, "snippet": re.sub(r"\s+", " ", snip)[:SNIPPET_CHARS]})
        if len(rows) == SEARCH_LIMIT:
            break
    if not rows:  # the full-text index misses multi-word queries; try title prefixes
        op = http_get({"action": "opensearch", "search": q, "limit": str(SEARCH_LIMIT),
                       "format": "json"})
        try:
            titles = json.loads(op)[1]
        except (ValueError, IndexError, TypeError):
            titles = []
        rows = [{"title": t, "snippet": ""} for t in titles
                if isinstance(t, str) and not LANG_SUBPAGE.search(t)][:SEARCH_LIMIT]
    out = {"status": "ok", "query": q, "results": rows}
    if not rows:
        out["hint"] = "no match: try one or two plain words, or a page title like \"Pollution\""
    cache_put(cache_dir, "search", q, out)
    return out, False


def fetch_page(title: str, cache_dir: Path | None) -> tuple[dict, bool]:
    """({title, wikitext}, cached) for one page (redirects followed inside the wiki)."""
    t = check_title(title)
    hit = cache_get(cache_dir, "page", t)
    if hit is not None:
        return hit, True
    data = _api({"action": "parse", "page": t, "prop": "wikitext", "redirects": "1"})
    if "error" in data:
        code = data["error"].get("code")
        if code == "missingtitle":
            raise WikiError("page_not_found", f"the wiki has no page {t!r}: use wiki_search "
                            "to find its title")
        raise WikiError("wiki_error", f"{code}: {str(data['error'].get('info', ''))[:150]}")
    parse = data.get("parse") or {}
    text = (parse.get("wikitext") or {}).get("*")
    if not isinstance(text, str):
        raise WikiError("wiki_unreachable", "the wiki's answer holds no page text")
    page = {"title": parse.get("title") or t, "wikitext": text}
    cache_put(cache_dir, "page", t, page)
    return page, False


def read_page(title: str, section, from_char: int, cache_dir: Path | None) -> tuple[dict, bool]:
    page, cached = fetch_page(title, cache_dir)
    lead, secs = split_sections(page["wikitext"])
    out: dict = {"status": "ok", "page": page["title"]}
    if section is None or (isinstance(section, str) and not section.strip()):
        text, more = _slice(clean(lead), from_char, LEAD_CHARS)
        out["text"] = text
        listed = [f"{'  ' * (lv - 2)}{i + 1}. {ti}" for i, (lv, ti, _) in enumerate(secs)]
        out["sections"] = listed[:SECTION_LIST_MAX]
        if len(listed) > SECTION_LIST_MAX:
            out["sections_more"] = f"{len(listed) - SECTION_LIST_MAX} more sections not listed"
        out["hint"] = "pass section (a heading or its number) to read one"
    else:
        i = find_section(secs, section)
        if i is None:
            raise WikiError("section_not_found", f"page {page['title']!r} has no section "
                            f"{section!r}; its sections: " + "; ".join(
                                f"{k + 1}. {s[1]}" for k, s in enumerate(secs[:SECTION_LIST_MAX])))
        out["section"] = secs[i][1]
        text, more = _slice(section_text(secs, i), from_char, SECTION_CHARS)
        out["text"] = text
    if more:
        out["more"] = more
    return out, cached
