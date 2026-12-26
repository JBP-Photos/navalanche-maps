#!/usr/bin/env python3
"""Can you get about on a published map using only its lifts and runs?

  route.py <key> name=lon,lat name=lon,lat ...   there and back between each

Lifts go up, runs go down, and you can cross between any two within 40 m.
"""

import collections
import io
import json
import math
import sys
import zipfile

import r2


def network(features):
    pts, owner, nxt = [], [], collections.defaultdict(set)
    for n, f in enumerate(features):
        g = f["geometry"]
        lines = {"LineString": [g["coordinates"]], "MultiLineString": g["coordinates"]}.get(g["type"])
        area = lines is None
        if area:  # a run drawn as an area: cross it any way
            lines = g["coordinates"] if g["type"] == "Polygon" else [r for p in g["coordinates"] for r in p]
        for line in lines:
            for j, c in enumerate(line):
                i = len(pts)
                pts.append((c[0], c[1]))
                owner.append(n)
                if j:
                    nxt[i - 1].add(i)
                    if area or f["properties"].get("oneway") is False:
                        nxt[i].add(i - 1)
    k = math.cos(math.radians(sum(p[1] for p in pts) / len(pts)))
    xy = [(x * 111320 * k, y * 110540) for x, y in pts]
    grid = collections.defaultdict(list)
    for i, (x, y) in enumerate(xy):
        grid[int(x // 40), int(y // 40)].append(i)
    # Lifts only at their ends: you can't step off half way up.
    end = set()
    for i in range(len(pts)):
        lift = features[owner[i]]["properties"].get("type") == "lift"
        if not lift or i == 0 or i == len(pts) - 1 or owner[i - 1] != owner[i] or owner[i + 1] != owner[i]:
            end.add(i)
    for i in end:
        x, y = xy[i]
        for a in (-1, 0, 1):
            for b in (-1, 0, 1):
                for j in grid[int(x // 40) + a, int(y // 40) + b]:
                    if j in end and owner[j] != owner[i] and math.dist(xy[i], xy[j]) <= 40:
                        nxt[i].add(j)
    return pts, owner, nxt, k


def way(net, features, a, b):
    pts, owner, nxt, k = net
    near = lambda p, r: {i for i, q in enumerate(pts)  # noqa: E731
                         if math.hypot((q[0] - p[0]) * 111320 * k, (q[1] - p[1]) * 110540) < r}
    came = dict.fromkeys(near(a, 500))
    goal, queue = near(b, 500), collections.deque(came)
    while queue:
        i = queue.popleft()
        if i in goal:
            names = []
            while i is not None:
                p = features[owner[i]]["properties"]
                n = p.get("name") or ("a lift" if p.get("type") == "lift" else "a run")
                if not names or names[-1] != n:
                    names.append(n)
                i = came[i]
            return names[::-1]
        for j in nxt[i]:
            if j not in came:
                came[j] = i
                queue.append(j)
    return None


def main():
    key = sys.argv[1]
    v = r2.live()[key]["version"]
    data = r2.get(f"{r2.PUBLIC}/{key}.zip?v={v}")
    r2.check_zip(key, data)
    z = zipfile.ZipFile(io.BytesIO(data))
    features = json.loads(z.read(f"{key}.geojson"))["features"]
    kinds = collections.Counter(f["properties"].get("type") for f in features)
    seen = collections.Counter(f["properties"]["kind"] for f in json.loads(z.read("map/features.geojson"))["features"])
    print(f"{key} {v}: {dict(kinds)}; {dict(seen)}")
    for f in features:
        p = f["properties"]
        if p.get("type") == "lift" and p.get("liftType") in ("gondola", "cable_car", "funicular", "railway"):
            print(f"  {p.get('name')}: {p['liftType']}, oneway {p.get('oneway')}")
    net = network(features)
    places = [(a.split("=")[0], tuple(map(float, a.split("=")[1].split(",")))) for a in sys.argv[2:]]
    bad = 0
    for i, (na, a) in enumerate(places):
        for nb, b in places[i + 1:]:
            for m, p, n, q in ((na, a, nb, b), (nb, b, na, a)):
                w = way(net, features, p, q)
                bad += w is None
                print(f"{m} to {n}: " + (" > ".join(w) if w else "NO WAY FOUND"))
    if bad:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
