"""Where the finished maps go: Cloudflare R2, served at maps.navalanche.app.

  r2.py list <folder>   add the maps a run uploaded to the list phones read
  r2.py check           download every listed map and open it

A map is uploaded first and listed after, so the list never names one that
isn't there. Writing needs R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY.
"""

import datetime
import glob
import io
import json
import os
import sys
import urllib.request
import zipfile

ACCOUNT = "08224ca7bc7d697b519ac4f5da000475"
BUCKET = "navalanche-maps"
PUBLIC = "https://maps.navalanche.app/packs"
UA = {"User-Agent": "Navalanche map builder (navalanche.app)"}


def client():
    import boto3  # noqa: PLC0415
    return boto3.client("s3", endpoint_url=f"https://{ACCOUNT}.r2.cloudflarestorage.com", region_name="auto",
                        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
                        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip())


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=600) as r:
        return r.read()


def live():
    """The maps phones can download now."""
    return json.loads(get(f"{PUBLIC}/index.json?t={datetime.datetime.now().timestamp():.0f}"))["packs"]


def check_zip(key, data):
    """The app refuses a map without these; so does this."""
    z = zipfile.ZipFile(io.BytesIO(data))
    if z.testzip() is not None:
        raise ValueError(f"{key}: damaged zip")
    names = set(z.namelist())
    if not {"pack.json", f"{key}.geojson", "map/map.pack", "map/map.pack.json", "map/features.geojson",
            "map/contours.geojson"} <= names:
        raise ValueError(f"{key}: part of the map is missing")
    if json.loads(z.read("pack.json"))["key"] != key:
        raise ValueError(f"{key}: another map's pack.json")


def upload(key, path, s3):
    data = open(path, "rb").read()
    check_zip(key, data)
    # The app asks for <key>.zip?v=<version>, so a copy can be kept for good.
    s3.put_object(Bucket=BUCKET, Key=f"packs/{key}.zip", Body=data, ContentType="application/zip",
                  CacheControl="public, max-age=31536000, immutable")


def add_to_list(entries, s3):
    """Merged into what's there, so building one country keeps the rest."""
    obj = json.loads(s3.get_object(Bucket=BUCKET, Key="packs/index.json")["Body"].read())
    wrong = []
    for key, info in sorted(entries.items()):
        size = s3.head_object(Bucket=BUCKET, Key=f"packs/{key}.zip")["ContentLength"]
        if size != info["size"]:
            wrong.append(f"{key} ({size} bytes stored, {info['size']} built)")
            continue
        obj["packs"][key] = info
    obj["updated"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    s3.put_object(Bucket=BUCKET, Key="packs/index.json", Body=json.dumps(obj, separators=(",", ":")).encode(),
                  ContentType="application/json", CacheControl="no-cache")
    print(f"{len(entries) - len(wrong)} added, {len(obj['packs'])} maps listed", flush=True)
    if wrong:
        raise SystemExit("Not listed: " + ", ".join(wrong))


def check():
    bad, maps = 0, live()
    for k, v in maps.items():
        try:
            data = get(f"{PUBLIC}/{k}.zip?v={v['version']}")
            if len(data) != v["size"]:
                raise ValueError(f"{len(data)} bytes, {v['size']} listed")
            check_zip(k, data)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"!! {k}: {e}", flush=True)
    print(f"{len(maps)} maps, {bad} bad", flush=True)
    if bad or not maps:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["list"]:
        found = {}
        for p in glob.glob(os.path.join(sys.argv[2], "**", "*.entry.json"), recursive=True):
            found[os.path.basename(p)[:-len(".entry.json")]] = json.load(open(p))
        if found:
            add_to_list(found, client())
        else:
            print("Nothing new to list")
    elif sys.argv[1:2] == ["check"]:
        check()
    else:
        raise SystemExit(__doc__)
