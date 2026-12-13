#!/usr/bin/env python3
"""Build sections.json (Polish average-speed enforcement sections) from OpenStreetMap.

Usage:
    python3 tools/build_sections/build_sections.py                 # fetch from Overpass
    python3 tools/build_sections/build_sections.py --input raw.json # use a saved Overpass response

Stdlib only. Output: data/sections.json + data/validation_report.md
"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import math
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OVERPASS_SERVERS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
QUERY = """
[out:json][timeout:180];
area["ISO3166-1"="PL"][admin_level=2]->.pl;
relation["type"="enforcement"]["enforcement"="average_speed"](area.pl)->.r;
.r out geom;
way(r.r:"section");
out tags;
"""
SCHEMA_VERSION = 1
EARTH_R = 6_371_008.8
BRIDGE_M = 50.0


# ---------- geometry ----------

def haversine(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(h))


def bearing(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lon2 - lon1) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def to_xy(p, ref):
    k = math.cos(math.radians(ref[0]))
    return ((p[1] - ref[1]) * math.radians(1) * EARTH_R * k, (p[0] - ref[0]) * math.radians(1) * EARTH_R)


def project_on_segment(p, a, b):
    """Return (distance_m, t, point) of p projected onto segment ab."""
    px, py = to_xy(p, a)
    bx, by = to_xy(b, a)
    L2 = bx * bx + by * by
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, (px * bx + py * by) / L2))
    q = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
    return math.hypot(px - bx * t, py - by * t), t, q


def polyline_length(pts):
    return sum(haversine(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def simplify(pts, tol_m=2.0):
    """Douglas-Peucker in local metres."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        best, idx = 0.0, -1
        for k in range(i + 1, j):
            d, _, _ = project_on_segment(pts[k], pts[i], pts[j])
            if d > best:
                best, idx = d, k
        if best > tol_m:
            keep[idx] = True
            stack += [(i, idx), (idx, j)]
    return [p for p, k in zip(pts, keep) if k]


# ---------- graph path between gates ----------

def key(p):
    return (round(p[0], 7), round(p[1], 7))


def build_path(ways, start, end):
    """Shortest path over the section ways from the vertex nearest `start` to the one nearest `end`.
    Gates are then projected onto the first/last segment. Returns list of (lat, lon) or None."""
    adj: dict = {}
    for geom in ways:
        for a, b in zip(geom, geom[1:]):
            ka, kb = key(a), key(b)
            w = haversine(a, b)
            adj.setdefault(ka, []).append((kb, w))
            adj.setdefault(kb, []).append((ka, w))
    if not adj:
        return None
    # Bridge small gaps between ways (mapping gaps, roundabouts split at junctions).
    ends = [key(g[i]) for g in ways if len(g) >= 2 for i in (0, -1)]
    verts = list(adj)
    for ep in ends:
        own = {v for v, _ in adj[ep]} | {ep}
        best = min((v for v in verts if v not in own), key=lambda v: haversine(v, ep), default=None)
        if best is not None:
            w = haversine(best, ep)
            if w <= BRIDGE_M:
                adj[ep].append((best, w))
                adj[best].append((ep, w))

    def nearest(p):
        return min(adj, key=lambda v: haversine(v, p))

    s, e = nearest(start), nearest(end)
    dist = {s: 0.0}
    prev = {}
    pq = [(0.0, s)]
    while pq:
        d, u = heapq.heappop(pq)
        if u == e:
            break
        if d > dist.get(u, math.inf):
            continue
        for v, w in adj[u]:
            nd = d + w
            if nd < dist.get(v, math.inf):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(pq, (nd, v))
    if e not in dist:
        return None
    path = [e]
    while path[-1] != s:
        path.append(prev[path[-1]])
    path.reverse()
    path = [tuple(p) for p in path]
    # Trim/extend ends to the gates' projections.
    if len(path) >= 2:
        _, t, q = project_on_segment(start, path[0], path[1])
        path[0] = q if t > 0 else path[0]
        if t == 0 and haversine(start, path[0]) > 1:
            path.insert(0, start_proj_or(start, path))
        _, t, q = project_on_segment(end, path[-2], path[-1])
        path[-1] = q if t < 1 else path[-1]
        if t == 1 and haversine(end, path[-1]) > 1:
            path.append(start_proj_or(end, path))
    return path


def start_proj_or(gate, path):
    # Gate lies before/after the mapped ways: extend straight to the gate itself.
    return (gate[0], gate[1])


# ---------- main ----------

def fetch(query: str) -> dict:
    data = urllib.parse.urlencode({"data": query}).encode()
    wait = 10
    last = None
    for attempt in range(6):
        for url in OVERPASS_SERVERS:
            try:
                req = urllib.request.Request(url, data=data, headers={"User-Agent": "opp-sections-builder/0.1"})
                with urllib.request.urlopen(req, timeout=200) as r:
                    return json.loads(r.read())
            except Exception as exc:  # noqa: BLE001
                last = exc
                print(f"  {url}: {exc}", file=sys.stderr)
        time.sleep(wait)
        wait *= 2
    raise SystemExit(f"Overpass unavailable: {last}")


def compass(b):
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return names[int((b + 22.5) // 45) % 8]


def parse_int(v):
    try:
        return int(str(v).split(";")[0].strip())
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", type=Path)
    ap.add_argument("--out", type=Path, default=ROOT / "data")
    args = ap.parse_args()

    raw = json.loads(args.input.read_text()) if args.input else fetch(QUERY)
    osm_ts = raw.get("osm3s", {}).get("timestamp_osm_base")
    way_tags = {e["id"]: e.get("tags", {}) for e in raw["elements"] if e["type"] == "way"}
    rels = [e for e in raw["elements"] if e["type"] == "relation"]
    overrides_path = ROOT / "data" / "overrides.json"
    overrides = json.loads(overrides_path.read_text()) if overrides_path.exists() else {}

    sections, issues = [], []
    for r in rels:
        tags = r.get("tags", {})
        rid = f"osm-{r['id']}"
        frm = [m for m in r["members"] if m["role"] == "from" and m["type"] == "node"]
        to = [m for m in r["members"] if m["role"] == "to" and m["type"] == "node"]
        ways = [m for m in r["members"] if m["role"] in ("section", "") and m["type"] == "way" and "geometry" in m]
        if len(frm) != 1 or len(to) != 1:
            issues.append((rid, tags.get("ref"), "skipped: needs exactly one from and one to node"))
            continue
        start = (frm[0]["lat"], frm[0]["lon"])
        end = (to[0]["lat"], to[0]["lon"])
        straight = haversine(start, end)
        if straight < 300:
            issues.append((rid, tags.get("ref"), f"skipped: gates only {straight:.0f} m apart"))
            continue

        geoms = [[(g["lat"], g["lon"]) for g in m["geometry"]] for m in ways]
        path = build_path(geoms, start, end)
        warn = []
        if not path or len(path) < 2:
            path = [start, end]
            warn.append("no connected road geometry, using straight line")
        routed = polyline_length(path)
        if routed > 1.5 * straight or routed < 0.98 * straight:
            warn.append(f"routed {routed:.0f} m vs straight {straight:.0f} m, using straight line")
            path = [start, end]
            routed = straight

        tag_len = parse_int(tags.get("length"))
        if tag_len and tag_len < 0.98 * straight:
            warn.append(f"length tag {tag_len} m shorter than straight line {straight:.0f} m, ignored")
            tag_len = None
        if tag_len:
            length, src = float(tag_len), "osm"
            if abs(tag_len - routed) / routed > 0.05:
                warn.append(f"length tag {tag_len} m differs from routed {routed:.0f} m by >5%")
        elif len(path) > 2:
            length, src = routed, "routed"
        else:
            length, src = straight * 1.02, "estimate"

        limit = parse_int(tags.get("maxspeed"))
        if limit is None:
            warn.append("no maxspeed")
        roads = sorted({way_tags.get(m["ref"], {}).get("ref", "") for m in ways} - {""})
        road = roads[0].split(";")[0] if roads else ""
        brg = bearing(path[0], path[-1])
        ov = overrides.get(rid, {})
        sec = {
            "id": rid,
            "ref": tags.get("ref"),
            "name": ov.get("name") or f"{road or 'Odcinek'} {tags.get('ref') or ''}".strip(),
            "road": road,
            "direction": ov.get("direction") or compass(brg),
            "start": [round(start[0], 7), round(start[1], 7)],
            "end": [round(end[0], 7), round(end[1], 7)],
            "polyline": [[round(p[0], 6), round(p[1], 6)] for p in simplify(path)],
            "lengthMeters": round(ov.get("lengthMeters", length), 1),
            "lengthSource": "official" if "lengthMeters" in ov else src,
            "speedLimitKmh": ov.get("speedLimitKmh", limit),
            "hgvLimitKmh": parse_int(tags.get("maxspeed:hgv")),
            "busLimitKmh": parse_int(tags.get("maxspeed:bus")),
            "trailerLimitKmh": parse_int(tags.get("maxspeed:trailer")),
            "operator": tags.get("operator"),
            "status": ov.get("status", "active"),
            "startDate": tags.get("start_date"),
        }
        if sec["speedLimitKmh"] is None:
            issues.append((rid, sec["ref"], "skipped: no speed limit"))
            continue
        for w in warn:
            issues.append((rid, sec["ref"], w))
        sections.append(sec)

    sections.sort(key=lambda s: (s["road"], s["ref"] or "", s["id"]))
    body = {"schemaVersion": SCHEMA_VERSION, "osmTimestamp": osm_ts,
            "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "license": "ODbL 1.0, (c) OpenStreetMap contributors", "sections": sections}
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    body["sha256"] = hashlib.sha256(payload.encode()).hexdigest()
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "sections.json").write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")))

    refs = {s["ref"] for s in sections if s["ref"]}
    lines = [f"# Raport walidacji bazy odcinków", "",
             f"- Stan danych OSM: {osm_ts}", f"- Wygenerowano: {body['generatedAt']}",
             f"- Odcinki (kierunki) w bazie: **{len(sections)}**, unikalne numery CANARD: {len(refs)}",
             f"- Bez numeru CANARD: {sum(1 for s in sections if not s['ref'])}",
             f"- Źródło długości: " + ", ".join(f"{k} {sum(1 for s in sections if s['lengthSource']==k)}"
                                               for k in ("official", "osm", "routed", "estimate")),
             f"- Rozmiar pliku: {len(payload)/1024:.0f} KB", "", "## Uwagi", ""]
    lines += [f"- `{i}` {ref or '-'}: {msg}" for i, ref, msg in issues] or ["Brak."]
    (args.out / "validation_report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[:9]))
    print(f"issues: {len(issues)}")


if __name__ == "__main__":
    main()
