#!/usr/bin/env python3
import argparse
import datetime as dt
import json
import re
from typing import Dict, List
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.error import HTTPError

from find_next_competition import (
    list_tournaments, fetch_text, extract_ena_url, extract_ic_url, extract_club_entries,
    next_payload,
)
from ianseo_entries import has_entry_table


def now_utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def cached_entries(item, previous):
    """Retain the last usable entries, their URLs and their actual read date."""
    if not previous or not previous.get("entries"):
        return
    item.update({
        "entries": previous["entries"],
        "entries_count": len(previous["entries"]),
        "stale": True,
        "checked_at_utc": previous.get("checked_at_utc"),
    })
    for key in ("ena_url", "ic_url", "ic_published", "last_success_at_utc"):
        if key in previous:
            item[key] = previous[key]


def build_catalog(country: str, years: List[int], include_entries: bool = True, previous=None, today=None) -> Dict[str, object]:
    today = today or dt.datetime.now(ZoneInfo("Europe/Paris")).date()
    tournaments = {}
    errors = []
    old = {str(t["to_id"]): t for t in (previous or {}).get("tournaments", [])} if (previous or {}).get("country") == country else {}
    for year in years:
        previous_year = [t for t in old.values() if str(t.get("year")) == str(year) and t.get("end_date", "") >= today.isoformat()]
        try:
            listed = list_tournaments(year, country)
            # An unexpectedly empty listing must not silently erase the last
            # known upcoming competitions (including a changed IANSEO layout).
            if not listed and previous_year:
                raise ValueError("Calendrier IANSEO vide ; dernier calendrier conservé")
        except Exception as exc:
            errors.append({"year": year, "message": str(exc)})
            for t in previous_year:
                tournaments[str(t["to_id"])] = {**t, "stale": True, "listing_stale": True}
            continue

        for t in listed:
            if dt.date.fromisoformat(t["end_date"]) < today:
                continue
            tid = str(t["to_id"])
            details_url = t.get("details_url", f"https://www.ianseo.net/Details.php?toId={tid}")
            item = {
                "to_id": tid, "country": country, "year": str(year),
                "name": t.get("name", ""), "organizer": t.get("organizer", ""),
                "date_text": t.get("date_text", ""), "end_date": t["end_date"],
                "details_url": details_url,
                "ena_url": f"https://www.ianseo.net/TourData/{year}/{tid}/ENA.php",
                "ic_url": f"https://www.ianseo.net/TourData/{year}/{tid}/IC.php",
                "ic_published": False, "entries_status": "not_checked",
                "entries_count": 0, "entries": [],
            }
            previous_item = old.get(tid)
            if include_entries:
                try:
                    details_html = fetch_text(details_url)
                    if not re.search(r"<(?:html|table|a|div)\b", details_html, re.I):
                        raise ValueError("Fiche IANSEO non reconnue")
                    linked_ena = extract_ena_url(details_html, tid)
                    linked_ic = extract_ic_url(details_html, tid)
                    item["ena_url"] = linked_ena or item["ena_url"]
                    item["ic_url"] = linked_ic or item["ic_url"]
                    item["ic_published"] = bool(linked_ic)
                    try:
                        ena_html = fetch_text(item["ena_url"])
                    except HTTPError as exc:
                        # IANSEO often has no ENA link yet. A guessed path
                        # returning 404 is expected, not a server outage.
                        if exc.code != 404 or linked_ena or (previous_item or {}).get("entries"):
                            raise
                        ena_html = None
                    entries = extract_club_entries(ena_html, []) if ena_html is not None else []
                    if not entries:
                        if (previous_item or {}).get("entries"):
                            raise ValueError("Liste d'inscrits vide ; dernière liste conservée")
                        if linked_ena and not has_entry_table(ena_html or ""):
                            raise ValueError("Page ENA publiée mais tableau d'inscrits non reconnu")
                    item.update({
                        "entries": entries, "entries_count": len(entries),
                        "entries_status": "published" if entries else "not_published",
                        "checked_at_utc": now_utc(),
                    })
                except Exception as exc:
                    item.update({"entries_status": "error", "error": str(exc)})
                    cached_entries(item, previous_item)
                    errors.append({"to_id": tid, "message": str(exc)})
            else:
                cached_entries(item, previous_item)
            tournaments[tid] = item

    ordered = sorted(tournaments.values(), key=lambda t: (t["end_date"], str(t["to_id"])))
    return {
        "generated_at_utc": now_utc(), "country": country, "years": years,
        "today": today.isoformat(), "count": len(ordered), "errors": errors,
        "coverage_status": "partial" if errors or not include_entries else "published_entries_only",
        "entries_tournaments": sum(bool(t["entries"]) for t in ordered),
        "tournaments": ordered,
    }


def write_json(path, payload):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def refresh_discovery(country, years, today, keywords, catalog_path, next_path, include_entries=True):
    path = Path(catalog_path)
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    catalog = build_catalog(country, years, include_entries, previous, today)
    result = next_payload(catalog, today, keywords)
    write_json(catalog_path, catalog)
    if next_path:
        write_json(next_path, result)
    return catalog, result


def main() -> int:
    parser = argparse.ArgumentParser(description="Build upcoming IANSEO competition catalog and next competition from one scan")
    parser.add_argument("--country", default="FRA")
    parser.add_argument("--output", default="data/competition_catalog.json")
    parser.add_argument("--next-output", default="data/next_competition.json")
    parser.add_argument("--keywords", default="seynod,0174246")
    parser.add_argument("--years", default="")
    parser.add_argument("--without-entries", action="store_true")
    args = parser.parse_args()
    today = dt.datetime.now(ZoneInfo("Europe/Paris")).date()
    years = [int(y.strip()) for y in args.years.split(",") if y.strip()] if args.years else [today.year, today.year + 1]
    keywords = [k.strip().lower() for k in args.keywords.split(",") if k.strip()]
    catalog, result = refresh_discovery(args.country, years, today, keywords, args.output, args.next_output, not args.without_entries)
    print(json.dumps({"output": args.output, "count": catalog["count"], "found": result["found"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
