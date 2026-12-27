#!/usr/bin/env python3
"""size.py <key> [km]: what a published map's size is made of, and how much of
it is further than [km] from any lift or run."""

import io
import json
import math
import sys
import zipfile
import zlib

import r2


def main():
    key, km = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
    v = r2.live()[key]
    z = zipfile.ZipFile(io.BytesIO(r2.get(f"{r2.PUBLIC}/{key}.zip?v={v['version']}")))
    for i in z.infolist():
        print(f"{i.filename}: {i.compress_size / 1e6:.1f} MB ({i.file_size / 1e6:.1f} unpacked)")

    import collections  # noqa: PLC0415
    net = json.loads(z.read(f"{key}.geojson"))["features"]
    size = lambda x: len(json.dumps(x, separators=(",", ":")))  # noqa: E731
    props = collections.Counter()
    for f in net:
        props["geometry"] += size(f["geometry"])
        for k, x in f["properties"].items():
            props[k] += size(x)
    print("runs and lifts:", len(net), ", ".join(f"{k} {n / 1e6:.1f} MB" for k, n in props.most_common(6)))
    for f in sorted(net, key=size, reverse=True)[:3]:
        print(f"  biggest MB: {f['properties'].get('type')} {f['properties'].get('name')} {size(f) / 1e6:.2f}")

    def pts(c):
        if not c:
            return
        if isinstance(c[0], (int, float)):
            yield c
        else:
            for k in c:
                yield from pts(k)

    # Cells of about 250 m that are within km of a lift or run.
    runs = [p for f in json.loads(z.read(f"{key}.geojson"))["features"] for p in pts(f["geometry"]["coordinates"])]
    lat = sum(p[1] for p in runs) / len(runs)
    dx, dy = 0.25 / (111.32 * math.cos(math.radians(lat))), 0.25 / 110.54
    on = {(int(p[0] / dx), int(p[1] / dy)) for p in runs}
    r = math.ceil(km / 0.25)
    ring = [(a, b) for a in range(-r, r + 1) for b in range(-r, r + 1) if a * a + b * b <= r * r]
    near = {(x + a, y + b) for x, y in on for a, b in ring}
    ok = lambda p: (int(p[0] / dx), int(p[1] / dy)) in near  # noqa: E731

    index = json.loads(z.read("map/map.pack.json"))
    index = index.get("files", index)
    by = {}
    for name, (_, size, *_) in index.items():
        parts = name.replace(".png", "").split("/")
        if parts[0] != "dem":
            by.setdefault("fonts etc", [0, 0, 0, 0])[0] += size
            continue
        zz, x, y = map(int, parts[1:4])
        n = 2 ** zz
        lonlat = [((x + i / 4) / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + j / 4) / n)))))
                  for i in range(5) for j in range(5)]
        b = by.setdefault(f"terrain z{zz}", [0, 0, 0, 0])
        b[0] += size
        b[1] += 1
        if not any(ok(p) for p in lonlat):
            b[2] += size
            b[3] += 1
    for k, b in sorted(by.items()):
        print(f"{k}: {b[0] / 1e6:.1f} MB, {b[1]} tiles; far away {b[2] / 1e6:.1f} MB, {b[3]} tiles")
    for name in ("features", "contours"):
        feats = json.loads(z.read(f"map/{name}.geojson"))["features"]
        far = [f for f in feats if not any(ok(p) for p in pts(f["geometry"].get("coordinates") or []))]
        size = lambda fs: len(zlib.compress(json.dumps(fs, separators=(",", ":")).encode())) / 1e6  # noqa: E731
        print(f"{name}: {len(feats)}, {size(feats):.1f} MB; far away {len(far)}, {size(far):.1f} MB")


if __name__ == "__main__":
    main()
