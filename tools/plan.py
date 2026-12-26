#!/usr/bin/env python3
"""Works out which maps to build and shares them between machines.

  plan.py --places FR,US-CO [--only key,...] [--rebuild] [--limit N] --out plan

Reads OpenSkiMap's world export once (not once per machine). Writes
  plan/nets/<key>.geojson   each area's runs and lifts
  plan/jobs.json            which machine builds which maps
  plan/ski_areas.json       the list of ski areas the app carries
Maps that are already live are left alone unless --rebuild or --only.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import unicodedata
import urllib.request

import osm_extract
import r2
from map_data import bounds_of

OSM = "https://tiles.openskimap.org/geojson/{}.geojson"
# Areas whose key the app knows by name.
KEEP_KEYS = {"27206747b07d41c64659c2ffd8753c554127752d": "breckenridge"}
# Has hand-gathered lists in it that aren't here: never built from this.
BY_HAND = {"breckenridge"}
MARGIN_KM = 1.5

# Resorts joined by pistes or lifts that OpenSkiMap lists apart: one map, so a
# route can go from one to the other, over a border too. The separate ones are
# built as well. (It joins Portes du Soleil and Les Trois Vallées itself.)
LINKED = {
    "Espace San Bernardo (La Rosière - La Thuile)": [
        "f8176e48416adcfc9118014d5c390cd2099a6a18", "064c258440982ec02bbffeb24ad3acffc7fa5ef0"],
    "Vialattea (Montgenèvre - Sestriere - Sauze d'Oulx)": [
        "b1a655113e872a26a397061747cc833b8a6932b2", "5c965369d0727ccd79ab98ae91909542a33c7fe6",
        "bd7b3458f542e69b67d1aadb4d474ffe5f5aa157", "35a6ed0e1f5424feddcbc15b62e84b1b97f07624",
        "a82f34f376325886d7e9645f44a5f0e20084e78f"],
}


def download(name, work):
    path = os.path.join(work, f"{name}.geojson")
    if not os.path.exists(path):
        print(f"Downloading {name}…", flush=True)
        with urllib.request.urlopen(urllib.request.Request(OSM.format(name), headers=r2.UA), timeout=1800) as r, \
                open(path, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
    return path


def stream(path):
    """Features one at a time: the world's runs are too big to load whole."""
    import ijson  # noqa: PLC0415
    with open(path, "rb") as f:
        yield from ijson.items(f, "features.item", use_float=True)


def points(c):
    if isinstance(c[0], (int, float)):
        yield c
    else:
        for k in c:
            yield from points(k)


def slug(name):
    ascii_ = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")[:40] or "area"


def place(props):
    """country code, region code, country and region in English."""
    p = (props.get("places") or [{}])[0]
    en = (p.get("localized") or {}).get("en") or {}
    return p.get("iso3166_1Alpha2") or "", p.get("iso3166_2") or "", en.get("country") or "", en.get("region") or ""


def rideable(kind, f):
    p = f["properties"]
    return (kind == "lift" or "downhill" in (p.get("uses") or [])) and p.get("status") in (None, "operating")


def areas_of(f):
    return [s["properties"]["id"] for s in f["properties"].get("skiAreas") or []]


def survey(work):
    """Every ski area with a lift, linked ones included: {id: about it}."""
    info = {}
    for f in stream(download("ski_areas", work)):
        p = f["properties"]
        info[p["id"]] = {"props": p, "box": [180, 90, -180, -90], "lifts": set(), "conv": None, "parts": [p["id"]]}
    for kind in ("run", "lift"):
        for f in stream(download(f"{kind}s", work)):
            if not rideable(kind, f):
                continue
            pts = list(points(f["geometry"]["coordinates"]))
            for i in areas_of(f):
                a = info.get(i)
                if a is None:
                    continue
                b = a["box"]
                b[:] = [min(b[0], *(q[0] for q in pts)), min(b[1], *(q[1] for q in pts)),
                        max(b[2], *(q[0] for q in pts)), max(b[3], *(q[1] for q in pts))]
                if kind == "lift":
                    a["lifts"].add(f["properties"].get("id") or json.dumps(f["geometry"]))
                elif not a["conv"]:
                    a["conv"] = f["properties"].get("difficultyConvention")
    out = {}
    for i, a in info.items():
        p = a["props"]
        if not a["lifts"] or "downhill" not in (p.get("activities") or []) or p.get("status") not in (None, "operating"):
            continue
        a["name"] = p.get("name") or "Unnamed ski area"
        a["key"] = KEEP_KEYS.get(i) or f"{slug(a['name'])}-{i[:6]}"
        out[i] = a
    for name, ids in LINKED.items():
        parts = [info.get(i) for i in ids]
        if not all(p and p["lifts"] for p in parts):
            print(f"!! {name}: OpenSkiMap no longer lists all of it", flush=True)
            continue
        i = hashlib.sha1(",".join(sorted(ids)).encode()).hexdigest()
        bs = [p["box"] for p in parts]
        out[i] = {"props": parts[0]["props"], "name": name, "key": f"{slug(name)}-{i[:6]}", "parts": ids,
                  "box": [min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)],
                  "lifts": set().union(*(p["lifts"] for p in parts)), "conv": parts[0]["conv"]}
    return out


def choose(areas, places, only, have, rebuild=False, limit=0):
    """Ids to build, biggest first. A linked area counts as in every place any
    of its parts is in."""
    todo = []
    for i, a in areas.items():
        if a["key"] in BY_HAND:
            continue
        if only:
            if i not in only and a["key"] not in only:
                continue
        else:
            where = {c for p in a["parts"] if p in areas for c in place(areas[p]["props"])[:2]} | set(
                place(a["props"])[:2])
            if len(a["lifts"]) < 2 or not where & places or (a["key"] in have and not rebuild):
                continue
        todo.append(i)
    todo.sort(key=lambda i: (-len(areas[i]["lifts"]), i))
    return todo[:limit] if limit else todo


def write_nets(todo, areas, work, out):
    """Each chosen area's runs and lifts, once each, and the countries they're
    in. Written as they're read: all of them at once don't fit in memory."""
    of = {}
    for i in todo:
        for p in areas[i]["parts"]:
            of.setdefault(p, []).append(i)
    os.makedirs(os.path.join(out, "nets"), exist_ok=True)
    path = {i: os.path.join(out, "nets", areas[i]["key"] + ".geojson") for i in todo}
    seen, wait, countries = {i: set() for i in todo}, {i: [] for i in todo}, {i: set() for i in todo}

    def flush(i):
        with open(path[i], "a") as f:
            f.write("".join(wait[i]))
        wait[i] = []

    for i in todo:
        with open(path[i], "w") as f:
            f.write('{"type":"FeatureCollection","features":[')
    for kind in ("run", "lift"):
        for f in stream(download(f"{kind}s", work)):
            if not rideable(kind, f):
                continue
            mine = {i for a in areas_of(f) for i in of.get(a, ())}
            if not mine:
                continue
            fid = f["properties"].get("id") or json.dumps(f["geometry"])
            text = json.dumps(f, separators=(",", ":"))
            for i in mine:
                if fid in seen[i]:
                    continue
                wait[i].append(("," if seen[i] else "") + text)
                seen[i].add(fid)
                countries[i] |= {p["iso3166_1Alpha2"] for p in f["properties"].get("places") or []
                                 if p.get("iso3166_1Alpha2")}
                if len(wait[i]) >= 50:
                    flush(i)
    for i in todo:
        wait[i].append("]}")
        flush(i)
    return path, countries


def share(maps, regions, size=30):
    """Jobs of about [size] maps that need the same country files."""
    first = {}
    for rid, (_, keys) in sorted(regions.items(), key=lambda r: (-len(r[1][1]), r[0])):
        for k in keys:
            first.setdefault(k, rid)
    missed = set(maps) - set(first)
    if missed:
        raise SystemExit(f"No country map covers: {', '.join(sorted(missed))}")
    by = {}
    for k in maps:
        by.setdefault(first[k], []).append(k)
    jobs, small = [], []
    for rid, ks in sorted(by.items()):
        if len(ks) < size / 3:
            small.append((rid, ks))
            continue
        n = -(-len(ks) // size)
        # Dealt out like cards: the big ones come first, so each job gets some.
        jobs += [(rid + (f" {j + 1}/{n}" if n > 1 else ""), ks[j::n]) for j in range(n)]
    names, group = [], []
    for rid, ks in small:
        if group and (len(group) + len(ks) > size or len(names) == 5):
            jobs.append((", ".join(names), group))
            names, group = [], []
        names, group = names + [rid], group + ks
    if group:
        jobs.append((", ".join(names), group))
    return [{"job": j, "name": n, "maps": ks} for j, (n, ks) in enumerate(jobs)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--places", default="", help="country or region codes, e.g. FR,US-CO")
    ap.add_argument("--only", default="", help="just these keys or OpenSkiMap ids")
    ap.add_argument("--rebuild", action="store_true", help="also maps that are already live")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--work", default="/tmp/work")
    ap.add_argument("--out", default="plan")
    a = ap.parse_args()
    split = lambda s: {x.strip() for x in s.split(",") if x.strip()}  # noqa: E731
    os.makedirs(a.work, exist_ok=True)
    os.makedirs(a.out, exist_ok=True)

    areas = survey(a.work)
    rows = sorted(([v["key"], i, v["name"], *place(v["props"]), *(round(q, 5) for q in v["box"]), len(v["lifts"])]
                   for i, v in areas.items()), key=lambda r: r[2].lower())
    with open(os.path.join(a.out, "ski_areas.json"), "w") as f:
        json.dump({"built": datetime.date.today().isoformat(),
                   "source": "OpenSkiMap (© OpenStreetMap contributors, ODbL)",
                   "columns": ["key", "id", "name", "country", "region", "countryName", "regionName",
                               "minLon", "minLat", "maxLon", "maxLat", "lifts"],
                   "areas": rows}, f, separators=(",", ":"), ensure_ascii=False)
    todo = choose(areas, split(a.places), split(a.only), set(r2.live()), a.rebuild, a.limit)
    print(f"{len(areas)} ski areas, {len(todo)} maps to build", flush=True)

    path, countries = write_nets(todo, areas, a.work, a.out)
    maps = {areas[i]["key"]: {
        "id": i, "name": areas[i]["name"], "region": place(areas[i]["props"])[1] or None,
        "convention": areas[i]["conv"] or "europe", "countries": sorted(countries[i]),
        "bounds": [round(q, 5) for q in areas[i]["box"]], "osmBox": bounds_of(path[i], MARGIN_KM)} for i in todo}
    index = {"features": []}
    if maps:
        osm_extract._get(osm_extract.INDEX, os.path.join(a.work, "geofabrik.json"))
        index = json.load(open(os.path.join(a.work, "geofabrik.json")))
    files = osm_extract.regions_for({k: m["osmBox"] for k, m in maps.items()}, index)
    jobs = share(maps, files)
    if max(len(jobs), len(files)) > 256:
        raise SystemExit(f"{len(jobs)} jobs, {len(files)} files; GitHub allows 256. Do fewer places at once.")
    with open(os.path.join(a.out, "jobs.json"), "w") as f:
        json.dump({"jobs": jobs, "maps": maps, "files": files}, f)
    for j in jobs:
        print(f"  {j['job']}: {j['name']}: {len(j['maps'])} maps", flush=True)
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a") as f:
            f.write("matrix=" + json.dumps([{"job": j["job"], "name": j["name"]} for j in jobs]) + "\n")
            f.write("files=" + json.dumps([{"id": i, "file": osm_extract.file_name(i)} for i in sorted(files)]) + "\n")


if __name__ == "__main__":
    main()
