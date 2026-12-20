"""Samler ad tech-feeds i én lille fil: data/latest.md.

Gemmer kun titel, link, dato og et kort uddrag fra hvert feed, aldrig hele artikler.
Sider uden feed overvåges for nye links/linjer (data/state.json husker, hvad der er set).
Respekterer robots.txt og bruger en ærlig User-Agent. Kun standardbiblioteket.
"""
import html, json, os, re, sys, time, urllib.parse, urllib.request, urllib.robotparser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

UA = "adtech-feeds/1.0 (+https://github.com/soerenmj/adtech-feeds)"
CPH = ZoneInfo("Europe/Copenhagen")
EXCERPT, MAX_BYTES, KEEP_DAYS = 200, 8_000_000, 4


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read(MAX_BYTES)
        except urllib.error.HTTPError:
            raise
        except Exception:
            if attempt:
                raise
            time.sleep(3)


def allowed(url):
    p = urllib.parse.urlsplit(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        rp.parse(get(f"{p.scheme}://{p.netloc}/robots.txt").decode("utf-8", "replace").splitlines())
    except Exception:
        return True  # ingen læsbar robots.txt
    return rp.can_fetch(UA, url)


def clean(s, n=None):
    s = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(s or "")))
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*The post .{3,250}? (?:first appeared|appeared first) on .*$", "", s)
    return s if not n or len(s) <= n else s[:n].rsplit(" ", 1)[0] + "…"


def when(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse_feed(raw, n=EXCERPT):
    raw = raw.lstrip()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:  # ugyldige tegn eller løse &-tegn i feedet
        t = re.sub(r"[^\t\n\r\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", "", raw.decode("utf-8", "replace"))
        root = ET.fromstring(re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", t).encode())
    tag = lambda e: e.tag.rsplit("}", 1)[-1].lower()
    out = []
    for e in root.iter():
        if tag(e) not in ("item", "entry", "url"):
            continue
        f = {}
        for c in e.iter():
            t = tag(c)
            if t == "link" and c.get("href"):
                if c.get("rel", "alternate") == "alternate":
                    f.setdefault("link", c.get("href"))
            elif c.text and c.text.strip():
                f.setdefault(t, c.text.strip())
        link = f.get("link") or f.get("loc") or f.get("guid", "")
        if link.startswith("http"):
            out.append({"title": clean(f.get("title"), 250) or link, "url": link,
                        "date": when(f.get("pubdate") or f.get("published") or f.get("date")
                                     or f.get("publication_date") or f.get("updated") or f.get("lastmod")),
                        "text": clean(f.get("description") or f.get("summary") or (f.get("content") if n > EXCERPT else ""), n)})
    if not out and tag(root) not in ("rss", "feed", "rdf", "urlset"):
        raise ValueError("ikke et feed")
    return out


class Page(HTMLParser):
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "td", "tr", "div", "br", "section", "article"}

    def __init__(self, base):
        super().__init__()
        self.base, self.links, self.lines = base, {}, []
        self.skip, self.buf, self.href, self.atext = 0, [], None, []

    def flush(self):
        t = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        if len(t) > 25:
            self.lines.append(t)
        self.buf = []

    def handle_starttag(self, t, a):
        if t in ("script", "style", "noscript"):
            self.skip += 1
        if t in self.BLOCK:
            self.flush()
        if t == "a":
            self.href, self.atext = urllib.parse.urljoin(self.base, dict(a).get("href") or ""), []

    def handle_endtag(self, t):
        if t in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        if t in self.BLOCK:
            self.flush()
        if t == "a" and self.href:
            s = re.sub(r"\s+", " ", "".join(self.atext)).strip()
            if s or self.href not in self.links:
                self.links[self.href] = self.links.get(self.href) or s
            self.href = None

    def handle_data(self, d):
        if not self.skip:
            self.buf.append(d)
            if self.href:
                self.atext.append(d)


def fetch(entry):
    try:
        if not allowed(entry[1]):
            return entry, None, "robots.txt tillader det ikke"
        return entry, get(entry[1]), None
    except Exception as e:
        return entry, None, f"{type(e).__name__}: {str(e)[:80]}"


def watch(entries, results, state, now, failed, extract):
    """Nye links/linjer siden sidst. Første gang en side ses, er alt udgangspunkt og rapporteres ikke."""
    new = {}
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
    for e in entries:
        _, raw, err = results[e[1]]
        found = {} if err else extract(e, raw)
        if not found:
            failed.append((e[0], err or "intet indhold fundet"))
            continue
        first = e[1] not in state
        seen = state.setdefault(e[1], {})
        for k, text in found.items():
            if k not in seen:
                seen[k] = "" if first else now.isoformat()
        new[e[0]] = [(k, found[k], seen[k]) for k in found if seen[k] > cutoff]
    return new


def main():
    src = json.load(open("sources.json"))
    now = datetime.now(timezone.utc)
    hours = int(os.environ.get("HOURS") or 0) or (76 if now.astimezone(CPH).weekday() == 0 else 28)
    since = now - timedelta(hours=hours)
    every = src["feeds"] + src["watch_links"] + src["watch_text"]
    with ThreadPoolExecutor(8) as ex:
        results = {r[0][1]: r for r in ex.map(fetch, every)}

    failed, undated, notes, blocks, total = [], [], [], [], 0
    stats = {}
    for name, url in src["feeds"]:
        _, raw, err = results[url]
        if not err:
            try:
                # GPT-noterne er Googles egne korte ændringslister og tages med i længere form
                items = parse_feed(raw, 1200 if "release notes" in name else EXCERPT)
            except Exception as e:
                err = f"kunne ikke læses: {str(e)[:60]}; starter med {raw[:40]!r}"
        if err:
            failed.append((name, err))
            continue
        # GPT release notes er ugevise (dato = mandag), så de får et bredere vindue
        lim = now - timedelta(days=9) if "release notes" in name else since
        hit = [i for i in items if i["date"] and lim <= i["date"] <= now + timedelta(hours=12)]
        if items and not any(i["date"] for i in items):
            undated.append(name)
        if not items:
            notes.append(f"{name} (feedet var tomt)")
        elif len(hit) == len(items) and len(items) > 1:
            notes.append(f"{name} (hele feedet er i vinduet, ældre artikler kan mangle)")
        stats[name] = [len(items), len(hit)]
        seen, rows = set(), []
        for i in sorted(hit, key=lambda x: x["date"], reverse=True):
            if i["url"] in seen:
                continue
            seen.add(i["url"])
            text = "" if i["text"] == i["title"] or name in src["title_only"] else i["text"]
            rows.append(f'- {i["date"].astimezone(CPH):%d/%m %H:%M} | {i["title"]} | {i["url"]}' + (f' | {text}' if text else ""))
        total += len(rows)
        if rows:
            blocks.append(f"## {name}\n" + "\n".join(rows))

    path = "data/state.json"
    state = json.load(open(path)) if os.path.exists(path) else {}

    def links(e, raw):
        p = Page(e[1]); p.feed(raw.decode("utf-8", "replace"))
        return {u: t for u, t in p.links.items() if re.match(e[2], u)}

    def lines(e, raw):
        p = Page(e[1]); p.feed(raw.decode("utf-8", "replace")); p.flush()
        return {t[:300]: t for t in p.lines}

    new = watch(src["watch_links"], results, state, now, failed, links)
    new.update(watch(src["watch_text"], results, state, now, failed, lines))
    url_of = {e[0]: e[1] for e in src["watch_links"] + src["watch_text"]}
    w = []
    for name, rows in new.items():
        if rows:
            rows = rows[:25]
            w.append(f"### {name} ({url_of[name]})\n" + "\n".join(
                f"- set første gang {datetime.fromisoformat(s).astimezone(CPH):%d/%m} | "
                + (f"{t or k} | {k}" if k.startswith("http") else clean(t, EXCERPT)) for k, t, s in rows))

    os.makedirs("data", exist_ok=True)
    json.dump(state, open(path, "w"), ensure_ascii=False, indent=0)
    head = (f"# Ad tech-feeds\ndate: {now.astimezone(CPH):%Y-%m-%d}\ngenerated: {now.astimezone(CPH):%Y-%m-%d %H:%M}\n"
            f"window_from: {since.astimezone(CPH):%Y-%m-%d %H:%M}\nitems: {total}\n"
            "ikke hentet: " + ("; ".join(f"{n} ({e})" for n, e in failed) or "ingen") + "\n"
            "uden datoer: " + (", ".join(undated) or "ingen") + "\n"
            "bemærk: " + ("; ".join(notes) or "intet") + "\n")
    body = "\n\n".join(blocks) or "Ingen nye artikler i vinduet."
    body += "\n\n## Ændringer på sider uden feed\n" + ("\n".join(w) or "Ingen ændringer siden sidst.")
    json.dump({"generated": now.isoformat(timespec="seconds"), "feeds_i_alt_og_i_vindue": stats, "fejl": failed},
              open("data/stats.json", "w"), ensure_ascii=False, indent=1)
    open("data/latest.md", "w").write(head + "\n" + body + "\n")
    print(head)
    for k, v in stats.items():
        print(f"{k}: {v[0]} i feed, {v[1]} i vinduet")
    for k, v in new.items():
        print(f"{k}: {len(v)} nye, {len(state[url_of[k]])} kendte")
    if len(failed) > len(every) // 2:
        sys.exit("Over halvdelen af kilderne fejlede")


if __name__ == "__main__":
    main()
