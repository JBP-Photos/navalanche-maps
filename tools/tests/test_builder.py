"""python3 -m unittest discover tools/tests"""

import io
import json
import math
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

import osmium

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import map_data  # noqa: E402
import osm_extract  # noqa: E402
import plan  # noqa: E402
import r2  # noqa: E402
import thin  # noqa: E402


class _O:
    def __init__(self, id, **kw):  # noqa: A002
        self.id, self.version, self.visible, self.changeset, self.uid = id, 1, True, 1, 1
        self.user, self.timestamp = "t", "2026-01-01T00:00:00Z"
        self.__dict__.update(kw)


def write(path, nodes, ways, rels):
    w = osmium.SimpleWriter(path)
    for i, (lon, lat, t) in nodes.items():
        w.add_node(_O(i, location=(lon, lat), tags=t))
    for i, (ns, t) in ways.items():
        w.add_way(_O(i, nodes=ns, tags=t))
    for i, (ms, t) in rels.items():
        w.add_relation(_O(i, members=ms, tags=t))
    w.close()


def sq(w, s, e, n):
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def region(i, g, parent=None):
    return {"geometry": g, "properties": {"id": i, "parent": parent, "urls": {"pbf": i}}}


class Extract(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        nodes = {
            1: (6.90, 45.45, {"amenity": "restaurant", "name": "La Haut", "wheelchair": "yes"}),
            2: (6.91, 45.46, {"natural": "peak", "name": "Pic", "ele": "3000"}),
            3: (8.00, 47.00, {"amenity": "restaurant", "name": "Far away"}),
            4: (6.92, 45.45, {"highway": "crossing"}),
            10: (6.900, 45.450, {}), 11: (6.901, 45.450, {}), 12: (6.901, 45.451, {}), 13: (6.900, 45.451, {}),
            20: (6.88, 45.44, {}), 21: (6.93, 45.44, {}), 22: (6.93, 45.47, {}), 23: (6.88, 45.47, {}),
        }
        ways = {
            100: ([10, 11, 12, 13, 10], {"building": "yes", "amenity": "toilets"}),
            101: ([10, 12], {"highway": "footway"}),
            102: ([10, 12], {"highway": "proposed"}),
            103: ([20, 21, 22, 23, 20], {}),                     # a forest's outline, untagged
        }
        rels = {200: ([("w", 103, "outer")], {"type": "multipolygon", "landuse": "forest", "name": "Bois"})}
        self.a = os.path.join(self.d, "a.osm.pbf")
        write(self.a, nodes, ways, rels)
        # The neighbouring country's file has some of the same things.
        self.b = os.path.join(self.d, "b.osm.pbf")
        write(self.b, {1: nodes[1], 5: (6.93, 45.45, {"shop": "sports"})}, {}, {})

    def elements(self, box=(6.87, 45.43, 6.95, 45.48), **pbfs):
        return json.load(open(self.run_({"x": box}, **pbfs)["x"]))["elements"]

    def run_(self, boxes, **pbfs):
        return osm_extract.extract(boxes, self.d, {i: (osm_extract.cut(p, boxes), list(boxes)) for i, p in pbfs.items()})

    def test_right_things_and_no_doubles_across_a_border(self):
        els = self.elements(a=self.a, b=self.b)
        self.assertEqual(sorted((e["type"], e["id"]) for e in els),
                         [("node", 1), ("node", 2), ("node", 5), ("relation", 200), ("way", 100), ("way", 101)])
        self.assertEqual(len(next(e for e in els if e["type"] == "relation")["members"][0]["geometry"]), 5)

    def test_a_forest_all_round_a_small_hill_is_kept(self):
        els = self.elements(box=(6.9002, 45.4502, 6.9004, 45.4504), a=self.a)
        self.assertIn(("relation", 200), [(e["type"], e["id"]) for e in els])

    def test_as_map_features(self):
        feats = map_data.features_from(self.elements(a=self.a))
        self.assertEqual(sorted(f["properties"]["kind"] for f in feats),
                         ["building", "food", "forest", "path", "peak", "toilets"])
        self.assertEqual(next(f for f in feats if f["properties"]["kind"] == "food")["properties"]["wheelchair"], "yes")

    def test_smallest_files_only(self):
        # The file that ran the machine out of memory held several countries.
        idx = {"features": [region("europe", sq(0, 40, 20, 50)), region("dach", sq(4, 43, 15, 49), "europe"),
                            region("france", sq(5, 44, 6.85, 47), "europe"),
                            region("italy", sq(6.85, 44, 9, 47), "europe")]}
        r = osm_extract.regions_for({"both": (6.80, 45.6, 6.95, 45.7), "one": (6.6, 45.4, 6.8, 45.6)}, idx)
        self.assertEqual({k: v[1] for k, v in r.items()}, {"france": ["both", "one"], "italy": ["both"]})

    def test_overlapping_resorts_dont_cancel_out(self):
        a = self.run_({"x": (6.87, 45.43, 6.95, 45.48), "y": (6.88, 45.44, 6.96, 45.49)}, a=self.a)
        for p in a.values():
            self.assertIn(("node", 1), [(e["type"], e["id"]) for e in json.load(open(p))["elements"]])


class Get(unittest.TestCase):
    def test_asks_again_when_turned_away(self):
        tries, real = [], (osm_extract.urllib.request.urlopen, osm_extract.time.sleep)

        class Reply(io.BytesIO):
            headers = {"Content-Length": "4"}

        def urlopen(req, timeout):
            tries.append(1)
            if len(tries) == 1:
                raise OSError("Network is unreachable")
            return Reply(b"12" if len(tries) == 2 else b"1234")
        osm_extract.urllib.request.urlopen, osm_extract.time.sleep = urlopen, lambda s: None
        try:
            p = os.path.join(tempfile.mkdtemp(), "f")
            osm_extract._get("https://x", p)
        finally:
            osm_extract.urllib.request.urlopen, osm_extract.time.sleep = real
        self.assertEqual((len(tries), open(p).read()), (3, "1234"))


class Heights(unittest.TestCase):
    def test_metres(self):
        from PIL import Image  # noqa: PLC0415
        im = Image.new("RGB", (2, 1))
        im.putpixel((0, 0), (128, 0, 0))
        im.putpixel((1, 0), (139, 184, 128))
        self.assertEqual(map_data.heights(im).tolist(), [[0.0, 3000.5]])


def area(key, country, lifts, parts=None, i=None):
    return {"key": key, "lifts": set(range(lifts)), "parts": parts or [i or key],
            "props": {"places": [{"iso3166_1Alpha2": country, "iso3166_2": country + "-1"}]}}


class Plan(unittest.TestCase):
    areas = {"a": area("a", "FR", 5), "b": area("b", "IT", 9), "c": area("c", "FR", 1),
             "ab": area("ab", "FR", 14, ["a", "b"]), "k": area("breckenridge", "US", 35)}

    def test_live_maps_are_left_alone(self):
        self.assertEqual(plan.choose(self.areas, {"FR"}, set(), {"a"}), ["ab"])
        self.assertEqual(plan.choose(self.areas, {"FR"}, set(), {"a"}, rebuild=True), ["ab", "a"])
        self.assertEqual(plan.choose(self.areas, set(), {"a"}, {"a"}), ["a"])

    def test_a_linked_area_belongs_to_both_countries(self):
        self.assertEqual(plan.choose(self.areas, {"IT"}, set(), set()), ["ab", "b"])

    def test_breckenridge_is_never_replaced(self):
        self.assertEqual(plan.choose(self.areas, {"US"}, {"breckenridge"}, set(), rebuild=True), [])

    def test_every_map_in_one_job(self):
        maps = [f"m{i}" for i in range(100)]
        jobs = plan.share(maps, {"fr": ("", maps[:70]), "it": ("", maps[60:95]), "ad": ("", maps[95:97]),
                                 "li": ("", maps[97:])})
        self.assertEqual(sorted(k for j in jobs for k in j["maps"]), sorted(maps))
        self.assertTrue(all(len(j["maps"]) <= 30 for j in jobs))
        with self.assertRaises(SystemExit):
            plan.share(["x"], {})


@unittest.skipUnless(shutil.which("ogr2ogr"), "needs GDAL")
class Clip(unittest.TestCase):
    def test_an_outline_that_crosses_itself_doesnt_stop_the_map(self):
        d = tempfile.mkdtemp()
        poly = lambda kind, *rings: {"type": "Feature", "properties": {"kind": kind},  # noqa: E731
                                     "geometry": {"type": "Polygon", "coordinates": list(rings)}}
        bow = poly("forest", [[0, 0], [2, 2], [2, 0], [0, 2], [0, 0]], [[0.5, 0.2], [3, 1], [0.4, 1.7], [0.5, 0.2]])
        raw, out = os.path.join(d, "raw.geojson"), os.path.join(d, "out.geojson")
        with open(raw, "w") as f:
            json.dump({"type": "FeatureCollection", "features": [bow, poly("water", [[0, 0], [2, 0], [2, 2], [0, 0]])]}, f)
        map_data.clip_to((0.3, 0.3, 1.5, 1.5), raw, out)
        got = json.load(open(out))["features"]
        self.assertEqual([f["properties"]["kind"] for f in got], ["forest", "water"])
        self.assertTrue(all(0.29 < x < 1.51 for f in got for x, *_ in thin.pts(f["geometry"]["coordinates"])))


class Thin(unittest.TestCase):
    def test_far_detail_goes_and_the_rest_is_untouched(self):
        def tile(z, lon, lat):
            n = 2 ** z
            y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
            return f"dem/{z}/{int((lon + 180) / 360 * n)}/{int(y)}.png"
        near, far = (11.80, 46.50), (11.95, 46.50)
        tiles = {tile(z, *p): f"{z}{p}".encode() for z in (12, 14) for p in (near, far)}
        tiles["fonts/a/0-255.pbf"] = b"font"
        index, body = {}, b""
        for k, v in tiles.items():
            index[k] = [len(body), len(v)]
            body += v
        at = lambda kind, p: {"type": "Feature", "properties": {"kind": kind},  # noqa: E731
                              "geometry": {"type": "Point", "coordinates": list(p)}}
        # A lift with only its two ends: the middle still counts as near it.
        lift = {"type": "Feature", "properties": {"type": "lift", "id": "l", "stations": [1], "skiAreas": ["x" * 99]},
                "geometry": {"type": "LineString", "coordinates": [[11.76, 46.5, 1], [11.84, 46.5, 2]]}}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for k, v in {"pack.json": {"key": "k", "version": "1"}, "k.geojson": {"features": [lift]},
                         "map/features.geojson": {"features": [at("building", near), at("building", far),
                                                               at("place", far)]},
                         "map/contours.geojson": {"features": []}, "map/map.pack.json": index}.items():
                z.writestr(k, json.dumps(v))
            z.writestr("map/map.pack", body)
        data = thin.thin(buf.getvalue(), "2")
        r2.check_zip("k", data)
        z = zipfile.ZipFile(io.BytesIO(data))
        got, pack = json.loads(z.read("map/map.pack.json")), z.read("map/map.pack")
        self.assertEqual(set(tiles) - set(got), {tile(14, *far)})
        for k, (o, n) in got.items():
            self.assertEqual(pack[o:o + n], tiles[k])
        self.assertEqual([f["properties"]["kind"] for f in json.loads(z.read("map/features.geojson"))["features"]],
                         ["building", "place"])
        self.assertEqual(json.loads(z.read("k.geojson"))["features"][0]["properties"],
                         {"type": "lift", "id": "l", "stations": [1]})
        self.assertEqual(json.loads(z.read("pack.json"))["version"], "2")


class FakeS3:
    def __init__(self, kept):
        self.kept = kept

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.kept[Key])}

    def head_object(self, Bucket, Key):  # noqa: N803
        return {"ContentLength": len(self.kept[Key])}

    def put_object(self, Bucket, Key, Body, **kw):  # noqa: N803
        self.kept[Key] = Body


class List(unittest.TestCase):
    def test_keeps_the_rest_and_never_lists_a_wrong_one(self):
        s3 = FakeS3({"packs/index.json": b'{"packs": {"old": {"size": 1}}}', "packs/new.zip": b"1234",
                     "packs/bad.zip": b"12"})
        with self.assertRaises(SystemExit):
            r2.add_to_list({"new": {"size": 4}, "bad": {"size": 4}}, s3)
        self.assertEqual(sorted(json.loads(s3.kept["packs/index.json"])["packs"]), ["new", "old"])


if __name__ == "__main__":
    unittest.main()
