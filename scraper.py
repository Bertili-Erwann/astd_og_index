#!/usr/bin/env python3
"""
Scraper for All Star Tower Defense (OG) Fandom Wiki.
Uses the MediaWiki API (https://allstartd.fandom.com/api.php) to discover units,
fetch their wikitext/categories/images, reconstruct evolution lineages, and
output a clean data/units.json file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.parse
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

API_URL = "https://allstartd.fandom.com/api.php"
WIKI_BASE = "https://allstartd.fandom.com/wiki/"
USER_AGENT = "ASTD-OG-Index-Scraper/1.0 (+personal checklist project)"

HUB_PAGES: list[tuple[str, str | None]] = [
    ("New Units", None),
    ("3 Star Units", "3★"),
    ("4 Star Units", "4★"),
    ("5 Star Units", "5★"),
    ("6 Star Units", "6★"),
    ("7 Star Units", "7★"),
    ("Retired Units", None),
    ("Event Units", None),
    ("Star Pass Units", None),
    ("Capsules", None),
    ("Dungeons", None),
]

STAR_CATEGORIES = [
    ("Category:3-star characters", "3★"),
    ("Category:4-star characters", "4★"),
    ("Category:5-star characters", "5★"),
    ("Category:6-star characters", "6★"),
    ("Category:7-star characters", "7★"),
]

RARITY_ORDER = {"3★": 3, "4★": 4, "5★": 5, "6★": 6, "7★": 7, "?": 99}


def slugify(name: str) -> str:
    """Convert a unit name into a deterministic URL-safe slug."""
    s = name.lower().strip()
    s = s.replace("&", " and ").replace("+", " plus ")
    s = re.sub(r"['’`\"“”]", "", s)
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = s.strip("-")
    return s or "unit"


def normalize_title(title: str) -> str:
    """Normalize a MediaWiki page title for matching."""
    t = title.strip().replace("_", " ")
    t = re.sub(r"\s+", " ", t)
    if t:
        t = t[0].upper() + t[1:]
    return t


def clean_fandom_image_url(url: str | None) -> str:
    """Strip Fandom resize/smart/cache-buster parameters while keeping /revision/latest."""
    if not url:
        return ""
    u = url.strip()
    if u.startswith("//"):
        u = "https:" + u
    parsed = urllib.parse.urlsplit(u)
    path = parsed.path
    # Strip /revision/latest/scale-to-width-down/123 or /revision/latest/smart/...
    rev_match = re.search(r"/revision/latest\b", path)
    if rev_match:
        path = path[: rev_match.end()]
    cleaned = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    return cleaned


def wiki_url_for(title: str) -> str:
    return WIKI_BASE + urllib.parse.quote(title.replace(" ", "_"), safe=":/()'-_,!.")


class WikiClient:
    """Polite MediaWiki API client with disk cache and retries."""

    def __init__(self, cache_dir: Path, delay: float = 0.2, refresh: bool = False) -> None:
        self.cache_dir = cache_dir
        self.delay = delay
        self.refresh = refresh
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self._last_req = 0.0

    def _cache_path(self, params: dict[str, Any]) -> Path:
        key = json.dumps(params, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        action = params.get("action", "req")
        return self.cache_dir / f"{action}_{digest}.json"

    def request(self, params: dict[str, Any]) -> dict[str, Any]:
        full_params = {"format": "json", **params}
        cpath = self._cache_path(full_params)
        if not self.refresh and cpath.exists():
            try:
                return json.loads(cpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass

        last_err: Exception | None = None
        for attempt in range(4):
            elapsed = time.monotonic() - self._last_req
            if elapsed < self.delay:
                time.sleep(self.delay - elapsed)
            try:
                resp = self.session.get(API_URL, params=full_params, timeout=25)
                self._last_req = time.monotonic()
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                cpath.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                return data
            except (requests.RequestException, ValueError) as exc:
                last_err = exc
                time.sleep(1.2 * (attempt + 1))

        raise RuntimeError(f"MediaWiki API request failed after retries: {last_err}")

    def parse_wikitext(self, page: str) -> tuple[str, str]:
        data = self.request(
            {
                "action": "parse",
                "page": page,
                "prop": "wikitext",
                "redirects": 1,
            }
        )
        if "parse" not in data:
            return page, ""
        p = data["parse"]
        return p.get("title", page), p.get("wikitext", {}).get("*", "")

    def get_category_members(self, category: str) -> list[str]:
        titles: list[str] = []
        cmcontinue: str | None = None
        while True:
            params: dict[str, Any] = {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": category,
                "cmnamespace": 0,
                "cmlimit": "max",
            }
            if cmcontinue:
                params["cmcontinue"] = cmcontinue
            data = self.request(params)
            members = data.get("query", {}).get("categorymembers", [])
            for m in members:
                if "title" in m:
                    titles.append(m["title"])
            cmcontinue = data.get("continue", {}).get("cmcontinue")
            if not cmcontinue:
                break
        return titles

    def batch_query_pages(self, titles: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        """
        Fetch revisions, categories, and pageimages in batches of 40 titles.
        Returns (pages_by_title, redirect_map_normalized_to_canonical).
        """
        pages: dict[str, dict[str, Any]] = {}
        redirects: dict[str, str] = {}
        batch_size = 40

        for i in range(0, len(titles), batch_size):
            batch = titles[i : i + batch_size]
            data = self.request(
                {
                    "action": "query",
                    "titles": "|".join(batch),
                    "prop": "revisions|categories|pageimages",
                    "rvprop": "content",
                    "rvslots": "main",
                    "cllimit": "max",
                    "piprop": "original",
                    "redirects": 1,
                }
            )
            q = data.get("query", {})
            for n in q.get("normalized", []):
                redirects[normalize_title(n["from"])] = n["to"]
            for r in q.get("redirects", []):
                redirects[normalize_title(r["from"])] = r["to"]

            for pid, page_obj in q.get("pages", {}).items():
                if int(pid) < 0 or page_obj.get("missing") is not None:
                    continue
                title = page_obj.get("title", "")
                if title:
                    pages[title] = page_obj

        return pages, redirects

    def batch_image_info(self, filenames: list[str]) -> dict[str, str]:
        """Resolve File:<name> titles to direct image URLs in batches."""
        result: dict[str, str] = {}
        unique_files = sorted(set(f for f in filenames if f))
        batch_size = 40
        for i in range(0, len(unique_files), batch_size):
            batch = [f if f.startswith("File:") else f"File:{f}" for f in unique_files[i : i + batch_size]]
            data = self.request(
                {
                    "action": "query",
                    "titles": "|".join(batch),
                    "prop": "imageinfo",
                    "iiprop": "url",
                }
            )
            q = data.get("query", {})
            norm_map = {n["from"]: n["to"] for n in q.get("normalized", [])}
            url_by_title: dict[str, str] = {}
            for pid, p in q.get("pages", {}).items():
                if int(pid) < 0:
                    continue
                ii = p.get("imageinfo", [])
                if ii and ii[0].get("url"):
                    url_by_title[p["title"]] = clean_fandom_image_url(ii[0]["url"])

            for raw_title in batch:
                resolved = norm_map.get(raw_title, raw_title)
                if resolved in url_by_title:
                    short = raw_title.removeprefix("File:")
                    result[short] = url_by_title[resolved]
                    result[resolved.removeprefix("File:")] = url_by_title[resolved]
        return result


def strip_html_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)


def extract_characterboxes(wikitext: str) -> list[tuple[str, str | None]]:
    """
    Parse {{Characterbox...}} templates from a hub page.
    Skips shiny boxes and obvious non-unit boxes.
    Returns list of (unit_title, fallback_rarity_or_none).
    """
    clean_wt = strip_html_comments(wikitext)
    results: list[tuple[str, str | None]] = []

    # Match {{Characterbox...}} without nested {{ }} inside
    pattern = re.compile(r"\{\{(Characterbox[^|}\n]*)\|([^{}]+)\}\}", re.IGNORECASE)
    for m in pattern.finditer(clean_wt):
        tpl_name = m.group(1).strip()
        tpl_lower = tpl_name.lower()
        if "container" in tpl_lower or "shiny" in tpl_lower or "header" in tpl_lower:
            continue

        body = m.group(2)
        parts = [p.strip() for p in body.split("|")]
        params: dict[str, str] = {}
        positional: list[str] = []
        for p in parts:
            if "=" in p:
                k, v = p.split("=", 1)
                params[k.strip().lower()] = v.strip()
            elif p:
                positional.append(p)

        # Determine unit page title
        title = params.get("articlename") or params.get("name") or (positional[0] if positional else "")
        title = re.sub(r"\[\[([^|\]]+)\|?[^\]]*\]\]", r"\1", title).strip()
        if not title:
            continue

        # Determine fallback rarity from template name or Rarity param
        rarity: str | None = None
        tpl_star = re.search(r"characterbox([3-7])", tpl_lower)
        if tpl_star:
            rarity = f"{tpl_star.group(1)}★"
        elif params.get("rarity", "").isdigit() and params["rarity"] in {"3", "4", "5", "6", "7"}:
            rarity = f"{params['rarity']}★"

        results.append((title, rarity))
    return results


def strip_wikitext_markup(text: str, unit_name: str) -> str:
    """Convert MediaWiki markup into clean, readable plain text."""
    t = strip_html_comments(text)
    t = t.replace("{{PAGENAME}}", unit_name)
    # Remove ref tags and HTML tags
    t = re.sub(r"<ref[^>]*>.*?</ref>", "", t, flags=re.DOTALL | re.IGNORECASE)
    t = re.sub(r"<[^>]+>", " ", t)
    # Replace wiki links [[target|label]] -> label, [[target]] -> target
    t = re.sub(r"\[\[[^|\]]+\|([^\]]+)\]\]", r"\1", t)
    t = re.sub(r"\[\[([^\]]+)\]\]", r"\1", t)
    # Replace external links [https://... label] -> label
    t = re.sub(r"\[https?://\S+\s+([^\]]+)\]", r"\1", t)
    t = re.sub(r"\[https?://\S+\]", "", t)
    # Remove templates {{...}} iteratively
    for _ in range(4):
        new_t = re.sub(r"\{\{[^{}]*\}\}", "", t)
        if new_t == t:
            break
        t = new_t
    # Remove bold/italic quotes
    t = re.sub(r"'{2,}", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def extract_overview_section(wikitext: str) -> str:
    """Return the raw wikitext of the ==Overview== section (or intro before Tower_Infobox)."""
    m = re.search(r"==\s*'{0,3}Overview'{0,3}\s*==(.*?)(?=\n==[^=]|$)", wikitext, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1)
    # Fallback: text before {{Tower_Infobox
    idx = wikitext.lower().find("{{tower_infobox")
    return wikitext[:idx] if idx > 0 else wikitext[:1500]


def extract_obtention(wikitext: str, unit_name: str, hub_sources: set[str], categories: list[str]) -> str:
    """Extract a concise obtention summary (<= 200 chars)."""
    overview_raw = extract_overview_section(wikitext)
    # Remove collapsible evolution tables before extracting prose
    overview_no_table = re.sub(r"\{\|.*?\|\}", " ", overview_raw, flags=re.DOTALL)
    overview_no_table = re.sub(r"<span[^>]*>Show/Hide Evolution</span>", " ", overview_no_table, flags=re.IGNORECASE)
    plain = strip_wikitext_markup(overview_no_table, unit_name)

    sentences = re.split(r"(?<=[.!?])\s+", plain)
    keywords = (
        "obtain",
        "summon",
        "banner",
        "evolv",
        "evolve",
        "star pass",
        "starpass",
        "capsule",
        "event",
        "code",
        "raid",
        "story",
        "dungeon",
        "shop",
        "reward",
        "trade",
        "retired",
        "unobtainable",
        "available",
        "quest",
        "trial",
        "challenge",
        "gauntlet",
        "leaderboard",
        "pvp",
        "legacy",
        "gift",
    )
    selected: list[str] = []
    for s in sentences:
        sl = s.lower()
        if any(k in sl for k in keywords):
            # Skip pure shiny/trivia sentences if we already have obtention info
            if "shiny version" in sl and selected:
                continue
            selected.append(s.strip())
        if sum(len(x) for x in selected) >= 150:
            break

    summary = " ".join(selected).strip()
    if not summary and len(sentences) > 1:
        summary = sentences[1].strip()
    elif not summary and sentences:
        summary = sentences[0].strip()

    if not summary:
        if "Retired Units" in hub_sources or any("retired" in c.lower() for c in categories):
            summary = "Retired (plus disponible directement)."
        elif "Star Pass Units" in hub_sources:
            summary = "Star Pass."
        elif "Event Units" in hub_sources:
            summary = "Événement / Code."
        elif "Capsules" in hub_sources:
            summary = "Capsule."
        else:
            summary = "Voir la page Wiki pour les détails d'obtention."

    if len(summary) > 200:
        summary = summary[:197].rsplit(" ", 1)[0].rstrip(",;:") + "..."
    return summary


def determine_rarity(categories: list[str], hub_rarity: str | None, wikitext: str) -> str:
    for c in categories:
        m = re.search(r"Category:([3-7])-star characters", c, flags=re.IGNORECASE)
        if m:
            return f"{m.group(1)}★"
    if hub_rarity in {"3★", "4★", "5★", "6★", "7★"}:
        return hub_rarity
    m = re.search(r"\b([3-7])[- ]star\b", wikitext[:1200], flags=re.IGNORECASE)
    if m:
        return f"{m.group(1)}★"
    return "?"


def determine_category(hub_sources: set[str], categories: list[str], obtention: str, wikitext: str) -> str:
    """Classify unit into 'available' or 'exclusive'."""
    cats_lower = [c.lower() for c in categories]
    overview_lower = strip_wikitext_markup(extract_overview_section(wikitext), "").lower()
    obt_lower = obtention.lower()

    is_retired = (
        "Retired Units" in hub_sources
        or any("retired" in c for c in cats_lower)
        or "no longer obtainable" in overview_lower
        or "is retired" in overview_lower
        or "was retired" in overview_lower
        or "unobtainable" in overview_lower
    )
    if is_retired:
        return "exclusive"

    is_exclusive_hub = bool(hub_sources & {"Event Units", "Star Pass Units", "Capsules", "Dungeons"})
    is_exclusive_cat = any(
        any(k in c for k in ("event", "star pass", "capsule", "dungeon"))
        for c in cats_lower
    )

    # Units in Legacy Shop, Hero Summon, Story, Raid, or Banner remain obtainable
    still_farmable_markers = (
        "hero summon",
        "legacy shop",
        "legacy token",
        "story mode",
        "raid",
        "gold summon",
        "z-banner",
        "banner",
        "currently obtainable",
        "evolving",
        "evolved from",
    )
    has_farmable_marker = any(m in overview_lower or m in obt_lower for m in still_farmable_markers)
    # Note: "currently obtainable from the legacy shop" overrides past Star Pass / Event origin
    if is_exclusive_hub or is_exclusive_cat:
        if "legacy shop" in overview_lower or "hero summon" in overview_lower or "story mode" in overview_lower:
            return "available"
        return "exclusive"

    if not has_farmable_marker and any(k in overview_lower for k in ("code", "limited time", "exclusive", "star pass", "capsule")):
        return "exclusive"

    return "available"


def extract_infobox_image(wikitext: str, unit_name: str) -> str | None:
    m = re.search(r"\|\s*image1\s*=\s*([^\n|}]+)", wikitext, flags=re.IGNORECASE)
    if not m:
        return None
    val = m.group(1).strip().replace("{{PAGENAME}}", unit_name)
    val = re.sub(r"^\[\[File:", "", val, flags=re.IGNORECASE)
    val = re.sub(r"\|.*$", "", val).rstrip("]")
    return val.strip() or None


def is_valid_unit_page(title: str, wikitext: str, categories: list[str]) -> bool:
    """Filter out evolution materials (1-2 star), secondary/gold fodder, items, and non-unit articles."""
    if not wikitext:
        return False
    cats_lower = [c.lower() for c in categories]
    # Skip 1-star, 2-star, secondary/gold fodder, and items/eggs
    excluded_cats = {
        "category:1-star characters",
        "category:2-star characters",
        "category:secondary characters",
        "category:item",
        "category:items",
        "category:food units",
    }
    if any(c in excluded_cats for c in cats_lower):
        return False

    has_star_cat = any(re.search(r"category:[3-7]-star characters", c) for c in cats_lower)
    wt_lower = wikitext.lower()
    has_infobox = "{{tower_infobox" in wt_lower
    if not has_star_cat and not has_infobox:
        return False

    # Exclude item pages that borrow Tower_Infobox without deployment_cost / star category
    if not has_star_cat and "deployment_cost" not in wt_lower:
        return False

    # Exclude 1-star / 2-star if infobox exists without star category
    if not has_star_cat:
        m = re.search(r"\b([1-7])[- ]star\b", wikitext[:800], flags=re.IGNORECASE)
        if m and m.group(1) in ("1", "2"):
            return False

    return True


def parse_evolution_links(wikitext: str, unit_name: str) -> tuple[set[str], set[str]]:
    """
    Extract raw linked wiki page titles for (pre_evolutions, post_evolutions)
    from overview prose and collapsible evolution tables.
    """
    pre_titles: set[str] = set()
    post_titles: set[str] = set()

    overview = extract_overview_section(wikitext)
    norm_self = normalize_title(unit_name)

    # 1. Overview prose links (highest precision)
    prose = re.sub(r"\{\|.*?\|\}", " ", overview, flags=re.DOTALL)
    prose = prose.replace("{{PAGENAME}}", f"[[{unit_name}]]")

    # "... evolved from [[X]]" / "... evolving [[X]]" / "... evolution via [[X]]"
    for pat in (
        r"(?:evolved\s+from|by\s+evolving|evolving|evolution\s+via|evolves\s+from)\s+\[\[([^|\]]+)(?:\|[^\]]+)?\]\]",
        r"\[\[([^|\]]+)(?:\|[^\]]+)?\]\]\s+(?:and[^.]{0,80})?can\s+evolve\s+into\s+\[\[" + re.escape(unit_name) + r"\]\]",
    ):
        for m in re.finditer(pat, prose, flags=re.IGNORECASE):
            cand = m.group(1).strip()
            if normalize_title(cand) != norm_self:
                pre_titles.add(cand)

    # "... evolve(s) (even further beyond )?into [[Y]]"
    for m in re.finditer(
        r"(?:can\s+(?:also\s+)?|who\s+|to\s+)?evolv(?:e|es|ing)(?:\s+even)?(?:\s+further(?:\s+beyond)?)?\s+into\s+\[\[([^|\]]+)(?:\|[^\]]+)?\]\]",
        prose,
        flags=re.IGNORECASE,
    ):
        cand = m.group(1).strip()
        if normalize_title(cand) != norm_self:
            post_titles.add(cand)

    # 2. Collapsible evolution tables: Required units -> Result
    # Only use the primary (first) Required unit if prose didn't already give pre-evolutions,
    # or to discover post-evolutions when this unit is the primary base unit.
    table_pattern = re.compile(r"\{\|.*?\|\}", flags=re.DOTALL)
    for tbl in table_pattern.finditer(overview):
        t_text = tbl.group(0).replace("{{PAGENAME}}", unit_name)
        req_match = re.search(r"!\s*Required\s*units?:?(.*?)(?=!\s*Result|\|\})", t_text, flags=re.DOTALL | re.IGNORECASE)
        res_match = re.search(r"!\s*Result:?(.*?)(?=\|\})", t_text, flags=re.DOTALL | re.IGNORECASE)
        if req_match and res_match:
            req_boxes = extract_characterboxes(req_match.group(1))
            res_boxes = extract_characterboxes(res_match.group(1))
            req_names = [n for n, _ in req_boxes]
            res_names = [n for n, _ in res_boxes]

            if any(normalize_title(rn) == norm_self for rn in res_names):
                if not pre_titles and req_names:
                    first_req = req_names[0]
                    if normalize_title(first_req) != norm_self:
                        pre_titles.add(first_req)
            elif req_names and normalize_title(req_names[0]) == norm_self:
                for rn in res_names:
                    if normalize_title(rn) != norm_self:
                        post_titles.add(rn)

    return pre_titles, post_titles


def reconstruct_lineages(
    units_by_id: dict[str, dict[str, Any]],
    raw_links: dict[str, tuple[set[str], set[str]]],
    title_to_id: dict[str, str],
    redirects: dict[str, str],
) -> None:
    """
    Build clean directed evolution edges (evolves_from, evolves_to) and
    assign lineage_id to every unit.
    """

    def resolve_id(raw_title: str) -> str | None:
        nt = normalize_title(raw_title)
        canon = redirects.get(nt, nt)
        return title_to_id.get(normalize_title(canon))

    # Collect directed edges u -> v (u evolves into v)
    adj_out: dict[str, set[str]] = defaultdict(set)
    adj_in: dict[str, set[str]] = defaultdict(set)

    for uid, (pre_set, post_set) in raw_links.items():
        u_rar = RARITY_ORDER.get(units_by_id[uid]["rarity"], 99)
        for pre_title in pre_set:
            pid = resolve_id(pre_title)
            if pid and pid != uid and pid in units_by_id:
                p_rar = RARITY_ORDER.get(units_by_id[pid]["rarity"], 99)
                if p_rar <= u_rar:
                    adj_out[pid].add(uid)
                    adj_in[uid].add(pid)
        for post_title in post_set:
            nid = resolve_id(post_title)
            if nid and nid != uid and nid in units_by_id:
                n_rar = RARITY_ORDER.get(units_by_id[nid]["rarity"], 99)
                if u_rar <= n_rar:
                    adj_out[uid].add(nid)
                    adj_in[nid].add(uid)

    # Break any cycles (if same-rarity mutual links exist) using BFS/topological check
    for uid in list(adj_out.keys()):
        for vid in list(adj_out[uid]):
            if uid in adj_out.get(vid, set()):
                # Mutual link: keep lower rarity -> higher rarity, else lexicographical
                ur = (RARITY_ORDER.get(units_by_id[uid]["rarity"], 99), units_by_id[uid]["name"])
                vr = (RARITY_ORDER.get(units_by_id[vid]["rarity"], 99), units_by_id[vid]["name"])
                if ur >= vr:
                    adj_out[uid].discard(vid)
                    adj_in[vid].discard(uid)

    # Further cycle guard via DFS
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs_break(node: str) -> None:
        visiting.add(node)
        for nxt in list(adj_out.get(node, ())):
            if nxt in visiting:
                adj_out[node].discard(nxt)
                adj_in[nxt].discard(node)
            elif nxt not in visited:
                dfs_break(nxt)
        visiting.remove(node)
        visited.add(node)

    for uid in sorted(units_by_id.keys()):
        if uid not in visited:
            dfs_break(uid)

    # Assign evolves_to and evolves_from
    for uid, u in units_by_id.items():
        next_ids = sorted(
            adj_out.get(uid, set()),
            key=lambda x: (RARITY_ORDER.get(units_by_id[x]["rarity"], 99), units_by_id[x]["name"]),
        )
        u["evolves_to"] = next_ids

        parents = sorted(
            adj_in.get(uid, set()),
            key=lambda x: (-RARITY_ORDER.get(units_by_id[x]["rarity"], 99), units_by_id[x]["name"]),
        )
        u["evolves_from"] = parents[0] if parents else None

    # Compute connected components for lineage_id
    undirected: dict[str, set[str]] = defaultdict(set)
    for uid, u in units_by_id.items():
        for nxt in u["evolves_to"]:
            undirected[uid].add(nxt)
            undirected[nxt].add(uid)
        if u["evolves_from"]:
            p = u["evolves_from"]
            undirected[uid].add(p)
            undirected[p].add(uid)

    comp_seen: set[str] = set()
    for uid in sorted(units_by_id.keys()):
        if uid in comp_seen:
            continue
        q = deque([uid])
        comp: list[str] = []
        comp_seen.add(uid)
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nb in undirected.get(cur, ()):
                if nb not in comp_seen:
                    comp_seen.add(nb)
                    q.append(nb)

        # Pick root of component: unit with no evolves_from (or lowest rarity then name)
        roots = [c for c in comp if units_by_id[c]["evolves_from"] is None]
        candidates = roots if roots else comp
        root_id = min(
            candidates,
            key=lambda x: (RARITY_ORDER.get(units_by_id[x]["rarity"], 99), units_by_id[x]["name"]),
        )
        for c in comp:
            units_by_id[c]["lineage_id"] = root_id


def run_scraper(args: argparse.Namespace) -> int:
    client = WikiClient(
        cache_dir=Path(args.cache_dir),
        delay=args.delay,
        refresh=args.refresh,
    )

    hub_sources_by_title: dict[str, set[str]] = defaultdict(set)
    hub_rarity_by_title: dict[str, str] = {}
    discovered_titles: set[str] = set()

    print("[1/5] Discovering units from Fandom hub pages...")
    for hub_name, hub_rarity in HUB_PAGES:
        canon_hub, wt = client.parse_wikitext(hub_name)
        if not wt:
            print(f"  ! Warning: could not fetch hub page '{hub_name}'")
            continue
        boxes = extract_characterboxes(wt)
        print(f"  - {hub_name}: {len(boxes)} entries")
        for title, box_rarity in boxes:
            nt = normalize_title(title)
            discovered_titles.add(nt)
            hub_sources_by_title[nt].add(hub_name)
            if box_rarity and nt not in hub_rarity_by_title:
                hub_rarity_by_title[nt] = box_rarity
            elif hub_rarity and nt not in hub_rarity_by_title:
                hub_rarity_by_title[nt] = hub_rarity

    print("[2/5] Discovering units from star categories...")
    for cat_title, cat_rarity in STAR_CATEGORIES:
        members = client.get_category_members(cat_title)
        print(f"  - {cat_title}: {len(members)} pages")
        for m in members:
            nt = normalize_title(m)
            discovered_titles.add(nt)
            if nt not in hub_rarity_by_title:
                hub_rarity_by_title[nt] = cat_rarity

    titles_list = sorted(discovered_titles)
    if args.limit > 0:
        titles_list = titles_list[: args.limit]
    print(f"[3/5] Fetching {len(titles_list)} unit pages in batches...")

    pages, redirects = client.batch_query_pages(titles_list)
    print(f"  - Retrieved {len(pages)} existing canonical pages ({len(redirects)} redirects/normalizations)")

    # Merge hub metadata across redirects
    canon_hub_sources: dict[str, set[str]] = defaultdict(set)
    canon_hub_rarity: dict[str, str] = {}
    for raw_t, srcs in hub_sources_by_title.items():
        canon_t = normalize_title(redirects.get(raw_t, raw_t))
        canon_hub_sources[canon_t].update(srcs)
    for raw_t, rar in hub_rarity_by_title.items():
        canon_t = normalize_title(redirects.get(raw_t, raw_t))
        canon_hub_rarity.setdefault(canon_t, rar)

    # Identify missing images that can be resolved via Tower_Infobox image1
    missing_img_files: dict[str, str] = {}
    valid_pages: list[dict[str, Any]] = []
    for title, page_obj in pages.items():
        wt = page_obj.get("revisions", [{}])[0].get("slots", {}).get("main", {}).get("*", "")
        cats = [c.get("title", "") for c in page_obj.get("categories", [])]
        if not is_valid_unit_page(title, wt, cats):
            continue
        valid_pages.append(page_obj)
        orig_img = page_obj.get("original", {}).get("source")
        if not orig_img:
            inf_img = extract_infobox_image(wt, title)
            if inf_img:
                missing_img_files[title] = inf_img

    resolved_files: dict[str, str] = {}
    if missing_img_files:
        print(f"[4/5] Resolving {len(missing_img_files)} fallback infobox images...")
        resolved_files = client.batch_image_info(list(missing_img_files.values()))
    else:
        print("[4/5] All unit pages have primary pageimages.")

    print("[5/5] Extracting unit data & reconstructing evolution lineages...")
    units_by_id: dict[str, dict[str, Any]] = {}
    title_to_id: dict[str, str] = {}
    raw_evo_links: dict[str, tuple[set[str], set[str]]] = {}
    used_ids: set[str] = set()

    for page_obj in sorted(valid_pages, key=lambda p: p["title"]):
        title = page_obj["title"]
        nt = normalize_title(title)
        wt = page_obj.get("revisions", [{}])[0].get("slots", {}).get("main", {}).get("*", "")
        cats = [c.get("title", "") for c in page_obj.get("categories", [])]
        hub_srcs = canon_hub_sources.get(nt, set())
        hub_rar = canon_hub_rarity.get(nt)

        base_id = slugify(title)
        uid = base_id
        suffix = 2
        while uid in used_ids:
            uid = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(uid)

        rarity = determine_rarity(cats, hub_rar, wt)
        raw_img = page_obj.get("original", {}).get("source")
        if not raw_img and title in missing_img_files:
            raw_img = resolved_files.get(missing_img_files[title], "")
        image_url = clean_fandom_image_url(raw_img)

        obtention = extract_obtention(wt, title, hub_srcs, cats)
        category = determine_category(hub_srcs, cats, obtention, wt)

        units_by_id[uid] = {
            "id": uid,
            "name": title,
            "rarity": rarity,
            "image_url": image_url,
            "category": category,
            "obtention": obtention,
            "evolves_from": None,
            "evolves_to": [],
            "lineage_id": uid,
            "wiki_url": wiki_url_for(title),
        }
        title_to_id[nt] = uid
        raw_evo_links[uid] = parse_evolution_links(wt, title)

    reconstruct_lineages(units_by_id, raw_evo_links, title_to_id, redirects)

    units_list = sorted(
        units_by_id.values(),
        key=lambda u: (RARITY_ORDER.get(u["rarity"], 99), u["name"].lower()),
    )

    avail_count = sum(1 for u in units_list if u["category"] == "available")
    excl_count = sum(1 for u in units_list if u["category"] == "exclusive")

    payload = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "https://allstartd.fandom.com",
            "total_units": len(units_list),
            "available_count": avail_count,
            "exclusive_count": excl_count,
        },
        "units": units_list,
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"Done! Wrote {len(units_list)} units "
        f"({avail_count} available, {excl_count} exclusive) -> {out_path}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Scrape ASTD (OG) Fandom wiki units into data/units.json")
    parser.add_argument("--output", default="data/units.json", help="Output JSON file path")
    parser.add_argument("--cache-dir", default=".cache/wiki", help="Local API cache directory")
    parser.add_argument("--refresh", action="store_true", help="Ignore local cache and re-fetch from API")
    parser.add_argument("--delay", type=float, default=0.2, help="Delay between API requests in seconds")
    parser.add_argument("--limit", type=int, default=0, help="Optional max pages to fetch (0 = all)")
    args = parser.parse_args()
    return run_scraper(args)


if __name__ == "__main__":
    sys.exit(main())
