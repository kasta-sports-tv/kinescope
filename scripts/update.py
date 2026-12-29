#!/usr/bin/env python3
"""Collect live and upcoming Kinescope HLS URLs from sportcast.pro."""

import json
import re
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

API_URL = "https://sportcast.pro/api/events"
SITE_URL = "https://sportcast.pro/"
KYIV = ZoneInfo("Europe/Kyiv")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    ),
    "Referer": SITE_URL,
    "Origin": "https://sportcast.pro",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Upgrade-Insecure-Requests": "1",
}


class IframeParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.src = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "iframe" and self.src is None:
            self.src = dict(attrs).get("src")


def fetch(url, referer=SITE_URL, iframe=False):
    # A new Request is created for every attempt. Reusing one Request object
    # does not change headers and made the old three retries identical.
    referers = [referer]
    if iframe:
        # Try the player origin first (seen as the Referer on football HLS
        # requests), then the actual Sportcast page as a fallback.
        for candidate in ("https://embed.new.video/", SITE_URL, "https://sportcast.pro/events"):
            if candidate not in referers:
                referers.append(candidate)

    last_error = None
    attempts = referers if iframe else [referer] * 3
    for attempt, current_referer in enumerate(attempts, 1):
        headers = dict(HEADERS)
        headers["Referer"] = current_referer
        if iframe:
            headers.update({
                "Sec-Fetch-Dest": "iframe",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "cross-site",
            })
        request = Request(url, headers=headers)
        try:
            with urlopen(request, timeout=30) as response:
                return response.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            body = exc.read(1200).decode("utf-8", errors="replace")
            detail = " ".join(body.split())[:500]
            last_error = RuntimeError(
                f"HTTP {exc.code}; server={exc.headers.get('Server', 'unknown')}; "
                f"content-type={exc.headers.get('Content-Type', 'unknown')}; "
                f"body={detail or '[empty]'}"
            )
            if exc.code not in (403, 429, 500, 502, 503, 504):
                break
        except (URLError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt < len(attempts):
            time.sleep(min(1.5 * attempt, 4))
    raise RuntimeError(f"Request failed for {url}: {last_error}")


def first_value(obj, *keys):
    if not isinstance(obj, dict):
        return None
    for key in keys:
        value = obj.get(key)
        if value not in (None, ""):
            return value
    return None


def text_value(value):
    if isinstance(value, dict):
        return first_value(value, "name", "title", "short", "label")
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def event_status(event):
    raw = first_value(event, "computedStatus", "status", "streamStatus")
    if isinstance(raw, dict):
        raw = first_value(raw, "value", "name", "status")
    return str(raw or "").strip().lower()


def iframe_url(embed):
    if not isinstance(embed, str):
        return None
    value = embed.strip()
    if value.startswith(("https://", "http://")) and "embed" in value:
        return value
    parser = IframeParser()
    try:
        parser.feed(value)
    except Exception:
        pass
    if parser.src:
        from urllib.parse import urljoin
        return urljoin(SITE_URL, parser.src)
    match = re.search(r'<iframe\b[^>]*\bsrc=["\']([^"\']+)["\']', value, re.I)
    if match:
        from urllib.parse import urljoin
        return urljoin(SITE_URL, match.group(1))
    return None


def extract_object(source, marker):
    """Extract a balanced JavaScript object after a known assignment marker."""
    match = re.search(marker, source)
    if not match:
        return None
    start = source.find("{", match.end())
    if start < 0:
        return None
    depth = 0
    in_string = False
    quote = ""
    escaped = False
    for index in range(start, len(source)):
        char = source[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                in_string = False
            continue
        if char in ('"', "'"):
            in_string = True
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    return None


def parse_player_options(html):
    raw = extract_object(html, r"\bplayerOptions\s*=")
    if not raw:
        raise ValueError("playerOptions object not found")
    # The observed playerOptions payload is JSON. Keep parsing strict to avoid
    # silently corrupting stream URLs if the site changes its response format.
    return json.loads(raw)


def parse_datetime(event):
    value = first_value(event, "datetime", "kickoff", "startTime", "startAt", "date")
    if isinstance(value, (int, float)):
        # API numeric timestamps are interpreted as Unix seconds (or ms).
        stamp = value / 1000 if value > 10_000_000_000 else value
        dt = datetime.fromtimestamp(stamp, tz=timezone.utc)
    elif isinstance(value, str):
        normalized = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            return {"source": value, "kyiv": None, "display": None}
        # API timestamps without an offset are treated as UTC, and this
        # assumption is explicit in the output.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    else:
        return {"source": value, "kyiv": None, "display": None}

    local = dt.astimezone(KYIV)
    return {
        "source": value,
        "kyiv": local.isoformat(timespec="seconds"),
        "display": local.strftime("%d.%m.%Y %H:%M"),
    }


def event_title(event):
    title = first_value(event, "title", "name")
    if title:
        return str(title)
    home = text_value(first_value(event, "homeTeam", "home", "team1"))
    away = text_value(first_value(event, "awayTeam", "away", "team2"))
    if home and away:
        return f"{home} - {away}"
    return home or away or "Без назви"


def collect_event(event):
    embed = first_value(event, "playerEmbed", "player_embed", "embed")
    iframe = iframe_url(embed)
    if not iframe:
        raise ValueError("iframe URL not found in playerEmbed")

    html = fetch(iframe, referer=SITE_URL, iframe=True)
    options = parse_player_options(html)
    playlist = options.get("playlist") or []
    streams = []
    for item in playlist:
        if not isinstance(item, dict):
            continue
        sources = item.get("sources") or {}
        hls = sources.get("hls") or {}
        url = hls.get("src") if isinstance(hls, dict) else None
        if isinstance(url, str) and url.startswith(("https://", "http://")) and ".m3u8" in url:
            streams.append({
                "title": first_value(item, "title", "name"),
                "m3u8": url,
            })

    if not streams:
        raise ValueError("No HLS m3u8 source in playerOptions.playlist")

    parsed = urlparse(iframe)
    id_match = re.search(r"/(?:embed/)?([^/?#]+)", parsed.path)
    kinescope_id = id_match.group(1) if id_match else None
    if kinescope_id and kinescope_id.lower() in ("embed", "video"):
        kinescope_id = None
    if not kinescope_id:
        kinescope_id = first_value(event, "kinescopeId", "videoId", "playerId")

    home_obj = first_value(event, "homeTeam", "home", "team1")
    away_obj = first_value(event, "awayTeam", "away", "team2")
    when = parse_datetime(event)

    result = {
        "event_id": first_value(event, "id", "_id"),
        "title": event_title(event),
        "home": text_value(home_obj),
        "away": text_value(away_obj),
        "sport": text_value(first_value(event, "sport", "sportName")),
        "league": text_value(first_value(event, "league", "competition")),
        "status": event_status(event),
        "datetime_source": when["source"],
        "datetime_kyiv": when["kyiv"],
        "datetime_kyiv_display": when["display"],
        "kinescope_id": kinescope_id,
        "embed_url": iframe,
        "streams": streams,
    }
    # Convenience field for consumers expecting one primary HLS URL.
    result["m3u8"] = streams[0]["m3u8"]
    return result


def main():
    print(f"Loading events: {API_URL}")
    payload = json.loads(fetch(API_URL))
    if isinstance(payload, dict):
        events = first_value(payload, "events", "data", "results") or []
    else:
        events = payload
    if not isinstance(events, list):
        raise RuntimeError("Unexpected events API response: expected a list")

    selected = [
        item for item in events
        if isinstance(item, dict) and event_status(item) in ("live", "upcoming")
    ]
    print(f"API events: {len(events)}; live/upcoming selected: {len(selected)}")

    collected = []
    errors = []
    for index, event in enumerate(selected, 1):
        title = event_title(event)
        try:
            result = collect_event(event)
            collected.append(result)
            print(f"[{index}/{len(selected)}] OK: {title} ({len(result['streams'])} stream(s))")
        except Exception as exc:
            errors.append({"event_id": first_value(event, "id", "_id"), "title": title, "error": str(exc)})
            print(f"[{index}/{len(selected)}] ERROR: {title}: {exc}", file=sys.stderr)
        time.sleep(0.25)

    collected.sort(key=lambda item: item.get("datetime_kyiv") or "9999")
    output = {
        "updated_at": datetime.now(timezone.utc).astimezone(KYIV).isoformat(timespec="seconds"),
        "timezone": "Europe/Kyiv",
        "source": API_URL,
        "events_total": len(events),
        "events_selected": len(selected),
        "events_collected": len(collected),
        "events_failed": len(errors),
        "events": collected,
        "errors": errors,
    }

    target = Path("data/kinescope.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved {len(collected)} events to {target}; failed: {len(errors)}")
    # A partial result is still useful; fail only if every selected event failed.
    if selected and not collected:
        raise RuntimeError("All live/upcoming events failed; refusing to report a successful collection")


if __name__ == "__main__":
    main()
