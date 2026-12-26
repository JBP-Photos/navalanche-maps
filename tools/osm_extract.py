#!/usr/bin/env python3
"""Buildings, roads, cafés and so on for many resorts at once, from
Geofabrik's daily OpenStreetMap extracts, never the public Overpass servers.

extract({key: (w, s, e, n)}, work) -> {key: path}

Each path is JSON in the same shape as Overpass's "out geom", so map_data.py
turns it into map features the same way whichever it came from. Resorts that
cross a border get their pieces from each country's file.
"""

import json
import os
import subprocess
import sys
import time
import urllib.request

INDEX = "https://download.geofabrik.de/index-v1.json"
UA = {"User-Agent": "Navalanche map builder (navalanche.app)"}

HIGHWAYS = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "service",
            "track", "footway", "path", "pedestrian", "steps", "living_street", "cycleway", "bridleway"}
FOOD = {"restaurant", "cafe", "bar", "fast_food", "toilets"}
AID = {"first_aid", "clinic", "doctors"}
EMERGENCY = {"first_aid", "first_aid_kit", "mountain_rescue", "ambulance_station"}


def wanted(kind, t):
    """What a map shows. kind: n, w or r."""
    nat, land, am = t.get("natural"), t.get("landuse"), t.get("amenity")
    if am in FOOD or am in AID or am in ("parking", "ski_school") or t.get("office") == "ski_school":
        return True
    if t.get("emergency") in EMERGENCY or "healthcare" in t or "shop" in t:
        return True
    if kind == "n":
        return (nat in ("peak", "saddle") or t.get("place") in ("town", "village", "hamlet")
                or t.get("aerialway") == "station")
    if kind == "r":
        return nat in ("wood", "water") or land == "forest"
    return (nat in ("wood", "water", "scree", "bare_rock", "glacier") or land in ("forest", "residential", "reservoir")
            or "building" in t or t.get("highway") in HIGHWAYS or t.get("waterway") in ("river", "stream"))


KEYS = ("natural", "landuse", "building", "highway", "waterway", "place", "amenity", "emergency", "healthcare",
        "shop", "aerialway", "office")


def _get(url, path):
    tmp = path + ".part"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=1800) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    os.replace(tmp, path)


def _in_ring(x, y, ring):
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _area(geom):
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    return sum(abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(p[0], p[0][1:]))) / 2 for p in polys)


def regions_for(boxes, index):
    """{file: (url, keys)}: the smallest Geofabrik file for every part of every
    box. Files overlap (Austria is also in "alps" and in "dach", which is too
    big for the runner), so each point goes to the smallest that has it."""
    files = []
    for f in index["features"]:
        url = f["properties"].get("urls", {}).get("pbf")
        if url and f.get("geometry"):
            g = f["geometry"]
            polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
            rings = [(r, min(c[0] for c in r), min(c[1] for c in r), max(c[0] for c in r), max(c[1] for c in r))
                     for r in (p[0] for p in polys)]
            files.append((_area(g), f["properties"]["id"], url, rings))
    files.sort(key=lambda f: f[:2])
    out = {}
    for k, (w, s, e, n) in boxes.items():
        for i in range(7):
            for j in range(7):
                x, y = w + (e - w) * i / 6, s + (n - s) * j / 6
                for _, rid, url, rings in files:
                    if any(a <= x <= c and b <= y <= d and _in_ring(x, y, r) for r, a, b, c, d in rings):
                        keys = out.setdefault(rid, (url, []))[1]
                        if k not in keys:
                            keys.append(k)
                        break
    return out


def cut(pbf, boxes, margin=0.1):
    """A small file with only what's near the boxes. Reading a whole country in
    Python took 6 minutes for Austria; osmium does this part in seconds."""
    from shapely.geometry import box, mapping  # noqa: PLC0415
    from shapely.ops import unary_union  # noqa: PLC0415

    u = unary_union([box(w - margin, s - margin, e + margin, n + margin) for w, s, e, n in boxes.values()])
    m = mapping(u)
    polys = m["coordinates"] if m["type"] == "MultiPolygon" else [m["coordinates"]]
    out = pbf + ".cut.osm.pbf"
    cfg = pbf + ".cut.json"
    with open(cfg, "w") as f:
        json.dump({"extracts": [{"output": os.path.basename(out), "multipolygon": polys}]}, f)
    subprocess.check_call(["osmium", "extract", "--no-progress", "-c", cfg, "-d", os.path.dirname(os.path.abspath(pbf)),
                           "-s", "smart", "--overwrite", pbf])
    os.remove(cfg)
    return out


def _read(pbf, boxes, sink):
    """Everything wanted in [boxes] from one file. sink(key, element)."""
    import osmium  # noqa: PLC0415

    # Forests and lakes made of several outlines: find their parts first.
    rels, parts = [], set()
    for o in osmium.FileProcessor(pbf, osmium.osm.RELATION).with_filter(osmium.filter.KeyFilter(*KEYS)):
        t = dict(o.tags)
        if wanted("r", t):
            m = [(x.ref, x.role) for x in o.members if x.type == "w"]
            rels.append((o.id, t, m))
            parts.update(ref for ref, role in m if role == "outer")

    items = list(boxes.items())
    uw, us = min(b[0] for b in boxes.values()), min(b[1] for b in boxes.values())
    ue, un = max(b[2] for b in boxes.values()), max(b[3] for b in boxes.values())

    def where(w, s, e, n):
        if e < uw or w > ue or n < us or s > un:
            return ()
        return [k for k, b in items if not (e < b[0] or w > b[2] or n < b[1] or s > b[3])]

    def outline(o):
        return [{"lat": round(n.lat, 7), "lon": round(n.lon, 7)} for n in o.nodes if n.location.valid()]

    fp = osmium.FileProcessor(pbf, osmium.osm.NODE | osmium.osm.WAY).with_locations()
    for o in fp.with_filter(osmium.filter.KeyFilter(*KEYS)):
        t = dict(o.tags)
        if o.is_node():
            if wanted("n", t):
                lon, lat = o.location.lon, o.location.lat
                for k in where(lon, lat, lon, lat):
                    sink(k, {"type": "node", "id": o.id, "lat": lat, "lon": lon, "tags": t})
            continue
        if not wanted("w", t):
            continue
        g = outline(o)
        if len(g) < 2:
            continue
        lons, lats = [p["lon"] for p in g], [p["lat"] for p in g]
        for k in where(min(lons), min(lats), max(lons), max(lats)):
            sink(k, {"type": "way", "id": o.id, "geometry": g, "tags": t})

    # The outlines of those forests and lakes, which carry no tags themselves.
    geoms = {}
    if parts:
        fp = osmium.FileProcessor(pbf, osmium.osm.NODE | osmium.osm.WAY).with_locations()
        for o in fp.with_filter(osmium.filter.EntityFilter(osmium.osm.WAY)).with_filter(osmium.filter.IdFilter(parts)):
            g = outline(o)
            if len(g) >= 2 and where(min(p["lon"] for p in g), min(p["lat"] for p in g),
                                     max(p["lon"] for p in g), max(p["lat"] for p in g)):
                geoms[o.id] = g

    for rid, t, members in rels:
        m = [{"type": "way", "role": role, "geometry": geoms[ref]} for ref, role in members if ref in geoms]
        pts = [p for x in m for p in x["geometry"]]
        if not pts:
            continue
        for k in where(min(p["lon"] for p in pts), min(p["lat"] for p in pts),
                       max(p["lon"] for p in pts), max(p["lat"] for p in pts)):
            sink(k, {"type": "relation", "id": rid, "members": m, "tags": t})


def extract(boxes, work, pbfs=None):
    """[pbfs]: files already here ({id: path}), else fetched as needed."""
    os.makedirs(work, exist_ok=True)
    if pbfs is None:
        ip = os.path.join(work, "geofabrik.json")
        _get(INDEX, ip)
        regions = regions_for(boxes, json.load(open(ip)))
    else:
        regions = {r: (None, list(boxes)) for r in pbfs}
    missed = set(boxes) - {k for _, ks in regions.values() for k in ks}
    if missed:
        raise SystemExit(f"No country map covers: {', '.join(sorted(missed))}")
    paths = {k: os.path.join(work, f"{k}.osm.json") for k in boxes}
    files = {k: open(p, "w") for k, p in paths.items()}
    seen = {k: set() for k in boxes}
    for f in files.values():
        f.write('{"elements":[')

    def sink(k, el):
        # The same road or lake can be in two neighbours' files.
        i = (el["type"], el["id"])
        if i in seen[k]:
            return
        f = files[k]
        f.write(("," if seen[k] else "") + json.dumps(el, separators=(",", ":"), ensure_ascii=False))
        seen[k].add(i)

    for rid, (url, ks) in regions.items():
        t0 = time.time()
        if pbfs:
            pbf = pbfs[rid]
        else:
            pbf = os.path.join(work, rid.replace("/", "_") + ".osm.pbf")
            if not os.path.exists(pbf):
                _get(url, pbf)
        mb = os.path.getsize(pbf) / 1e6
        got = time.time() - t0
        mine = {k: boxes[k] for k in ks}
        small = cut(pbf, mine)
        if not pbfs:
            os.remove(pbf)  # the runner's disk is small
        _read(small, mine, sink)
        os.remove(small)
        print(f"{rid}: {mb:.0f} MB, fetched in {got:.0f} s, read in {time.time() - t0 - got:.0f} s, "
              f"{len(ks)} resorts", flush=True)
    for k, f in files.items():
        f.write("]}")
        f.close()
        print(f"  {k}: {len(seen[k])} things", flush=True)
    return paths

