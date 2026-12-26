#!/usr/bin/env python3
"""fetch.py <country file id> [plan] [out]: one country file, cut down to the
parts near this run's resorts, for every machine that needs it."""

import json
import os
import sys

import osm_extract

if __name__ == "__main__":
    rid, folder, out = (sys.argv[1:] + ["plan", "cuts"][len(sys.argv) - 2:])[:3]
    p = json.load(open(os.path.join(folder, "jobs.json")))
    url, keys = p["files"][rid]
    osm_extract.fetch(rid, url, {k: tuple(p["maps"][k]["osmBox"]) for k in keys}, out)
