"""把 SAM 候选里混入树冠/道路的大掩膜收窄到屋顶像元，并拆成独立建筑。

输入 pipeline/suining/imagery_buildings.geojson（SAM 粗候选）与
pipeline/raw/suining/imagery/amap-west-z18.jpg；输出收窄后的候选。
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer
from shapely.geometry import Polygon, mapping, shape
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import amap  # noqa: E402
from sites import get_site  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SITE = get_site("suining")
OUT = ROOT / "pipeline" / "suining" / "imagery_buildings.geojson"
PREVIEW = ROOT / "pipeline" / "suining" / "imagery_preview.png"
PX_AREA = 0.26  # m²/px at z18, lat 30.5


def main() -> None:
    img = Image.open(SITE.raw / "imagery" / "amap-west-z18.jpg").convert("RGB")
    meta = json.loads((SITE.raw / "imagery" / "amap-west-z18.json").read_text())
    x0, y0 = meta["x0"], meta["y0"]
    arr = np.array(img)
    local = (
        f"+proj=tmerc +lat_0={SITE.origin[0]} +lon_0={SITE.origin[1]} +k=1 "
        "+x_0=0 +y_0=0 +ellps=WGS84 +units=m"
    )
    to_local = Transformer.from_crs("EPSG:4326", local, always_xy=True)
    to_wgs = Transformer.from_crs(local, "EPSG:4326", always_xy=True)
    d = json.loads((SITE.out / "district.json").read_text(encoding="utf-8"))
    compound_names = [c["n"] for c in d["compounds"]]
    kinds = {c["n"]: c["k"] for c in d["compounds"]}

    def ring_geom(b):
        rings = [Polygon([(r[i] * 0.1, r[i + 1] * 0.1) for i in range(0, len(r), 2)]) for r in b["r"]]
        return Polygon(rings[0].exterior.coords, [r.exterior.coords for r in rings[1:]]) if rings else None

    existing = []
    for b in d["buildings"]:
        p = ring_geom(b)
        if p is None or p.is_empty:
            continue
        comp = compound_names[b["k"]] if b.get("k") is not None and b["k"] >= 0 else None
        existing.append({"poly": p, "centroid": p.centroid, "height": b["h"] * 0.1, "cls": b["c"], "compound": comp})
    tree = STRtree([e["poly"] for e in existing])

    def to_px(lon, lat):
        glon, glat = amap.wgs84_to_gcj02(lon, lat)
        n = 2**18
        gx = (glon + 180) / 360 * n * 256
        gy = (1 - math.log(math.tan(math.radians(glat)) + 1 / math.cos(math.radians(glat))) / math.pi) / 2 * n * 256
        return gx - x0 * 256, gy - y0 * 256

    feats = json.loads(OUT.read_text(encoding="utf-8"))["features"]
    cands = []
    for f in feats:
        poly = shape(f["geometry"])
        if poly.geom_type != "Polygon":
            poly = max(poly.geoms, key=lambda g: g.area)
        pts = [to_px(lon, lat) for lon, lat in poly.exterior.coords]
        xmin, xmax = max(0, int(min(p[0] for p in pts))), min(img.width, int(max(p[0] for p in pts)) + 1)
        ymin, ymax = max(0, int(min(p[1] for p in pts))), min(img.height, int(max(p[1] for p in pts)) + 1)
        if xmax - xmin < 5 or ymax - ymin < 5:
            continue
        mask = Image.new("L", (xmax - xmin, ymax - ymin), 0)
        ImageDraw.Draw(mask).polygon([(x - xmin, y - ymin) for x, y in pts], fill=1)
        seg = np.array(mask) > 0
        crop = arr[ymin:ymax, xmin:xmax]
        hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
        h = hsv[..., 0].astype(float) * 2
        s = hsv[..., 1] / 255.0
        v = hsv[..., 2] / 255.0
        roof = (
            ((v > 0.35) & (s < 0.35))
            | ((h < 45) & (s > 0.3) & (v > 0.25))
            | ((h > 180) & (h < 270) & (s > 0.25) & (v > 0.2))
        )
        roof = (seg & roof).astype("uint8")
        roof = cv2.morphologyEx(roof, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        roof = cv2.morphologyEx(roof, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
        n, labels, stats, _ = cv2.connectedComponentsWithStats(roof, 8)
        for k in range(1, n):
            a = int(stats[k, cv2.CC_STAT_AREA])
            if not (200 <= a <= 7000):
                continue
            comp = (labels == k).astype("uint8")
            cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not cnts:
                continue
            c = max(cnts, key=cv2.contourArea)
            if len(c) < 3:
                continue
            loc = Polygon([to_local.transform(*pixel_to_lonlat(p[0][0] + xmin, p[0][1] + ymin, x0, y0)) for p in c])
            loc = loc.buffer(0).simplify(0.8)
            if loc.is_empty or loc.area < 60 or loc.area > 1800:
                continue
            compact = 4 * math.pi * loc.area / (loc.length**2 + 1e-9)
            if compact < 0.22:
                continue
            cpt = loc.centroid
            hits = [int(j) for j in tree.query(loc, predicate="intersects")]
            if hits and sum(existing[j]["poly"].intersection(loc).area for j in hits) / loc.area > 0.2:
                continue
            if any(math.hypot(cpt.x - e["centroid"].x, cpt.y - e["centroid"].y) < 12 for e in existing):
                continue
            near = sorted(existing, key=lambda e: math.hypot(e["centroid"].x - cpt.x, e["centroid"].y - cpt.y))[:12]
            near = [e for e in near if math.hypot(e["centroid"].x - cpt.x, e["centroid"].y - cpt.y) <= 150]
            if not near:
                continue
            best = min(near, key=lambda e: abs(math.log(max(loc.area, 1) / max(e["poly"].area, 1))))
            if kinds.get(best["compound"]) == "other" and not any(x in str(best["compound"]) for x in ("政务", "小学", "学校")):
                continue
            cands.append({"poly": loc, "height": best["height"], "cls": best["cls"], "compound": best["compound"]})
    print("收窄后", len(cands), flush=True)

    cands.sort(key=lambda c: c["poly"].area, reverse=True)
    kept = []
    for c in cands:
        if any(c["poly"].intersection(k["poly"]).area / c["poly"].area > 0.5 for k in kept):
            continue
        kept.append(c)
    print("去重后", len(kept), flush=True)

    out = []
    for c in kept:
        p = c["poly"]
        geom = mapping(shp_transform(to_wgs.transform, p))
        out.append(
            {
                "type": "Feature",
                "geometry": geom,
                "properties": {
                    "height": round(c["height"], 1),
                    "floors": max(1, round(c["height"] / 3)),
                    "cls": c["cls"],
                    "compound": c["compound"],
                    "source": "amap_satellite_sam",
                    "area_m2": round(p.area),
                },
            }
        )
    OUT.write_text(json.dumps({"type": "FeatureCollection", "features": out}, ensure_ascii=False), encoding="utf-8")
    print("写出", len(out), flush=True)

    pil = img.copy()
    dr = ImageDraw.Draw(pil)
    for e in existing:
        pts = [to_px(*to_wgs.transform(x, y)) for x, y in e["poly"].exterior.coords]
        dr.line(pts, fill=(60, 120, 255), width=1)
    for c in kept:
        geoms = [c["poly"]] if c["poly"].geom_type == "Polygon" else list(c["poly"].geoms)
        for g in geoms:
            pts = [to_px(*to_wgs.transform(x, y)) for x, y in g.exterior.coords]
            dr.line(pts, fill=(255, 30, 30), width=2)
    pil.save(PREVIEW)
    print("叠加图", PREVIEW, flush=True)


def pixel_to_lonlat(px, py, x0, y0):
    n = 256 * 2**18
    gx = (x0 * 256 + px) / n
    gy = (y0 * 256 + py) / n
    lon = gx * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * gy))))
    return amap.gcj02_to_wgs84(lon, lat)


if __name__ == "__main__":
    from shapely.ops import transform as shp_transform

    main()
