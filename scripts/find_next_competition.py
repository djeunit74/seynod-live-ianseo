#!/usr/bin/env python3
import argparse
import datetime as dt
import html
import json
import re
import urllib.request
import urllib.error
import time
from pathlib import Path
from zoneinfo import ZoneInfo
from ianseo_entries import extract_entries, club_matches
from typing import Dict, List, Optional


MONTHS = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}


def fetch_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; SeynodNextCompetitionBot/1.0)",
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        },
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError) as exc:
            # Retry a transient transport/server failure once, never a 404 or
            # a rate limit (the scheduled refresh is itself the next attempt).
            if attempt or (isinstance(exc, urllib.error.HTTPError) and exc.code not in {408, 500, 502, 503, 504}):
                raise
            time.sleep(2)


def clean_text(value: str) -> str:
    value = re.sub(r"<br\s*/?>", " | ", value, flags=re.IGNORECASE)
    value = re.sub(r"<[^>]+>", "", value)
    value = html.unescape(value).replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value).strip()
    return value


def parse_end_date(date_text: str, year: int) -> Optional[dt.date]:
    date_text = date_text.strip()

    m = re.search(r"(\d{1,2})\s*([A-Za-z]{3})\s*-\s*(\d{1,2})\s*([A-Za-z]{3})", date_text)
    if m:
        return dt.date(year, MONTHS[m.group(4).title()[:3]], int(m.group(3)))

    m = re.search(r"(\d{1,2})\s*-\s*(\d{1,2})\s*([A-Za-z]{3})", date_text)
    if m:
        return dt.date(year, MONTHS[m.group(3).title()[:3]], int(m.group(2)))

    m = re.search(r"(\d{1,2})\s*([A-Za-z]{3})", date_text)
    if m:
        return dt.date(year, MONTHS[m.group(2).title()[:3]], int(m.group(1)))

    return None


def list_tournaments(year: int, country: str) -> List[Dict[str, str]]:
    url = f"https://www.ianseo.net/TourList.php?Year={year}&countryid={country}"
    page = fetch_text(url)

    rows = re.findall(
        r"<tr[^>]*onclick=\"window\.open\('Details\.php\?toId=(\d+)'[^\"]*\"[^>]*>(.*?)</tr>",
        page,
        flags=re.IGNORECASE | re.DOTALL,
    )

    tournaments: Dict[str, Dict[str, str]] = {}
    for to_id, row in rows:
        tds = re.findall(r"<td([^>]*)>(.*?)</td>", row, flags=re.IGNORECASE | re.DOTALL)
        by_class: Dict[str, str] = {}
        for attrs, inner in tds:
            cls = re.search(r'class="([^"]+)"', attrs, flags=re.IGNORECASE)
            if cls:
                by_class[cls.group(1)] = clean_text(inner)

        date_text = by_class.get("column7", "")
        end_date = parse_end_date(date_text, year)
        if not end_date:
            continue

        name = by_class.get("column3 mobile-noshow") or by_class.get(
            "column2 mobile-show-notresponsive results-lines-topspacing width-limiter",
            "",
        )
        organizer = by_class.get("column4 width-limiter", "")

        tournaments[to_id] = {
            "to_id": to_id,
            "year": str(year),
            "name": name,
            "organizer": organizer,
            "date_text": date_text,
            "end_date": end_date.isoformat(),
            "details_url": f"https://www.ianseo.net/Details.php?toId={to_id}",
        }

    if not rows and not re.search(r"TourList\.php|column7", page, re.I):
        raise ValueError("Page IANSEO de calendrier non reconnue")
    if rows and not tournaments:
        raise ValueError("Dates du calendrier IANSEO non reconnues")
    return sorted(tournaments.values(), key=lambda x: (x["end_date"], x["to_id"]))


def _extract_tour_url(details_html: str, to_id: str, filename: str) -> Optional[str]:
    path = r"(/TourData/\d+/" + re.escape(to_id) + "/" + filename + r"\.php)"
    match = re.search(r"""href\s*=\s*["'](?:https://www\.ianseo\.net)?""" + path + r"""["']""", details_html, flags=re.IGNORECASE)
    return "https://www.ianseo.net" + match.group(1) if match else None


def extract_ena_url(details_html: str, to_id: str) -> Optional[str]:
    return _extract_tour_url(details_html, to_id, "ENA")


def extract_ic_url(details_html: str, to_id: str) -> Optional[str]:
    return _extract_tour_url(details_html, to_id, "IC(?:CM)?")


def extract_club_entries(ena_html: str, keywords: List[str]) -> List[Dict[str, str]]:
    return extract_entries(ena_html, keywords)


def next_from_catalog(catalog, today, keywords):
    """Derive discovery from exactly the catalog published to the UI."""
    candidates = sorted(
        (t for t in catalog.get("tournaments", []) if t.get("end_date", "") >= today.isoformat()),
        key=lambda t: (t["end_date"], str(t["to_id"])),
    )
    errors = catalog.get("errors", [])
    partial = catalog.get("coverage_status") == "partial" or bool(errors)
    result = {
        "found": False,
        "checked_candidates": len(candidates),
        "errors": errors,
        "coverage_status": "partial" if partial else "published_entries_only",
    }
    for t in candidates:
        entries = [e for e in t.get("entries", []) if club_matches(e.get("club", ""), keywords)]
        if entries:
            result.update({
                "found": True,
                "next_competition": {
                    **{k: v for k, v in t.items() if k != "entries"},
                    "ic_url": t.get("ic_url") if t.get("ic_published") else None,
                    "club_entries": entries,
                    "seynod_entries": entries,
                },
                "message": ("Inscriptions précédemment publiées ; confirmation IANSEO en attente."
                            if t.get("stale") else
                            "Compétition détectée ; recherche incomplète." if partial else
                            "Compétition trouvée dans les inscriptions publiées."),
            })
            return result
    result["message"] = (
        "Recherche incomplète : certaines données IANSEO sont indisponibles. Impossible de conclure à une absence d'inscription."
        if partial else
        "Aucune compétition trouvée dans les inscriptions publiées ; les listes non publiées restent inconnues."
    )
    return result


def next_payload(catalog, today, keywords):
    return {
        "generated_at_utc": catalog["generated_at_utc"],
        "today": today.isoformat(),
        "country": catalog["country"],
        "keywords": keywords,
        **next_from_catalog(catalog, today, keywords),
    }


def find_next_competition(today: dt.date, keywords: List[str], country: str) -> Dict[str, object]:
    from build_competition_catalog import build_catalog
    return next_from_catalog(build_catalog(country, [today.year, today.year + 1], today=today), today, keywords)


def main() -> int:
    parser = argparse.ArgumentParser(description="Find next IANSEO competition with club entries")
    parser.add_argument("--output", default="data/next_competition.json")
    parser.add_argument("--keywords", default="seynod,0174246")
    parser.add_argument("--country", default="FRA")
    parser.add_argument("--today", default="")
    parser.add_argument("--catalog", default="data/competition_catalog.json")
    args = parser.parse_args()

    today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(ZoneInfo("Europe/Paris")).date()
    keywords = [k.strip().lower() for k in args.keywords.split(",") if k.strip()]

    # Local-only lookup: the scheduled workflow builds the catalog first.
    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    if catalog.get("country") != args.country:
        parser.error("Le pays du catalogue ne correspond pas au pays demandé")
    payload = next_payload(catalog, today, keywords)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(json.dumps({"output": args.output, "found": payload["found"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
