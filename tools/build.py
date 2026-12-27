#!/usr/bin/env python3
"""Builds one machine's share of the maps and uploads each as it's done.

  build.py <job> --files     which cut-down country files it needs
  build.py <job> [--plan plan] [--cuts cuts] [--out done] [--no-upload]

done/<key>.entry.json is what goes in the list for each map uploaded.
"""

import argparse
import concurrent.futures
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile

import osm_extract
import r2
import thin
from plan import MARGIN_KM

HERE = os.path.dirname(os.path.abspath(__file__))


def build(key, m, net, osm, work, version, zone):
    d = os.path.join(work, key)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    shutil.copy(net, os.path.join(d, f"{key}.geojson"))
    for attempt in range(2):
        shutil.rmtree(os.path.join(d, "map"), ignore_errors=True)
        r = subprocess.run([sys.executable, os.path.join(HERE, "map_data.py"), key, net, os.path.join(d, "map"),
                            str(MARGIN_KM), osm], capture_output=True, text=True)
        if r.returncode == 0:
            break
        time.sleep(10)
    else:
        raise RuntimeError((r.stdout + r.stderr)[-1500:])
    with open(os.path.join(d, "pack.json"), "w") as f:
        json.dump({"key": key, "id": m["id"], "name": m["name"], "region": m["region"], "convention": m["convention"],
                   "timeZone": zone, "countries": m["countries"], "version": version, "bounds": m["bounds"],
                   "attribution": "© OpenStreetMap contributors, OpenSkiMap"}, f, indent=1)
    z = os.path.join(work, f"{key}.zip")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(d):
            for fn in sorted(files):
                full = os.path.join(root, fn)
                zf.write(full, os.path.relpath(full, d))
    shutil.rmtree(d)
    with open(z, "rb") as f:
        small = thin.thin(f.read())
    with open(z, "wb") as f:
        f.write(small)
    return z


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("job", type=int)
    ap.add_argument("--plan", default="plan")
    ap.add_argument("--out", default="done")
    ap.add_argument("--work", default="/tmp/maps")
    ap.add_argument("--cuts", default="cuts")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--files", action="store_true")
    a = ap.parse_args()
    p = json.load(open(os.path.join(a.plan, "jobs.json")))
    mine = {k: p["maps"][k] for k in p["jobs"][a.job]["maps"]}
    files = {rid: (os.path.join(a.cuts, osm_extract.file_name(rid) + ".osm.pbf"), [k for k in keys if k in mine])
             for rid, (_, keys) in p["files"].items() if any(k in mine for k in keys)}
    if a.files:
        print("\n".join(osm_extract.file_name(r) for r in files))
        return
    # A file that couldn't be had: only the maps that need it wait for next time.
    short = {rid for rid, (path, _) in files.items() if not os.path.exists(path)}
    waiting = sorted({k for rid in short for k in files[rid][1]})
    if short:
        print(f"!! No {', '.join(sorted(short))}, so not built: {', '.join(waiting)}", flush=True)
    mine = {k: m for k, m in mine.items() if k not in waiting}
    files = {rid: (path, [k for k in ks if k in mine]) for rid, (path, ks) in files.items() if rid not in short}
    files = {rid: v for rid, v in files.items() if v[1]}
    os.makedirs(a.work, exist_ok=True)
    os.makedirs(a.out, exist_ok=True)
    s3 = None if a.no_upload else r2.client()
    if s3:
        r2.live()  # stops here, not an hour in, if there's a problem
        s3.head_object(Bucket=r2.BUCKET, Key="packs/index.json")

    t0 = time.time()
    osm = osm_extract.extract({k: tuple(m["osmBox"]) for k, m in mine.items()}, os.path.join(a.work, "osm"), files)
    print(f"Country files done in {time.time() - t0:.0f} s", flush=True)

    from timezonefinder import TimezoneFinder  # noqa: PLC0415
    tz = TimezoneFinder()
    zones = {k: tz.timezone_at(lng=(m["bounds"][0] + m["bounds"][2]) / 2,
                               lat=(m["bounds"][1] + m["bounds"][3]) / 2) or "UTC" for k, m in mine.items()}

    def one(key):
        t = time.time()
        version = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M")
        z = build(key, mine[key], os.path.join(a.plan, "nets", f"{key}.geojson"), osm[key], a.work, version, zones[key])
        size = os.path.getsize(z)
        r2.check_zip(key, open(z, "rb").read())
        if s3:
            r2.upload(key, z, s3)
            os.remove(z)
        # Written last: a map is only listed once it's really there.
        tmp = os.path.join(a.out, f"{key}.part")
        with open(tmp, "w") as f:
            json.dump({"id": mine[key]["id"], "name": mine[key]["name"], "version": version, "size": size}, f)
        os.replace(tmp, os.path.join(a.out, f"{key}.entry.json"))
        os.remove(osm[key])
        print(f"{key}: {size / 1e6:.1f} MB in {time.time() - t:.0f} s", flush=True)

    failed = list(waiting)
    with concurrent.futures.ThreadPoolExecutor(os.cpu_count() or 2) as ex:
        jobs = {ex.submit(one, k): k for k in mine}
        for f in concurrent.futures.as_completed(jobs):
            if f.exception():
                failed.append(jobs[f])
                print(f"!! {jobs[f]}: {f.exception()}", flush=True)
    print(f"{len(mine) + len(waiting) - len(failed)} of {len(mine) + len(waiting)} maps in {(time.time() - t0) / 60:.0f} min", flush=True)
    if failed:
        raise SystemExit("Not built: " + ", ".join(failed))


if __name__ == "__main__":
    main()
