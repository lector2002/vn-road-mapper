"""Score the flood-risk layer against public flood maps of Vietnam.

    python -m tools.floodcheck fetch output/flood                          # EMS, UNOSAT, surface water, elevation
    python -m tools.floodcheck ways vietnam-latest.osm.pbf output/flood    # OSM roads inside the EMS areas
    python -m tools.floodcheck build output/flood                          # flood_ways.csv: layers + what flooded
    python -m tools.floodcheck score output/flood/flood_ways.csv

Truth is the flooded area Copernicus EMS mapped in each area of interest (every map of it, merged). The layers
only use flood maps made before that flood. Needs `pip install -r requirements-flood.txt`.
"""
import argparse
import csv
import glob
import hashlib
import json
import math
import re
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from pipeline.flood.risk import FEATURES, RISKS, ROADS, Grid, along_m, at, auc, relative_height, risk, samples, way_features

EMS_API = "https://rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations/?code="
HDX_API = "https://data.humdata.org/api/3/action/package_search?fq=organization:unosat&rows=200&q=viet%20nam%20water"
GSW = "https://storage.googleapis.com/global-surface-water/downloads2021/occurrence/occurrence_{}v1_4_2021.tif"
GSW_TILES = ["100E_30N", "100E_20N", "100E_10N", "110E_20N"]
DEM = "https://copernicus-dem-30m.s3.amazonaws.com/{0}/{0}.tif"
# Global Flood Database v1.4 (Tellman et al. 2021): 913 MODIS flood events 2000-2018, 250 m, one zip per event.
GFD = "https://storage.googleapis.com/gfd_v1_4/"
GFD_LIST = "https://storage.googleapis.com/storage/v1/b/gfd_v1_4/o?maxResults=1000&fields=nextPageToken,items(name)"
VIETNAM = (102.1, 8.4, 109.5, 23.5)
# Copernicus EMS flood activations in Vietnam with published maps; the first two are fitted on, the last scored.
EVENTS = {"EMSR754": ("2024-09-09", "dev"), "EMSR844": ("2025-10-08", "dev"), "EMSR848": ("2025-10-29", "test")}
RES = 1e-4  # degrees, about 11 m, for burning flood polygons
REL_RADIUS_M = 500
FLOODED_SAMPLES = 2  # about 25-50 m of road under water
RULES = {"history": 0.2, "gfd": 0.1, "rel": -1.0, "z": 5.0, "water": 50}
WAY_FIELDS = ["way_id", "highway", "surface", "bridge", "name", "coords"]
ROW_FIELDS = ["event", "aoi", "split", "way_id", "highway", "length_m"] + FEATURES + ["flooded_share", "flooded"]


def get(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "vn-road-mapper/0.1"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        Path(path).write_bytes(resp.read())


def fetch(out):
    out = Path(out)
    jobs = []
    for code in EVENTS:
        (out / "ems").mkdir(parents=True, exist_ok=True)
        get(EMS_API + code, out / "ems" / f"{code}.json")
        for aoi in json.loads((out / "ems" / f"{code}.json").read_text())["results"][0]["aois"]:
            for p in aoi["products"]:
                if p["type"] == "DEL" and p["version"]["statusCode"] == "F":
                    jobs.append((p["downloadPath"], out / "ems" / p["downloadPath"].rsplit("/", 1)[1]))
    (out / "unosat").mkdir(exist_ok=True)
    get(HDX_API, out / "unosat" / "hdx.json")
    for p in json.loads((out / "unosat" / "hdx.json").read_text())["result"]["results"]:
        if "viet" in (p["name"] + p["title"]).lower():
            (out / "unosat" / p["name"]).mkdir(exist_ok=True)
            jobs += [(r["url"], out / "unosat" / p["name"] / r["url"].rsplit("/", 1)[1])
                     for r in p["resources"] if r["format"] == "SHP"]
    (out / "gsw").mkdir(exist_ok=True)
    jobs += [(GSW.format(t), out / "gsw" / GSW.format(t).rsplit("/", 1)[1]) for t in GSW_TILES]
    (out / "dem").mkdir(exist_ok=True)
    for la, lo in sorted({t for a in load_ems(out, polygons=False) for t in tiles(a["bounds"])}):
        name = f"Copernicus_DSM_COG_10_N{la:02d}_00_E{lo:03d}_00_DEM"
        jobs.append((DEM.format(name), out / "dem" / f"{name}.tif"))
    (out / "gfd").mkdir(exist_ok=True)
    jobs += [(GFD + name, out / "gfd" / name) for name in gfd_events_near(VIETNAM, out / "gfd" / "events.json")]
    jobs = list({str(p): (u, p) for u, p in jobs if not Path(p).exists()}.values())
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda j: get(*j), jobs))
    import zipfile
    for z in glob.glob(str(out / "unosat" / "*" / "*.zip")) + glob.glob(str(out / "ems" / "*.zip")):
        with zipfile.ZipFile(z) as f:
            f.extractall(Path(z).with_suffix(""))


def gfd_events_near(bounds, cache):
    """Names of the Global Flood Database event zips whose map overlaps `bounds`, read from each map's header.
    Events mapped in several tiles (23 large floods, none in Southeast Asia) are skipped. The list is cached only
    when every header was read, so an event lost to a network error is tried again on the next fetch."""
    import rasterio
    if Path(cache).exists():
        return json.loads(Path(cache).read_text())
    names, token = [], ""
    while True:
        page = json.loads(urllib.request.urlopen(GFD_LIST + (f"&pageToken={token}" if token else ""), timeout=60).read())
        names += [i["name"] for i in page.get("items", []) if i["name"].endswith(".zip")]
        if not (token := page.get("nextPageToken")):
            break

    def box(name):
        for _ in range(3):
            try:
                with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"), \
                        rasterio.open(f"zip+{GFD}{name}!{name[:-4]}.tif") as src:
                    return tuple(src.bounds)
            except rasterio.errors.RasterioIOError as e:
                if "does not exist" in str(e):
                    return ()
        return None

    with ThreadPoolExecutor(16) as pool:
        boxes = list(pool.map(box, names))
    near = [n for n, b in zip(names, boxes) if b and overlaps(b, bounds)]
    if None not in boxes:
        Path(cache).write_text(json.dumps(near))
    return near


def gfd_maps(out):
    """(start date, raster, bounds) for every map tile of every downloaded Global Flood Database event."""
    import zipfile
    import rasterio
    maps = []
    for path in sorted(glob.glob(str(Path(out) / "gfd" / "DFO_*.zip"))):
        d = re.search(r"From_(\d{4})(\d{2})(\d{2})", path)
        for member in sorted(m for m in zipfile.ZipFile(path).namelist() if m.endswith(".tif")):
            with rasterio.open(f"zip://{path}!{member}") as src:
                maps.append((f"{d[1]}-{d[2]}-{d[3]}", src.name, tuple(src.bounds)))
    return maps


def gfd_counts(maps, bounds):
    """How many events flooded each 250 m pixel of `bounds`, leaving out permanent water."""
    import rasterio
    from rasterio.merge import merge
    counts = None
    for _, raster, _ in maps:
        with rasterio.open(raster) as src:
            array, transform = merge([src], bounds=bounds, indexes=[1, 5], nodata=0)
        wet = (np.nan_to_num(array[0]) > 0) & (np.nan_to_num(array[1]) == 0)
        counts = wet.astype(np.uint8) if counts is None else counts + wet
    return Grid(counts, transform, None) if counts is not None else None


def tiles(bounds):
    w, s, e, n = bounds
    return {(la, lo) for la in range(math.floor(s), math.floor(n) + 1) for lo in range(math.floor(w), math.floor(e) + 1)}


def features_of(path, keep=lambda p: True):
    from shapely.geometry import shape
    return [shape(f["geometry"]) for f in json.loads(Path(path).read_text())["features"]
            if f["geometry"] and keep(f["properties"])]


def load_ems(out, polygons=True, bounds=None):
    """One entry per EMS area of interest: its outline and everything any of its maps shows flooded.

    With `bounds`, skip areas outside them before reading their often very large flood polygons.
    """
    from shapely.geometry import shape
    from shapely.ops import unary_union
    areas = {}
    for code, (date, split) in EVENTS.items():
        activation = json.loads((Path(out) / "ems" / f"{code}.json").read_text())["results"][0]
        for aoi in activation["aois"]:
            key = (code, aoi["number"])
            dirs = sorted(glob.glob(str(Path(out) / "ems" / f"{code}_AOI{aoi['number']:02d}_DEL_*")))
            dirs = [d for d in dirs if Path(d).is_dir()]
            if polygons and not dirs:
                continue
            area = {"event": code, "aoi": f"{aoi['number']:02d} {aoi['name']}", "date": date, "split": split,
                    "bounds": shape({"type": "Polygon", "coordinates": [[[float(v) for v in xy.split()]
                                    for xy in re.findall(r"-?[\d.]+ -?[\d.]+", aoi["extent"] or
                                                         aoi["products"][0]["extent"])]]}).bounds}
            if polygons:
                outline = unary_union([g for d in dirs for g in features_of(glob.glob(f"{d}/*areaOfInterestA*.json")[0])])
                area.update(outline=outline, flooded=[], bounds=outline.bounds)
                if bounds is not None and not overlaps(outline.bounds, bounds):
                    continue
                area["flooded"] = [g for d in dirs for g in features_of(glob.glob(f"{d}/*observedEventA*.json")[0],
                                                                 lambda p: p.get("notation") == "Flooded area")]
            elif bounds is not None and not overlaps(area["bounds"], bounds):
                continue
            areas[key] = area
    return list(areas.values())


def unosat_maps(out):
    """(date, path, bounds) for every UNOSAT flood-water layer, dated by the satellite pass in its file name."""
    import pyogrio
    maps = []
    for path in sorted(glob.glob(str(Path(out) / "unosat" / "**" / "*.shp"), recursive=True)):
        name = Path(path).stem
        if not re.search(r"Flood(Extent|Water|_Water)|_Flood$|PostFlood$|SurfaceWaterExtent", name) or "Analysis" in name:
            continue
        d = re.search(r"(20\d{2})(\d{2})(\d{2})", name)
        maps.append((f"{d[1]}-{d[2]}-{d[3]}", path, tuple(pyogrio.read_info(path, force_total_bounds=True)["total_bounds"])))
    return maps


def read_near(path, bounds):
    import pyogrio
    import shapely
    geoms = pyogrio.raw.read(path, bbox=bounds, columns=[])[2]
    return [g for g in shapely.from_wkb(geoms) if g is not None]


def overlaps(a, b):
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def unique_contents(paths):
    """The first copy of each exact file content in `paths`, preserving order."""
    out, seen = [], set()
    for path in paths:
        h = hashlib.blake2b(digest_size=16)
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        key = h.hexdigest()
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def burn(geoms, bounds):
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    from shapely import clip_by_rect
    w, s, e, n = bounds
    shape = (math.ceil(round((n - s) / RES, 6)), math.ceil(round((e - w) / RES, 6)))
    transform = from_origin(w, n, RES, RES)
    near = [g for g in geoms if g.bounds[0] <= e and g.bounds[2] >= w and g.bounds[1] <= n and g.bounds[3] >= s]
    clipped = [g for g in (clip_by_rect(g, w, s, e, n) for g in near) if not g.is_empty]
    array = rasterize(clipped, out_shape=shape, transform=transform, dtype="uint8") if clipped else np.zeros(shape, "uint8")
    return Grid(array, transform, None)


def mosaic(paths, bounds):
    import rasterio
    from rasterio.merge import merge
    sources = [rasterio.open(p) for p in paths]
    array, transform = merge(sources, bounds=bounds)
    nodata = sources[0].nodata
    return Grid(array[0], transform, nodata)


def build(out, log=print):
    out = Path(out)
    with open(out / "aoi_ways.csv", encoding="utf-8") as f:
        ways = [w for w in csv.DictReader(f) if w["highway"] in ROADS and w["bridge"] in ("", "no")]
    for w in ways:
        w["coords"] = json.loads(w["coords"])
        la, lo = [c[0] for c in w["coords"]], [c[1] for c in w["coords"]]
        w["box"] = (min(lo), min(la), max(lo), max(la))
    areas, unosat, gfd = load_ems(out), unosat_maps(out), gfd_maps(out)
    log(f"{len(ways)} roads, {len(areas)} EMS areas, {len(unosat)} UNOSAT maps, {len(gfd)} Global Flood Database events")
    rows = []
    for area in areas:
        w, s, e, n = area["bounds"]
        pad = (w - 0.01, s - 0.01, e + 0.01, n + 0.01)
        before = [g for d, path, b in unosat if d < area["date"] and overlaps(b, pad) for g in read_near(path, pad)]
        before += [g for other in areas if other["date"] < area["date"] for g in other["flooded"]]
        history, truth, inside = burn(before, pad), burn(area["flooded"], pad), burn([area["outline"]], pad)
        dem = mosaic([p for la, lo in tiles(pad) for p in
                      glob.glob(str(out / "dem" / f"Copernicus_DSM_COG_10_N{la:02d}_00_E{lo:03d}_00_DEM.tif"))], pad)
        z = np.where(dem.array == dem.nodata, np.nan, dem.array) if dem.nodata is not None else dem.array.astype(float)
        rel = Grid(relative_height(z, round(REL_RADIUS_M / (abs(dem.transform.a) * 111_320))), dem.transform, None)
        events = gfd_counts([m for m in gfd if m[0] < area["date"] and overlaps(m[2], pad)], pad)
        water = mosaic(sorted(glob.glob(str(out / "gsw" / "occurrence_*.tif"))), pad)
        mine = [x for x in ways if x["box"][0] >= w and x["box"][2] <= e and x["box"][1] >= s and x["box"][3] <= n]
        kept = 0
        for x in mine:
            pts = samples(x["coords"])
            if np.nanmin(at(inside, np.vstack([pts, np.asarray(x["coords"], dtype=float)]))) < 1:
                continue
            f = way_features(x["coords"], history, water, dem, rel, events)
            wet = at(truth, pts) > 0
            rows.append({"event": area["event"], "aoi": area["aoi"], "split": area["split"], "way_id": x["way_id"],
                         "highway": x["highway"], "length_m": round(float(along_m(x["coords"])[-1])), **f,
                         "flooded_share": round(float(wet.mean()), 3), "flooded": int(wet.sum() >= FLOODED_SAMPLES)})
            kept += 1
        log(f"{area['event']} {area['aoi']}: {kept} roads, {sum(r['flooded'] for r in rows[-kept:]) if kept else 0} flooded,"
            f" {len(before)} earlier flood polygons")
    merged = {}
    for r in rows:  # areas of one activation overlap: a road counts once, flooded if any map shows it flooded
        key = (r["event"], r["way_id"])
        if key in merged:
            m = merged[key]
            m["flooded"], m["flooded_share"] = max(m["flooded"], r["flooded"]), max(m["flooded_share"], r["flooded_share"])
        else:
            merged[key] = r
    rows = list(merged.values())
    with open(out / "flood_ways.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, ROW_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return rows


def read_rows(path):
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in FEATURES:
            r[k] = float(r[k]) if r.get(k, "") != "" else ""
        r["flooded"] = int(r["flooded"])
    return rows


def score(rows, rules=RULES):
    """Per risk class: roads, how many flooded; plus the share of flooded roads the high class catches."""
    by = defaultdict(Counter)
    for r in rows:
        c = risk(r, rules)
        by[c]["roads"] += 1
        by[c]["flooded"] += r["flooded"]
    flooded = sum(r["flooded"] for r in rows)
    ranked = [r for r in rows if r["z_min"] != "" and r["rel_min"] != ""]
    order = {"high": 2, "medium": 1, "low": 0}
    return {"roads": len(rows), "flooded": flooded, "classes": {c: dict(by[c]) for c in (*RISKS, "")},
            "caught": by["high"]["flooded"] / flooded if flooded else float("nan"),
            "auc": auc([order[risk(r, rules)] for r in ranked], [r["flooded"] for r in ranked]),
            "auc_single": {k: auc([(r.get(k, "") if r.get(k, "") != "" else 0) * (-1 if k in ("z_min", "rel_min") else 1)
                                   for r in ranked], [r["flooded"] for r in ranked])
                           for k in ("history", "water", "z_min", "rel_min", "gfd", "gfd_events")}}


def fit(rows, min_caught=0.25):
    """Rules with the best class AUC on `rows` whose high class still catches `min_caught` of the flooded roads.
    There are almost no earlier flood maps for the dev areas, so the history threshold stays at its default."""
    best = None
    for z in (3, 5, 8, 12, 20):
        for rel in (-0.5, -1, -2, -3):
            for water in (10, 25, 50, 75):
                for gfd in (0.1, 0.2, 0.5, 1.0):
                    rules = dict(RULES, z=z, rel=rel, water=water, gfd=gfd)
                    result = score(rows, rules)
                    if result["caught"] >= min_caught and (best is None or result["auc"] > best[0]):
                        best = (result["auc"], rules)
    return best[1] if best else RULES


def report(result, name):
    lines = [f"{name}: {result['roads']} roads, {result['flooded']} flooded "
             f"({result['flooded'] / max(result['roads'], 1):.1%})"]
    for c, n in result["classes"].items():
        if n.get("roads"):
            lines.append(f"  {c or 'blank':<7} {n['roads']:>7} roads  {n.get('flooded', 0):>6} flooded "
                         f"({n.get('flooded', 0) / n['roads']:.1%})")
    lines.append(f"  high catches {result['caught']:.1%} of flooded roads; class AUC {result['auc']:.3f}")
    lines.append("  single-layer AUC: " + ", ".join(f"{k} {v:.3f}" for k, v in result["auc_single"].items()))
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch").add_argument("out", type=Path)
    w = sub.add_parser("ways")
    w.add_argument("pbf", type=Path)
    w.add_argument("out", type=Path)
    sub.add_parser("build").add_argument("out", type=Path)
    s = sub.add_parser("score")
    s.add_argument("rows", type=Path)
    args = p.parse_args(argv)
    if args.cmd == "fetch":
        fetch(args.out)
    elif args.cmd == "ways":
        extract_ways(args.pbf, args.out)
    elif args.cmd == "build":
        build(args.out)
    else:
        rows = read_rows(args.rows)
        rules = fit([r for r in rows if r["split"] == "dev"])
        print("rules fitted on dev:", rules)
        for split in ("dev", "test"):
            print(report(score([r for r in rows if r["split"] == split], rules), split))
            for area in sorted({(r["event"], r["aoi"]) for r in rows if r["split"] == split}):
                print(report(score([r for r in rows if (r["event"], r["aoi"]) == area], rules), "  " + " ".join(area)))
        with open(args.rows.with_name("flood_risk.csv"), "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["way_id", "flood_risk"])
            latest = {r["way_id"]: risk(r, rules) for r in sorted(rows, key=lambda r: EVENTS[r["event"]][0])}
            writer.writerows(sorted(latest.items()))


def extract_ways(pbf, out):
    """Every OSM highway whose bounding box overlaps an EMS area, written to aoi_ways.csv."""
    import osmium
    boxes = [a["bounds"] for a in load_ems(out)]

    class Ways(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.rows = []

        def way(self, w):
            if w.tags.get("highway") not in ROADS:
                return
            try:
                c = [(n.lat, n.lon) for n in w.nodes]
            except osmium.InvalidLocationError:
                return
            la, lo = [x[0] for x in c], [x[1] for x in c]
            if any(min(lo) <= b[2] and max(lo) >= b[0] and min(la) <= b[3] and max(la) >= b[1] for b in boxes):
                self.rows.append({"way_id": w.id, "highway": w.tags["highway"], "surface": w.tags.get("surface", ""),
                                  "bridge": w.tags.get("bridge", ""), "name": w.tags.get("name", ""),
                                  "coords": json.dumps([[round(a, 6), round(b, 6)] for a, b in c])})

    ways = Ways()
    ways.apply_file(str(pbf), locations=True, idx="flex_mem")
    with open(Path(out) / "aoi_ways.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, WAY_FIELDS)
        writer.writeheader()
        writer.writerows(ways.rows)


if __name__ == "__main__":
    main()
