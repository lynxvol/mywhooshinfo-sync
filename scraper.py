#!/usr/bin/env python3
"""
MyWhooshInfo Data Collector (Routes + Detailed Profiles, World Schedule, Active/Upcoming Missions)

Scrapes public server-rendered pages from https://mywhooshinfo.com/ and exports
clean, coach-ready CSV, JSON, and Markdown datasets for Google Sheets / Gemini Skills.

Usage:
    python scraper.py --mode all        # Full sync: world schedule + missions + all route profiles
    python scraper.py --mode daily      # Fast sync: world schedule + active/upcoming missions only
    python scraper.py --mode routes     # Refresh routes + full gradient/segment profiles
    python scraper.py --mode missions   # Refresh active/upcoming missions only
"""

from __future__ import annotations

import argparse
import csv
import html as html_lib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://mywhooshinfo.com"
USER_AGENT = "Mozilla/5.0 (compatible; MyWhooshCoachSync/1.0; +https://github.com/)"
DEFAULT_TIMEOUT = 25


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    return session


def fetch_html(session: requests.Session, url: str, retries: int = 3, delay: float = 0.2) -> str:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = session.get(url, timeout=DEFAULT_TIMEOUT)
            resp.raise_for_status()
            if delay > 0:
                time.sleep(delay)
            return resp.text
        except Exception as exc:
            last_err = exc
            time.sleep(1.0 * attempt)
    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts: {last_err}")


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def parse_float(val: str | None) -> float | None:
    if not val:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", val.replace(",", ""))
    return float(m.group(0)) if m else None


def parse_dmy_date(text: str) -> date | None:
    m = re.search(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", text.replace("\xa0", " "))
    if not m:
        return None
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return date(year, month, day)
    except ValueError:
        return None


def classify_terrain(elev_per_km: float | None, climb_steep_km: float, climb_mod_km: float) -> str:
    epk = elev_per_km or 0.0
    if epk >= 35.0 or (epk >= 25.0 and climb_steep_km >= 3.0):
        return "HC Climb"
    if epk >= 20.0 or climb_steep_km >= 2.0:
        return "Mountainous"
    if epk >= 12.0 or (climb_mod_km + climb_steep_km) >= 3.0:
        return "Hilly"
    if epk >= 6.0:
        return "Rolling"
    return "Flat"


# ---------------------------------------------------------------------------
# 1. World Schedule
# ---------------------------------------------------------------------------

DAYS_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DAYS_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def scrape_world_schedule(session: requests.Session) -> list[dict[str, Any]]:
    url = f"{BASE_URL}/world-schedule"
    soup = BeautifulSoup(fetch_html(session, url, delay=0.1), "html.parser")
    table = soup.find("table")
    if not table:
        return []

    results: list[dict[str, Any]] = []
    for tr in table.select("tbody tr, tr"):
        tds = tr.find_all("td")
        if len(tds) < 8:
            continue
        link = tds[0].find("a")
        world_name = clean_text(link.get_text(" ", strip=True) if link else tds[0].get_text(" ", strip=True))
        href = link.get("href", "") if link else ""
        world_slug = href.rstrip("/").split("/")[-1] if href else world_name.lower().replace(" ", "-")
        open_today = bool(tds[0].select_one(".ws-live-dot"))

        day_flags: dict[str, str] = {}
        open_days: list[str] = []
        for idx, day_key in enumerate(DAYS_KEYS):
            is_open = bool(tds[idx + 1].select_one(".ws-dot"))
            day_flags[day_key] = "Yes" if is_open else "No"
            if is_open:
                open_days.append(DAYS_SHORT[idx])

        row = {
            "world": world_name,
            "world_slug": world_slug,
            "open_days": ", ".join(open_days) if open_days else "Always / Event-based",
            "open_today": "Yes" if open_today else "No",
            **day_flags,
        }
        results.append(row)
    return results


# ---------------------------------------------------------------------------
# 2. Routes & Detailed Profiles
# ---------------------------------------------------------------------------


def scrape_routes_index(session: requests.Session) -> list[dict[str, Any]]:
    url = f"{BASE_URL}/routes/"
    soup = BeautifulSoup(fetch_html(session, url, delay=0.1), "html.parser")
    tbody = soup.select_one("table tbody")
    if not tbody:
        return []

    routes: list[dict[str, Any]] = []
    for tr in tbody.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue
        route_a = tds[0].find("a")
        world_a = tds[1].find("a")
        route_name = clean_text(route_a.get_text(" ", strip=True) if route_a else tds[0].get_text(" ", strip=True))
        route_href = route_a.get("href", "") if route_a else ""
        world_name = clean_text(world_a.get_text(" ", strip=True) if world_a else tds[1].get_text(" ", strip=True))
        world_href = world_a.get("href", "") if world_a else ""
        if not route_href:
            continue

        dist_km = parse_float(tds[2].get_text(" ", strip=True))
        elev_m = parse_float(tds[3].get_text(" ", strip=True))
        elev_per_km = parse_float(tds[4].get_text(" ", strip=True))
        if elev_per_km is None and dist_km and dist_km > 0 and elev_m is not None:
            elev_per_km = round(elev_m / dist_km, 1)

        routes.append(
            {
                "route_slug": route_href.rstrip("/").split("/")[-1],
                "route_name": route_name,
                "world": world_name,
                "world_slug": world_href.rstrip("/").split("/")[-1] if world_href else "",
                "distance_km": dist_km,
                "elevation_m": int(round(elev_m)) if elev_m is not None else None,
                "elev_m_per_km": elev_per_km,
                "route_url": urljoin(BASE_URL, route_href),
            }
        )
    return routes


def parse_route_detail(html_text: str, base_route: dict[str, Any]) -> dict[str, Any]:
    soup = BeautifulSoup(html_text, "html.parser")
    detail = dict(base_route)

    # Difficulty factor & Strava segment URL
    difficulty: int | None = None
    strava_url = ""
    for li in soup.find_all("li"):
        li_text = clean_text(li.get_text(" ", strip=True))
        if "Difficulty factor:" in li_text:
            m = re.search(r"Difficulty factor:\s*(\d+)", li_text)
            if m:
                difficulty = int(m.group(1))
        a = li.find("a", href=re.compile(r"strava\.com/segments/"))
        if a:
            strava_url = a.get("href", "")

    detail["difficulty_factor"] = difficulty
    detail["strava_segment_url"] = strava_url

    # Elevation & gradient profile from #elevation-chart data-mywhoosh-map-data
    min_grad: float | None = None
    max_grad: float | None = None
    elevation_chart_img = ""
    plot_segments: list[str] = []

    elev_div = soup.find(id="elevation-chart")
    if elev_div:
        png_path = elev_div.get("data-mywhoosh-map-png-url")
        if png_path:
            elevation_chart_img = urljoin(BASE_URL, str(png_path))

        raw_map_data = elev_div.get("data-mywhoosh-map-data")
        if raw_map_data:
            try:
                pts = json.loads(html_lib.unescape(str(raw_map_data)))
                grads = [
                    float(p["gradient"])
                    for p in pts
                    if isinstance(p, dict) and isinstance(p.get("gradient"), (int, float))
                ]
                if grads:
                    min_grad = round(min(grads), 1)
                    max_grad = round(max(grads), 1)
            except Exception:
                pass

        # Plot lines contain climb category icons (hc, cat1..4) and segment summaries
        raw_plot = elev_div.get("data-mywhoosh-map-plot-lines") or elev_div.get("data-mywhoosh-map-plot-bands")
        if raw_plot:
            try:
                pl_items = json.loads(html_lib.unescape(str(raw_plot)))
                cat_by_val: dict[float, str] = {}
                for item in pl_items:
                    if not isinstance(item, dict):
                        continue
                    label_html = (item.get("label") or {}).get("text", "")
                    val = item.get("value")
                    cat_m = re.search(r"/climbs/([a-z0-9_-]+)\.png", label_html, re.I)
                    if cat_m and val is not None:
                        raw_cat = cat_m.group(1).upper()
                        cat_by_val[float(val)] = f"Cat {raw_cat}" if raw_cat.isdigit() else raw_cat
                for item in pl_items:
                    if not isinstance(item, dict):
                        continue
                    label_html = (item.get("label") or {}).get("text", "")
                    if "highcharts-label-background" in label_html:
                        seg_soup = BeautifulSoup(label_html, "html.parser")
                        for sp in seg_soup.select("span.grid-unit-km"):
                            sp.string = f"{clean_text(sp.get_text())}km"
                        for sp in seg_soup.select("span.grid-unit-m"):
                            sp.string = f"{clean_text(sp.get_text())}m"
                        txt = clean_text(seg_soup.get_text(" ", strip=True))
                        txt = re.sub(r"\(\s+([^)]+?)\s+\)", r"(\1)", txt)
                        val = item.get("value")
                        cat_tag = f" [{cat_by_val[float(val)]}]" if val is not None and float(val) in cat_by_val else ""
                        if txt:
                            plot_segments.append(f"{txt}{cat_tag}")
            except Exception:
                pass

    # Gradient distribution per distance from data-highchart-serie
    descent_km = 0.0
    flat_km = 0.0
    false_flat_km = 0.0
    climb_mod_km = 0.0
    climb_steep_km = 0.0
    total_grad_km = 0.0
    climbing_3plus_km = 0.0

    gd_heading = soup.find(id="gradient-distribution")
    gd_div = gd_heading.find_next("div", attrs={"data-highchart-serie": True}) if gd_heading else None
    if gd_div:
        try:
            serie = json.loads(html_lib.unescape(str(gd_div.get("data-highchart-serie"))))
            for pt in serie.get("data", []):
                g = float(pt.get("x", 0))
                dist = float(pt.get("y", 0))
                total_grad_km += dist
                if g < -2:
                    descent_km += dist
                elif g <= 2:
                    flat_km += dist
                elif g < 4:
                    false_flat_km += dist
                elif g < 7:
                    climb_mod_km += dist
                else:
                    climb_steep_km += dist
                if g >= 3:
                    climbing_3plus_km += dist
        except Exception:
            pass

    climbing_pct = round((climbing_3plus_km / total_grad_km) * 100, 1) if total_grad_km > 0 else 0.0

    # Parse Sample Durations & Segments tables
    sample_durations: list[str] = []
    table_segments: list[str] = []
    for tbl in soup.find_all("table"):
        headers = [clean_text(th.get_text(" ", strip=True)).lower() for th in tbl.select("thead th, tr:first-child th")]
        if not headers:
            continue
        if "duration" in headers and any("w/kg" in h for h in headers):
            for tr in tbl.select("tbody tr, tr")[1:]:
                tds = [clean_text(td.get_text(" ", strip=True)) for td in tr.find_all("td")]
                if len(tds) >= 4:
                    sample_durations.append(f"{tds[3]}: {tds[1]} ({tds[2]})")
        elif "start" in headers and "end" in headers and "elevation" in headers:
            for tr in tbl.select("tbody tr, tr")[1:]:
                tds = [clean_text(td.get_text(" ", strip=True)) for td in tr.find_all("td")]
                if len(tds) >= 5:
                    table_segments.append(f"{tds[0]} ({tds[1]}-{tds[2]}km, len {tds[3]}, +{tds[4]}m)")

    segments_summary = " | ".join(plot_segments) if plot_segments else " | ".join(table_segments)

    detail.update(
        {
            "terrain_class": classify_terrain(detail.get("elev_m_per_km"), climb_steep_km, climb_mod_km),
            "min_gradient_pct": min_grad,
            "max_gradient_pct": max_grad,
            "descent_km": round(descent_km, 2),
            "flat_km": round(flat_km, 2),
            "false_flat_km": round(false_flat_km, 2),
            "climb_mod_km": round(climb_mod_km, 2),
            "climb_steep_km": round(climb_steep_km, 2),
            "climbing_pct_of_route": climbing_pct,
            "key_climbs_and_segments": segments_summary,
            "sample_durations": " | ".join(sample_durations[:5]),
            "elevation_chart_url": elevation_chart_img,
        }
    )
    return detail


def scrape_all_routes(
    session: requests.Session,
    world_schedule_map: dict[str, str],
    max_workers: int = 4,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    index_routes = scrape_routes_index(session)
    if limit is not None:
        index_routes = index_routes[:limit]

    print(f"Found {len(index_routes)} routes in /routes/. Fetching detailed profiles...")

    def _worker(route: dict[str, Any]) -> dict[str, Any]:
        worker_session = make_session()
        try:
            html_text = fetch_html(worker_session, route["route_url"], delay=0.15)
            enriched = parse_route_detail(html_text, route)
        except Exception as exc:
            print(f"  [WARN] Could not enrich {route['route_slug']}: {exc}")
            enriched = dict(route)
            enriched.setdefault("terrain_class", classify_terrain(route.get("elev_m_per_km"), 0.0, 0.0))
        # Attach world open days
        ws_key = enriched["world_slug"].lower()
        ws_name_key = enriched["world"].lower()
        enriched["open_days"] = (
            world_schedule_map.get(ws_key)
            or world_schedule_map.get(ws_name_key)
            or "Check World Schedule"
        )
        return enriched

    enriched_routes: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_worker, r): r for r in index_routes}
        done_count = 0
        for fut in as_completed(futures):
            enriched_routes.append(fut.result())
            done_count += 1
            if done_count % 25 == 0 or done_count == len(index_routes):
                print(f"  Processed {done_count}/{len(index_routes)} routes...")

    enriched_routes.sort(key=lambda x: (x.get("world", ""), x.get("route_name", "")))
    return enriched_routes


# ---------------------------------------------------------------------------
# 3. Active & Upcoming Missions
# ---------------------------------------------------------------------------


def scrape_missions(
    session: requests.Session,
    tz_offset_hours: float = 8.0,
    include_expired: bool = False,
) -> list[dict[str, Any]]:
    index_url = f"{BASE_URL}/events/missions"
    soup = BeautifulSoup(fetch_html(session, index_url, delay=0.15), "html.parser")

    mission_links: list[str] = []
    seen: set[str] = set()
    for a in soup.select("a[href*='/events/mission/']"):
        href = a.get("href", "")
        if href and href not in seen:
            seen.add(href)
            mission_links.append(urljoin(BASE_URL, href))

    today = datetime.now(timezone(timedelta(hours=tz_offset_hours))).date()
    target_tz = timezone(timedelta(hours=tz_offset_hours))
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    missions: list[dict[str, Any]] = []
    for m_url in mission_links:
        slug = m_url.rstrip("/").split("/")[-1]
        html_text = fetch_html(session, m_url, delay=0.15)
        m_soup = BeautifulSoup(html_text, "html.parser")

        h1 = m_soup.find("h1")
        title = clean_text(h1.get_text(" ", strip=True)) if h1 else slug

        from_date: date | None = None
        end_date: date | None = None
        is_marked_over = False
        for badge in m_soup.select("span.badge"):
            b_txt = clean_text(badge.get_text(" ", strip=True))
            if b_txt.startswith("From:"):
                from_date = parse_dmy_date(b_txt)
            elif b_txt.startswith("Ends:"):
                end_date = parse_dmy_date(b_txt)
            elif "already over" in b_txt.lower():
                is_marked_over = True

        # Determine status
        if is_marked_over or (end_date is not None and end_date < today):
            status = "Expired"
            if not include_expired:
                continue
        elif from_date is not None and from_date > today:
            status = "Upcoming"
        else:
            days_left_tmp = (end_date - today).days if end_date else 999
            status = "Ending Soon" if days_left_tmp <= 7 else "Active"

        days_remaining = (end_date - today).days if end_date else None
        starts_in_days = max(0, (from_date - today).days) if from_date else 0

        # Narrative summary & rewards
        article = m_soup.select_one(".article-container")
        summary_parts: list[str] = []
        rewards_parts: list[str] = []
        linked_routes: list[str] = []

        def _add_reward(item: str) -> None:
            cand = clean_text(item).strip(" .;:")
            if not cand:
                return
            low = cand.lower()
            for existing in rewards_parts:
                if low == existing.lower() or low in existing.lower():
                    return
            rewards_parts.append(cand)

        if article:
            for p in article.find_all("p"):
                ptxt = clean_text(p.get_text(" ", strip=True))
                if not ptxt:
                    continue
                if ptxt.lower().startswith(("unlock:", "unlocks:", "reward:", "rewards:")):
                    rest = re.sub(r"^(?:unlocks?|rewards?):\s*", "", ptxt, flags=re.I).strip()
                    if rest:
                        _add_reward(rest)
                    # Check if a <ul> list of unlocks immediately follows this paragraph
                    nxt = p.find_next_sibling()
                    if nxt and nxt.name == "ul":
                        for li in nxt.find_all("li"):
                            _add_reward(li.get_text(" ", strip=True))
                else:
                    summary_parts.append(ptxt)
            for a in article.select("a[href*='/routes/route/']"):
                r_txt = clean_text(a.get_text(" ", strip=True))
                if r_txt and r_txt not in linked_routes:
                    linked_routes.append(r_txt)

        # Challenges / Stages list
        challenges: list[str] = []
        ch_heading = m_soup.find("h2", string=re.compile(r"Challenges", re.I))
        if ch_heading:
            ul = ch_heading.find_next("ul")
            if ul:
                for li in ul.find_all("li"):
                    li_txt = clean_text(li.get_text(" ", strip=True))
                    if li_txt:
                        challenges.append(li_txt)
                    for a in li.select("a[href*='/routes/route/']"):
                        r_txt = clean_text(a.get_text(" ", strip=True))
                        if r_txt and r_txt not in linked_routes:
                            linked_routes.append(r_txt)
                    # Extract inline "unlocks ..." reward text
                    m_rew = re.search(r"unlocks?\s+(?:the\s+)?(.+)$", li_txt, re.I)
                    if m_rew:
                        _add_reward(m_rew.group(1))

        # Upcoming event timeslots
        upcoming_slots: list[str] = []
        ev_routes: list[str] = []
        ev_heading = m_soup.find("h2", string=re.compile(r"Upcoming events", re.I))
        if ev_heading:
            ev_table = ev_heading.find_next("table")
            if ev_table:
                for tr in ev_table.find_all("tr"):
                    tds = tr.find_all("td")
                    if len(tds) < 3:
                        continue
                    dt_span = tds[0].find(attrs={"data-iso-datetime": True})
                    ev_name = clean_text(tds[1].get_text(" ", strip=True))
                    ev_route = clean_text(tds[2].get_text(" ", strip=True))
                    if ev_route and ev_route not in ev_routes:
                        ev_routes.append(ev_route)
                    slot_time_str = clean_text(tds[0].get_text(" ", strip=True))
                    if dt_span:
                        try:
                            dt = datetime.fromisoformat(dt_span["data-iso-datetime"])
                            local_dt = dt.astimezone(target_tz)
                            tz_label = f"UTC{tz_offset_hours:+g}"
                            slot_time_str = f"{local_dt.strftime('%Y-%m-%d %H:%M')} ({tz_label})"
                        except Exception:
                            pass
                    upcoming_slots.append(f"{slot_time_str} - {ev_name} [{ev_route}]")

        if not linked_routes and ev_routes:
            linked_routes = ev_routes

        missions.append(
            {
                "mission_slug": slug,
                "mission_name": title,
                "status": status,
                "from_date": from_date.isoformat() if from_date else "",
                "end_date": end_date.isoformat() if end_date else "",
                "days_remaining": days_remaining,
                "starts_in_days": starts_in_days,
                "stage_count": len(challenges),
                "rewards": "; ".join(rewards_parts),
                "linked_routes": "; ".join(linked_routes),
                "challenges_detail": " | ".join(challenges),
                "upcoming_events_count": len(upcoming_slots),
                "next_event_slots": " | ".join(upcoming_slots[:5]),
                "summary": " ".join(summary_parts)[:400],
                "mission_url": m_url,
                "last_synced_utc": now_iso,
            }
        )

    # Sort: Active / Ending Soon first (soonest end date), then Upcoming (soonest start date)
    status_order = {"Ending Soon": 0, "Active": 1, "Upcoming": 2, "Expired": 3}
    missions.sort(key=lambda m: (status_order.get(m["status"], 9), m.get("end_date") or "9999-12-31"))
    return missions


# ---------------------------------------------------------------------------
# Writers & Coach Markdown Brief
# ---------------------------------------------------------------------------


def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fieldnames})


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def write_coach_brief(
    path: Path,
    missions: list[dict[str, Any]],
    world_schedule: list[dict[str, Any]],
    routes: list[dict[str, Any]],
) -> None:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# MyWhooshInfo Coach Data Brief",
        f"_Last synced: {now_str} | Source: https://mywhooshinfo.com/_",
        "",
        "## 1. Active & Upcoming Missions",
        "",
    ]
    if not missions:
        lines.append("_No active or upcoming missions found._")
    else:
        for m in missions:
            lines.append(f"### {m['mission_name']} ({m['status']})")
            lines.append(
                f"- **Window:** {m['from_date']} to {m['end_date']} "
                f"(Days left: {m['days_remaining']} | Starts in: {m['starts_in_days']}d)"
            )
            if m["rewards"]:
                lines.append(f"- **Rewards:** {m['rewards']}")
            if m["linked_routes"]:
                lines.append(f"- **Routes:** {m['linked_routes']}")
            if m["challenges_detail"]:
                lines.append(f"- **Stages / Challenges:** {m['challenges_detail']}")
            if m["next_event_slots"]:
                lines.append(f"- **Next Scheduled Slots:** {m['next_event_slots']}")
            lines.append(f"- **Details:** {m['mission_url']}")
            lines.append("")

    lines.extend(["## 2. Weekly World Schedule", "", "| World | Open Days |", "| :--- | :--- |"])
    for w in world_schedule:
        lines.append(f"| {w['world']} | {w['open_days']} |")

    lines.extend(
        [
            "",
            f"## 3. Routes Summary ({len(routes)} Free-Ride Routes)",
            "",
            "Full route profiles (gradient distribution, climb categories, and sample W/kg durations) "
            "are stored in `routes.csv` / the `MW_Routes` sheet tab.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


WORLD_FIELDS = ["world", "world_slug", "open_days", "open_today", "mon", "tue", "wed", "thu", "fri", "sat", "sun"]

ROUTE_FIELDS = [
    "route_name",
    "world",
    "distance_km",
    "elevation_m",
    "elev_m_per_km",
    "difficulty_factor",
    "terrain_class",
    "open_days",
    "min_gradient_pct",
    "max_gradient_pct",
    "descent_km",
    "flat_km",
    "false_flat_km",
    "climb_mod_km",
    "climb_steep_km",
    "climbing_pct_of_route",
    "key_climbs_and_segments",
    "sample_durations",
    "strava_segment_url",
    "route_url",
    "elevation_chart_url",
]

MISSION_FIELDS = [
    "mission_slug",
    "mission_name",
    "status",
    "from_date",
    "end_date",
    "days_remaining",
    "starts_in_days",
    "stage_count",
    "rewards",
    "linked_routes",
    "challenges_detail",
    "upcoming_events_count",
    "next_event_slots",
    "summary",
    "mission_url",
    "last_synced_utc",
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync MyWhooshInfo routes, world schedule, and missions.")
    parser.add_argument("--mode", choices=["all", "daily", "routes", "missions"], default="all")
    parser.add_argument("--out-dir", type=Path, default=Path("data"))
    parser.add_argument("--tz-offset", type=float, default=8.0, help="Timezone offset in hours (default: +8 MYT)")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent route profile workers (keep modest: 2-4)")
    parser.add_argument("--route-limit", type=int, default=None, help="Optional limit for quick testing")
    args = parser.parse_args()

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    session = make_session()

    # Always refresh world schedule (1 fast request)
    print("[1/3] Fetching world schedule...")
    world_schedule = scrape_world_schedule(session)
    write_csv(out_dir / "world_schedule.csv", world_schedule, WORLD_FIELDS)
    write_json(out_dir / "world_schedule.json", world_schedule)
    print(f"  Saved {len(world_schedule)} worlds.")

    ws_map: dict[str, str] = {}
    for w in world_schedule:
        ws_map[w["world_slug"].lower()] = w["open_days"]
        ws_map[w["world"].lower()] = w["open_days"]

    # Missions
    missions_path = out_dir / "missions.json"
    if args.mode in ("all", "daily", "missions"):
        print("[2/3] Fetching active & upcoming missions...")
        missions = scrape_missions(session, tz_offset_hours=args.tz_offset, include_expired=False)
        write_csv(out_dir / "missions.csv", missions, MISSION_FIELDS)
        write_json(missions_path, missions)
        print(f"  Saved {len(missions)} active/upcoming missions.")
    else:
        missions = json.loads(missions_path.read_text(encoding="utf-8")) if missions_path.exists() else []

    # Routes
    routes_path = out_dir / "routes.json"
    if args.mode in ("all", "routes"):
        print("[3/3] Fetching routes and detailed elevation/gradient profiles...")
        routes = scrape_all_routes(session, ws_map, max_workers=args.workers, limit=args.route_limit)
        write_csv(out_dir / "routes.csv", routes, ROUTE_FIELDS)
        write_json(routes_path, routes)
        print(f"  Saved {len(routes)} enriched routes.")
    else:
        routes = json.loads(routes_path.read_text(encoding="utf-8")) if routes_path.exists() else []
        # Update open_days in cached routes if schedule changed
        if routes and ws_map:
            for r in routes:
                r["open_days"] = ws_map.get(r.get("world_slug", "").lower()) or ws_map.get(r.get("world", "").lower()) or r.get("open_days", "")
            write_csv(out_dir / "routes.csv", routes, ROUTE_FIELDS)
            write_json(routes_path, routes)

    # Generate concise Markdown brief
    write_coach_brief(out_dir / "mywhoosh_coach_brief.md", missions, world_schedule, routes)
    print("Done! Outputs written to:", out_dir.resolve())


if __name__ == "__main__":
    main()
