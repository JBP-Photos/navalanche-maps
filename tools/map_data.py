#!/usr/bin/env python3
"""Offline 3D map data for one ski area, for the app's MapLibre map.

  * Elevation: AWS Terrain Tiles (Terrarium encoding), open data.
  * Features: OpenStreetMap (ODbL), cut out by osm_extract.py.
  * Fonts for labels: Noto Sans glyphs from MapLibre's demotiles (SIL OFL).

Writes map.pack (terrain tiles z10-14 and fonts, listed in map.pack.json),
contours.geojson (every 20 m, each 100 m marked), features.geojson and
meta.json.

Usage: map_data.py <key> <runs geojson> <out dir> <margin km> <osm json>
"""

import json
import math
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

TERRARIUM = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
UA = {"User-Agent": "Navalanche map builder (navalanche.app)"}


def fetch(url, data=None, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=UA)
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            print(f"  retry {url[:60]}: {e}")
            time.sleep(5 * (i + 1))


def bounds_of(geojson_path, margin_km):
    d = json.load(open(geojson_path))
    xs, ys = [], []

    def walk(c):
        if isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
        else:
            for k in c:
                walk(k)

    for f in d["features"]:
        if f.get("geometry"):
            walk(f["geometry"]["coordinates"])
    lat0 = (min(ys) + max(ys)) / 2
    dlat = margin_km / 110.54
    dlon = margin_km / (111.32 * math.cos(math.radians(lat0)))
    return [min(xs) - dlon, min(ys) - dlat, max(xs) + dlon, max(ys) + dlat]


def tile_xy(lon, lat, z):
    n = 2 ** z
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def tiles(bbox, z):
    x0, y1 = tile_xy(bbox[0], bbox[1], z)
    x1, y0 = tile_xy(bbox[2], bbox[3], z)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def get_dem(bbox, out, zooms=range(10, 15)):
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    def one(t):
        z, x, y = t
        p = os.path.join(out, "dem", str(z), str(x), f"{y}.png")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        data = fetch(TERRARIUM.format(z=z, x=x, y=y))
        with open(p, "wb") as f:
            f.write(data)

    todo = [(z, x, y) for z in zooms for x, y in tiles(bbox, z)]
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one, todo))
    print(f"DEM tiles fetched: {len(todo)}")


def heights(im):
    """Terrarium colours as metres, row by row."""
    import numpy as np  # noqa: PLC0415
    a = np.asarray(im, dtype=np.float32)
    return a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768


def contours(bbox, out, z=14, interval=20):
    """Mosaic the z tiles into a GeoTIFF, then gdal_contour."""
    from PIL import Image  # noqa: PLC0415

    ts = tiles(bbox, z)
    xs = sorted({t[0] for t in ts})
    ys = sorted({t[1] for t in ts})
    w, h = len(xs) * 256, len(ys) * 256
    mosaic = Image.new("RGB", (w, h))
    for x, y in ts:
        im = Image.open(os.path.join(out, "dem", str(z), str(x), f"{y}.png")).convert("RGB")
        mosaic.paste(im, ((x - xs[0]) * 256, (y - ys[0]) * 256))
    tmp = tempfile.mkdtemp()
    raw = os.path.join(tmp, "dem.bin")
    heights(mosaic).tofile(raw)
    # Web Mercator bounds of the mosaic.
    world = 20037508.342789244
    size = 2 * world / 2 ** z
    minx = -world + xs[0] * size
    maxy = world - ys[0] * size
    hdr = os.path.join(tmp, "dem.hdr")
    with open(hdr, "w") as f:
        f.write(f"ENVI\nsamples = {w}\nlines = {h}\nbands = 1\nheader offset = 0\n"
                "file type = ENVI Standard\ndata type = 4\ninterleave = bsq\nbyte order = 0\n")
    tif = os.path.join(tmp, "dem.tif")
    subprocess.check_call(["gdal_translate", "-q", "-of", "GTiff", "-a_srs", "EPSG:3857",
                           "-a_ullr", str(minx), str(maxy), str(minx + len(xs) * size),
                           str(maxy - len(ys) * size), raw, tif])
    # Light smoothing so contours don't zigzag on 10 m pixels.
    sm = os.path.join(tmp, "dem_s.tif")
    subprocess.check_call(["gdalwarp", "-q", "-r", "cubicspline", "-tr", "20", "20", tif, sm])
    shp = os.path.join(tmp, "c.geojson")
    subprocess.check_call(["gdal_contour", "-q", "-a", "ele", "-i", str(interval), sm, shp])
    final = os.path.join(out, "contours.geojson")
    if os.path.exists(final):
        os.remove(final)
    subprocess.check_call(["ogr2ogr", "-q", "-f", "GeoJSON", "-t_srs", "EPSG:4326",
                           "-simplify", "4", "-lco", "COORDINATE_PRECISION=5",
                           "-spat", *map(str, bbox), "-spat_srs", "EPSG:4326",
                           final, shp])
    # Mark index contours (every 100 m) and drop tiny rings.
    d = json.load(open(final))
    keep = []
    for f in d["features"]:
        ele = round(f["properties"]["ele"])
        coords = f["geometry"]["coordinates"]
        if len(coords) < 4:
            continue
        f["properties"] = {"ele": ele, "idx": 1 if ele % 100 == 0 else 0}
        keep.append(f)
    d["features"] = keep
    json.dump(d, open(final, "w"), separators=(",", ":"))
    print(f"Contours: {len(keep)} lines, {os.path.getsize(final) // 1024} KB")


def classify(t):
    if t.get("natural") in ("wood",) or t.get("landuse") == "forest":
        return "forest"
    if t.get("natural") == "water" or t.get("landuse") == "reservoir":
        return "water"
    if t.get("natural") in ("scree", "bare_rock", "glacier"):
        return "rock"
    if t.get("landuse") == "residential":
        return "residential"
    if "building" in t:
        return "building"
    if t.get("highway") in ("footway", "path", "pedestrian", "steps", "living_street", "cycleway", "bridleway"):
        return "path"  # drawn thin
    if "highway" in t:
        return "road"
    if "waterway" in t:
        return "stream"
    if t.get("natural") in ("peak", "saddle"):
        return "peak"
    if "place" in t:
        return "place"
    if t.get("amenity") == "parking":
        return "parking"
    if t.get("amenity") == "ski_school" or t.get("office") == "ski_school":
        return "ski_school"
    if t.get("amenity") == "toilets":
        return "toilets"
    if (t.get("amenity") in ("first_aid", "clinic", "doctors") or "healthcare" in t
            or t.get("emergency") in ("first_aid", "first_aid_kit", "mountain_rescue", "ambulance_station")):
        return "first_aid"
    if "shop" in t:
        return "shop"
    if "amenity" in t:
        return "food"
    if t.get("aerialway") == "station":
        return "station"
    return None


AREAS = {"forest", "water", "rock", "residential", "building", "parking"}


def features_from(elements):
    feats = []
    for el in elements:
        t = el.get("tags", {})
        kind = classify(t)
        if kind is None:
            continue
        props = {"kind": kind}
        if t.get("name"):
            props["name"] = t["name"]
        if t.get("ele"):
            props["ele"] = t["ele"]
        if kind in ("road", "path"):
            props["class"] = t["highway"]
        # Step-free places.
        if kind in ("food", "toilets", "first_aid", "shop", "parking") and t.get("wheelchair"):
            props["wheelchair"] = t["wheelchair"]
        if kind == "food":
            props["amenity"] = t["amenity"]
        if kind == "shop":
            props["shop"] = t["shop"]
        r5 = lambda v: round(v, 6)  # noqa: E731
        if el["type"] == "node":
            geom = {"type": "Point", "coordinates": [r5(el["lon"]), r5(el["lat"])]}
        elif el["type"] == "way":
            pts = [[r5(p["lon"]), r5(p["lat"])] for p in el.get("geometry", [])]
            if len(pts) < 2:
                continue
            if kind in AREAS and pts[0] == pts[-1] and len(pts) >= 4:
                geom = {"type": "Polygon", "coordinates": [pts]}
            elif kind in ("food", "station", "toilets", "first_aid", "shop"):
                geom = {"type": "Point", "coordinates": pts[0]}
            elif kind in AREAS:
                continue
            else:
                geom = {"type": "LineString", "coordinates": pts}
        else:  # relation: outer rings as polygons (forests, lakes)
            rings = []
            for m in el.get("members", []):
                if m.get("role") != "outer" or "geometry" not in m:
                    continue
                pts = [[r5(p["lon"]), r5(p["lat"])] for p in m["geometry"]]
                if len(pts) >= 4 and pts[0] == pts[-1]:
                    rings.append([pts])
            if not rings:
                continue
            geom = {"type": "MultiPolygon", "coordinates": rings}
        feats.append({"type": "Feature", "properties": props, "geometry": geom})
        # Toilets or first aid mapped on a building: a point as well.
        if kind == "building" and geom["type"] == "Polygon":
            poi = classify({k: v for k, v in t.items() if k != "building"})
            if poi in ("toilets", "first_aid", "shop", "food"):
                ring = geom["coordinates"][0][:-1]
                c = [r5(sum(q[0] for q in ring) / len(ring)), r5(sum(q[1] for q in ring) / len(ring))]
                pp = {"kind": poi, **({"name": t["name"]} if t.get("name") else {})}
                if poi == "food":
                    pp["amenity"] = t["amenity"]
                if poi == "shop":
                    pp["shop"] = t["shop"]
                feats.append({"type": "Feature", "properties": pp, "geometry": {"type": "Point", "coordinates": c}})
    return feats


def clip_to(bbox, raw, path):
    # Mended first: clipping drops an outline that crosses itself without
    # saying so, and gives up on the whole map if it's the last one.
    mended = raw + ".mended.geojson"
    subprocess.check_call(["ogr2ogr", "-q", "-f", "GeoJSON", "-makevalid", mended, raw])
    subprocess.check_call(["ogr2ogr", "-q", "-f", "GeoJSON", "-clipsrc", *map(str, bbox),
                           "-lco", "COORDINATE_PRECISION=6", path, mended])
    os.remove(mended)


def features(bbox, out, elements):
    feats = features_from(json.load(open(elements))["elements"])
    path = os.path.join(out, "features.geojson")
    raw = path + ".raw.geojson"
    json.dump({"type": "FeatureCollection", "features": feats}, open(raw, "w"),
              separators=(",", ":"))
    # Clip to the terrain area: anything outside would float at sea level.
    if os.path.exists(path):
        os.remove(path)
    clip_to(bbox, raw, path)
    os.remove(raw)
    feats = json.load(open(path))["features"]
    counts = {}
    for f in feats:
        counts[f["properties"]["kind"]] = counts.get(f["properties"]["kind"], 0) + 1
    print(f"Features: {counts}, {os.path.getsize(path) // 1024} KB")


FONT_URL = "https://raw.githubusercontent.com/maplibre/demotiles/gh-pages/font/{font}/{range}.pbf"


def fonts(out):
    for font in ("Noto Sans Regular", "Noto Sans Bold"):
        for rng in ("0-255", "256-511", "8192-8447"):
            p = os.path.join(out, "fonts", font, f"{rng}.pbf")
            if os.path.exists(p):
                continue
            os.makedirs(os.path.dirname(p), exist_ok=True)
            try:
                data = fetch(FONT_URL.format(font=urllib.parse.quote(font), range=rng), tries=2)
            except Exception as e:  # noqa: BLE001
                print(f"  font {font} {rng} skipped: {e}")
                continue
            with open(p, "wb") as f:
                f.write(data)
    print("Fonts fetched")


def pack(out):
    """Bundle dem/ and fonts/ into one file the app serves from memory:
    Flutter assets can't list thousands of tiles in nested folders.
    map.pack + map.pack.json ({path: [offset, length]})."""
    import shutil  # noqa: PLC0415

    index, off = {}, 0
    with open(os.path.join(out, "map.pack"), "wb") as f:
        for sub in ("dem", "fonts"):
            root = os.path.join(out, sub)
            for dirpath, _, files in sorted(os.walk(root)):
                for name in sorted(files):
                    p = os.path.join(dirpath, name)
                    rel = os.path.relpath(p, out).replace(os.sep, "/")
                    data = open(p, "rb").read()
                    f.write(data)
                    index[rel] = [off, len(data)]
                    off += len(data)
            shutil.rmtree(root)
    json.dump(index, open(os.path.join(out, "map.pack.json"), "w"), separators=(",", ":"))
    print(f"Packed {len(index)} files, {off // 1024} KB")


def elevation_credit(bbox):
    """AWS Terrain Tiles mix sources by place: USGS 3DEP in the US, EU-DEM
    (Copernicus, which asks for a credit) and SRTM in Europe."""
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    if -170 < cx < -50 and 18 < cy < 72:
        return "Elevation: AWS Terrain Tiles (USGS 3DEP)"
    if -32 < cx < 45 and 34 < cy < 72:
        return ("Elevation: AWS Terrain Tiles (EU-DEM, SRTM; produced using "
                "Copernicus data and information funded by the European Union)")
    return "Elevation: AWS Terrain Tiles (SRTM and others)"


def main():
    import urllib.parse  # noqa: F401,PLC0415

    resort, runs, out = sys.argv[1], sys.argv[2], sys.argv[3]
    margin = float(sys.argv[4]) if len(sys.argv) > 4 else 1.5
    os.makedirs(out, exist_ok=True)
    bbox = bounds_of(runs, margin)
    print(f"{resort}: bbox {bbox}")
    get_dem(bbox, out)
    contours(bbox, out)
    features(bbox, out, sys.argv[5])
    fonts(out)
    meta = {
        "resort": resort,
        "bounds": bbox,
        "center": [(bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2],
        "dem": {"encoding": "terrarium", "minzoom": 10, "maxzoom": 14},
        "built": time.strftime("%Y-%m-%d"),
        "attribution": elevation_credit(bbox) +
                       " · Map data © OpenStreetMap contributors, OpenSkiMap",
    }
    json.dump(meta, open(os.path.join(out, "meta.json"), "w"), indent=1)
    pack(out)


if __name__ == "__main__":
    import urllib.parse  # noqa: F401

    main()
