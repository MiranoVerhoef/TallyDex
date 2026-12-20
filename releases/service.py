"""A read-only release calendar. The publisher's announcements and TCGdex are separate sources."""
import datetime as dt
import hashlib
import json
import logging
import os
import re
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("DATA_DIR", "/data"))
INTERVAL = max(300, int(os.environ.get("REFRESH_SECONDS", "21600")))
SCHEDULE = "https://press.pokemon.com/en/Items/Schedule/Pokemon-Trading-Card-Game?types=3"
NEWS = "https://www.pokemon.com/us/pokemon-news"
APIS = [os.environ.get("TCGDEX_DEV_URL", "https://tcgdex.tallydex.nl/v2/en"),
        "https://api.tcgdex.net/v2/en"]
LOG = logging.getLogger("releases")


def fetch(url, data=None):
    headers = {"User-Agent": "TallyDexReleaseCalendar/1.0", "Accept": "*/*"}
    if data is not None or "/AjaxThumbnailFetch" in url:
        headers["X-Requested-With"] = "XMLHttpRequest"
    request = Request(url, data=data, headers=headers)
    with urlopen(request, timeout=20) as response:
        payload = response.read(8 * 1024 * 1024 + 1)
    if len(payload) > 8 * 1024 * 1024:
        raise ValueError("Source response exceeds limit")
    return payload


def soup(url):
    return BeautifulSoup(fetch(url), "html.parser")


def normalized(value):
    simplified = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in simplified if c.isascii() and c.isalnum())


def slug(value):
    simplified = unicodedata.normalize("NFKD", value.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", simplified).strip("-")


def parse_date(value):
    return dt.datetime.strptime(value.strip(), "%B %d, %Y").date().isoformat()


def parse_schedule(page, today):
    releases = []
    for row in page.select("tr"):
        title = row.select_one("a.prod-name")
        date = row.select_one("td.td-date")
        if not title or not date:
            continue
        try:
            release_date = parse_date(date.get_text(strip=True))
        except ValueError:
            continue
        if dt.date.fromisoformat(release_date) < today - dt.timedelta(days=120):
            continue
        name = title.get_text(" ", strip=True)
        name = re.sub(r"^Pokémon TCG:\s*", "", name)
        series = None
        for prefix, series_id in [("Mega Evolution", "me"), ("Scarlet & Violet", "sv")]:
            if name.startswith(prefix + "—") or name.startswith(prefix + "–"):
                name = name[len(prefix) + 1:].strip()
                series = series_id
                break
        if normalized(name) == "30thcelebration":
            series = "me"
        kind = "promotion" if re.search(r"trick or trade|promo|mcdonald", name, re.I) else "expansion"
        if not series and kind != "promotion":
            continue
        release_id = ("mega-evolution-" if series == "me" and name != "30th Celebration" else
                      "scarlet-violet-" if series == "sv" else "") + slug(name)
        releases.append({"id": release_id, "name": name, "seriesID": series, "kind": kind,
                         "releaseDate": release_date, "region": "Worldwide",
                         "sourceURL": urljoin(SCHEDULE, title["href"]), "aliases": [name]})
    if not page.select("a.prod-name"):
        raise ValueError("Press catalogue structure unavailable")
    return releases


def parse_promo(page, url):
    title = page.select_one('meta[name="pkm-title"]')
    published = page.select_one('meta[name="pkm-publish-date"]')
    if not title or not published:
        return None
    headline = title.get("content", "")
    if not re.search(r"mcdonald", headline, re.I) or "happy meal" not in headline.lower():
        return None
    if "TCG cards" not in page.get_text(" ", strip=True) and "Trading Card Game cards" not in page.get_text(" ", strip=True):
        return None
    date = dt.date.fromisoformat(published["content"][:10])
    # Publication is not necessarily a launch date. Only accept present-tense US launches.
    description = page.select_one('meta[name="description"]')
    if not description or "can now" not in description.get("content", "").lower() or "in the us" not in headline.lower():
        return None
    end = re.search(r"Through ([A-Z][a-z]+ \d{1,2}, \d{4})", page.get_text(" ", strip=True))
    image = page.select_one('meta[property="og:image"]')
    result = {"id": f"mcdonalds-{date.year}", "name": f"McDonald's Collection {date.year}",
              "seriesID": None, "kind": "promotion", "releaseDate": date.isoformat(),
              "region": "US", "sourceURL": url, "aliases": [f"McDonald's Collection {date.year}"]}
    if end:
        result["endDate"] = parse_date(end[1])
    if image:
        result["artworkURL"] = image.get("content")
    if previews := promo_card_previews(page):
        result["previewImages"] = previews
    return result


def promo_card_previews(page):
    previews = {}
    for image in page.select("img[src]"):
        url = image["src"]
        parts = urlsplit(url)
        filename = parts.path.rsplit("/", 1)[-1]
        if parts.scheme != "https" or parts.hostname != "mcdn.pokemon.com" or "/cards/" not in parts.path:
            continue
        match = re.fullmatch(r"[A-Za-z0-9]+_EN_(\d+)\.(?:png|jpg|webp)", filename, re.I)
        if not match:
            continue
        number = int(match[1])
        previews[number] = {"id": slug(filename.rsplit(".", 1)[0]), "title": f"Card {number}",
                            "url": url, "kind": "card"}
    return [previews[number] for number in sorted(previews)][:50]


def press_image_previews(page, kind):
    previews = []
    for image in page.select("img.imagingThumb[data-src]"):
        url = image["data-src"]
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != "imguscdn.gamespress.com":
            continue
        filename = image.get("alt", "").rsplit(".", 1)[0]
        if not filename or "logo" in filename.casefold():
            continue
        title = filename.split("—", 1)[-1].replace("_", " ")
        previews.append({"id": image.get("data-fileguid") or slug(filename),
                         "title": title, "url": url, "kind": kind})
    return previews


def press_previews(page, source_url):
    match = re.search(r"fileTabs\.init\('(/en/Items/FetchTabContent\?[^']+)'", str(page))
    if not match:
        return []
    endpoint = urljoin(source_url, match[1])
    previews = {}
    for tab in page.select("li[data-tab]"):
        title = tab.get_text(" ", strip=True).lower()
        kind = "product" if "product shot" in title else "card" if "card" in title else None
        if not kind or "logo" in title:
            continue
        pane = page.find(id="pane-" + tab["data-tab"])
        content = pane.select_one("[data-fct]") if pane else None
        if not content:
            continue
        data = urlencode({"assetType": "FileCollection", "offset": 0,
                          "fileCollectionTypeId": content["data-fct"]}).encode()
        response = json.loads(fetch(endpoint, data))
        listing = BeautifulSoup(response["html"], "html.parser")
        for thumbnail in listing.select(".ph[data-x]")[:8]:
            image_page = soup(urljoin(source_url, "/en/Files/AjaxThumbnailFetch") + "?" + thumbnail["data-x"])
            for preview in press_image_previews(image_page, kind):
                previews[preview["id"]] = preview
    return list(previews.values())[:50]


def discover_promos():
    page = soup(NEWS)
    urls = set()
    for link in page.select("a[href]"):
        url = urljoin(NEWS, link["href"])
        parts = urlsplit(url)
        if parts.hostname == "www.pokemon.com" and parts.path.startswith(("/us/news/", "/us/pokemon-news/")):
            if re.search(r"mcdonald|happy-meal", parts.path, re.I):
                urls.add(url)
    if not page.select("a[href]"):
        raise ValueError("Pokémon news index unavailable")
    results = []
    for url in sorted(urls)[:12]:
        try:
            if result := parse_promo(soup(url), url):
                results.append(result)
        except Exception as error:
            LOG.warning("Promotion article unavailable: %s", error)
    return results


def match_catalog(release, sets):
    names = {normalized(name) for name in [release["name"], *release.get("aliases", [])]}
    matches = {item["id"] for item in sets if normalized(item.get("name", "")) in names}
    return next(iter(matches)) if len(matches) == 1 else None


def catalog_sets():
    combined = {}
    succeeded = 0
    for api in APIS:
        try:
            items = json.loads(fetch(api.rstrip("/") + "/sets"))
            if not isinstance(items, list) or not items:
                raise ValueError("Empty or invalid TCGdex catalogue")
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    combined.setdefault(item["id"], item)
            succeeded += 1
        except Exception as error:
            LOG.warning("TCGdex source failed: %s", error)
    if not succeeded:
        raise RuntimeError("Both TCGdex sources unavailable")
    return list(combined.values())


def read_json(path, fallback):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return fallback


def merge_release(previous, incoming):
    result = {**previous, **{key: value for key, value in incoming.items() if value is not None}}
    result["aliases"] = sorted(set(previous.get("aliases", []) + incoming.get("aliases", [])))
    return result


def atomic_save(path, document):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False))
    temporary.replace(path)


def refresh():
    old = read_json(DATA / "calendar.json", {})
    entries = {item["id"]: item for item in old.get("releases", [])}
    seeds = read_json(ROOT / "seed.json", [])
    for seed in seeds:
        entries[seed["id"]] = merge_release(seed, entries.get(seed["id"], {}))
    status = {}
    today = dt.datetime.now(dt.timezone.utc).date()
    for label, discover in [("pressSchedule", lambda: parse_schedule(soup(SCHEDULE), today)),
                            ("pokemonNews", discover_promos)]:
        try:
            for entry in discover():
                entries[entry["id"]] = merge_release(entries.get(entry["id"], {}), entry)
            status[label] = "ok"
        except Exception as error:
            LOG.warning("%s unavailable: %s", label, error)
            status[label] = "unavailable"
    overrides = read_json(DATA / "overrides.json", [])
    for entry in overrides:
        if entry.get("disabled"):
            entries.pop(entry["id"], None)
        else:
            entries[entry["id"]] = merge_release(entries.get(entry["id"], {}), entry)
    for entry in entries.values():
        source_url = entry["sourceURL"]
        release_date = dt.date.fromisoformat(entry["releaseDate"])
        if release_date < today - dt.timedelta(days=120):
            continue
        if entry.get("tcgdexSetID") and release_date <= today and entry.get("artworkURL"):
            continue
        try:
            if source_url.startswith("https://press.pokemon.com/"):
                page = soup(source_url)
                if not entry.get("artworkURL"):
                    image = page.select_one("img.productLogo")
                    if image and image.get("src"):
                        entry["artworkURL"] = urljoin(source_url, image["src"])
                previews = press_previews(page, source_url)
            elif source_url.startswith("https://www.pokemon.com/") and entry["kind"] == "promotion":
                previews = promo_card_previews(soup(source_url))
            else:
                continue
            if previews:
                combined = {image["id"]: image for image in entry.get("previewImages", [])}
                combined.update({image["id"]: image for image in previews})
                entry["previewImages"] = list(combined.values())[:50]
        except Exception as error:
            LOG.warning("Preview images unavailable for %s: %s", entry["id"], error)
    for seed in seeds:
        entry = entries.get(seed["id"])
        if not entry:
            continue
        verified = {image["id"]: image for image in seed.get("previewImages", [])
                    if image.get("kind") == "card" and image.get("number")}
        for image in entry.get("previewImages", []):
            if known := verified.get(image["id"]):
                image["title"] = known["title"]
                image["number"] = known["number"]
    try:
        sets = catalog_sets()
        for entry in entries.values():
            entry["tcgdexSetID"] = match_catalog(entry, sets) or entry.get("tcgdexSetID")
        status["tcgdex"] = "ok"
    except Exception as error:
        LOG.warning("%s", error)
        status["tcgdex"] = "unavailable"
    document = {"schemaVersion": 1, "updatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
                "sources": status, "releases": sorted(entries.values(), key=lambda e: e["releaseDate"])}
    atomic_save(DATA / "calendar.json", document)
    LOG.info("Saved %s releases", len(entries))


def feed():
    document = read_json(DATA / "calendar.json", {"schemaVersion": 1, "updatedAt": None, "sources": {},
                                                "releases": read_json(ROOT / "seed.json", [])})
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    for entry in document["releases"]:
        entry["status"] = "upcoming" if entry["releaseDate"] > today else "released"
        entry["catalogStatus"] = "available" if entry.get("tcgdexSetID") else "pending"
    return document


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health/live":
            result, code = {"status": "ok"}, 200
        elif path == "/health/ready":
            ready = (DATA / "calendar.json").is_file()
            result, code = {"status": "ready" if ready else "initializing"}, 200 if ready else 503
        elif path == "/v1/releases":
            result, code = feed(), 200
        else:
            result, code = {"error": "Not found"}, 404
        body = json.dumps(result, ensure_ascii=False).encode()
        etag = '"' + hashlib.sha256(body).hexdigest() + '"'
        if code == 200 and path == "/v1/releases" and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.end_headers()
        self.wfile.write(body)


def run():
    logging.basicConfig(level=logging.INFO)
    DATA.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                refresh()
            except Exception:
                LOG.exception("Refresh failed; retaining previous calendar")
            stop.wait(INTERVAL)

    threading.Thread(target=loop, daemon=True).start()
    try:
        ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
    finally:
        stop.set()


if __name__ == "__main__":
    run()
