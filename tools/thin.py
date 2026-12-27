#!/usr/bin/env python3
"""Leaves out what's far from any lift or run: the finest terrain, buildings,
paths and contours in the valleys between resorts, and text OpenSkiMap repeats
on every run. The coarser terrain stays, so there are no holes.

  thin.py <out folder> <key> ...   published maps, uploaded again
  thin.py --dry-run <key> ...      just says what it would save
"""

import datetime
import io
import json
import math
import os
import sys
import zipfile

import r2

KM = 2.0
FINE = 13                                   # terrain from this zoom up
KEEP = {"road", "place", "peak"}            # to find your way between resorts
REPEATED = ("skiAreas", "viewportHint", "elevationProfile", "places")  # the app reads none of them
CELL = 0.25


def pts(c):
    if not c:
        return
    if isinstance(c[0], (int, float)):
        yield c
    else:
        for k in c:
            yield from pts(k)


def nearby(features, km=KM):
    """A test for being within km of any lift or run."""
    on = [p for f in features for p in pts(f["geometry"].get("coordinates"))]
    lat = sum(p[1] for p in on) / len(on)
    dx, dy = CELL / (111.32 * math.cos(math.radians(lat))), CELL / 110.54
    at = lambda p: (math.floor(p[0] / dx), math.floor(p[1] / dy))  # noqa: E731
    r = math.ceil(km / CELL)
    ring = [(a, b) for a in range(-r, r + 1) for b in range(-r, r + 1) if a * a + b * b <= r * r]
    # Along the line too: a lift can have only its two ends.
    cells = set()
    for f in features:
        g = f["geometry"]
        lines = {"LineString": [g.get("coordinates")], "MultiLineString": g.get("coordinates"),
                 "Polygon": g.get("coordinates")}.get(g["type"]) or [list(pts(g.get("coordinates")))]
        for line in lines:
            for p, q in zip(line, line[1:] or line):
                n = max(1, math.ceil(max(abs(p[0] - q[0]) / dx, abs(p[1] - q[1]) / dy)))
                cells |= {at((p[0] + (q[0] - p[0]) * i / n, p[1] + (q[1] - p[1]) * i / n)) for i in range(n + 1)}
    near = {(x + a, y + b) for x, y in cells for a, b in ring}
    return lambda p: at(p) in near


def far_tile(ok, z, x, y):
    n = 2 ** z
    return not any(ok(((x + i / 6) / n * 360 - 180,
                       math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + j / 6) / n))))))
                   for i in range(7) for j in range(7))


def thin(data, version=None):
    old = zipfile.ZipFile(io.BytesIO(data))
    key = json.loads(old.read("pack.json"))["key"]
    net = json.loads(old.read(f"{key}.geojson"))
    ok = nearby(net["features"])
    for f in net["features"]:
        for k in REPEATED:
            f["properties"].pop(k, None)
    new = {f"{key}.geojson": net}
    for name in ("features", "contours"):
        d = json.loads(old.read(f"map/{name}.geojson"))
        d["features"] = [f for f in d["features"] if f["properties"].get("kind") in KEEP
                         or not f["geometry"].get("coordinates")
                         or any(ok(p) for p in pts(f["geometry"]["coordinates"]))]
        new[f"map/{name}.geojson"] = d
    pack, index, body, out = old.read("map/map.pack"), json.loads(old.read("map/map.pack.json")), bytearray(), {}
    for path, (at, size) in index.items():
        p = path.split(".")[0].split("/")
        if p[0] == "dem" and int(p[1]) >= FINE and far_tile(ok, *map(int, p[1:4])):
            continue
        out[path] = [len(body), size]
        body += pack[at:at + size]
    new["map/map.pack.json"] = out
    if version:
        new["pack.json"] = {**json.loads(old.read("pack.json")), "version": version}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in old.infolist():
            if i.filename == "map/map.pack":
                z.writestr(i.filename, bytes(body))
            elif i.filename in new:
                z.writestr(i.filename, json.dumps(new[i.filename], separators=(",", ":"), ensure_ascii=False))
            else:
                z.writestr(i.filename, old.read(i.filename))
    return buf.getvalue()


def main():
    args = sys.argv[1:]
    dry = args[0] == "--dry-run"
    folder, keys = args[0], args[1:]
    maps, s3 = r2.live(), None if dry else r2.client()
    if not dry:
        os.makedirs(folder, exist_ok=True)
    for key in keys:
        v = maps[key]
        data = r2.get(f"{r2.PUBLIC}/{key}.zip?v={v['version']}")
        version = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M")
        small = thin(data, version)
        r2.check_zip(key, small)
        print(f"{key}: {len(data) / 1e6:.1f} MB to {len(small) / 1e6:.1f} MB", flush=True)
        if dry:
            continue
        path = os.path.join(folder, key + ".zip")
        with open(path, "wb") as f:
            f.write(small)
        r2.upload(key, path, s3)
        os.remove(path)
        with open(os.path.join(folder, key + ".entry.json"), "w") as f:
            json.dump({**v, "version": version, "size": len(small)}, f)


if __name__ == "__main__":
    main()
