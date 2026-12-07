"""从高德卫星影像 + SAM 自动分割补齐河东一期缺失建筑（推断轮廓）。

只处理 105.580–105.592E、30.521–30.533N（康城/东海岸/奥城/敏捷/河东小学一带）。
- 高德卫星瓦片 z18（约 0.5 m/px），按 Web Mercator/GCJ-02 精确配准；
- SAM（ViT-B，开放权重）自动掩膜，按面积/紧凑度/HSV 过滤树、路、水面；
- 去掉与现有 CBMF/Overture/标定楼重叠过半的掩膜；
- 新轮廓的用途/高度取 120 m 内面积最接近的现有楼；没有就跳过。
输出候选 GeoJSON 与叠加图，人工核对后再并进管线。
"""

from __future__ import annotations

import io
import json
import math
import sys
import urllib.request
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer
from shapely.geometry import Polygon, mapping, shape
from shapely.ops import transform as shp_transform, unary_union
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import amap  # noqa: E402
from sites import get_site  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SITE = get_site("suining")
CACHE = SITE.raw / "imagery"
OUT = ROOT / "pipeline" / "suining" / "imagery_buildings.geojson"
PREVIEW = ROOT / "pipeline" / "suining" / "imagery_preview.png"

Z = 18
BBOX = (105.580, 30.521, 105.592, 30.533)
CROP = 1024
STRIDE = 1024
MIN_AREA_M2 = 60
MAX_AREA_M2 = 1800


def stitch() -> tuple[Image.Image, int, int]:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / "amap-west-z18.jpg"
    meta = CACHE / "amap-west-z18.json"
    if path.exists() and meta.exists():
        m = json.loads(meta.read_text())
        return Image.open(path).convert("RGB"), m["x0"], m["y0"]
    w, s, e, n = BBOX
    g = amap.wgs84_to_gcj02
    pts = [g(w, s), g(e, s), g(w, n), g(e, n)]

    def tile(lon, lat):
        k = 2**Z
        return (
            (lon + 180) / 360 * k,
            (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi)
            / 2
            * k,
        )

    xs = [tile(*p)[0] for p in pts]
    ys = [tile(*p)[1] for p in pts]
    x0, x1, y0, y1 = int(min(xs)), int(max(xs)), int(min(ys)), int(max(ys))
    img = Image.new("RGB", ((x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256))
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            url = f"https://webst01.is.autonavi.com/appmaptile?style=6&x={tx}&y={ty}&z={Z}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.amap.com/"})
            with urllib.request.urlopen(req, timeout=30) as r:
                img.paste(Image.open(io.BytesIO(r.read())).convert("RGB"), ((tx - x0) * 256, (ty - y0) * 256))
    img.save(path, quality=92)
    meta.write_text(json.dumps({"x0": x0, "y0": y0}))
    return img, x0, y0


def pixel_to_local(px: float, py: float, x0: int, y0: int, to_local: Transformer) -> tuple[float, float]:
    n = 256 * 2**Z
    gx = (x0 * 256 + px) / n
    gy = (y0 * 256 + py) / n
    lon = gx * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * gy))))
    lon, lat = amap.gcj02_to_wgs84(lon, lat)
    return to_local.transform(lon, lat)


def main() -> None:
    from segment_anything import SamAutomaticMaskGenerator, sam_model_registry

    weights = ROOT / ".tmp" / "sam_vit_b.pth"
    if not weights.exists():
        raise SystemExit("缺少 .tmp/sam_vit_b.pth")
    img, x0, y0 = stitch()
    arr = np.array(img)
    print("影像", img.size, flush=True)

    local = (
        f"+proj=tmerc +lat_0={SITE.origin[0]} +lon_0={SITE.origin[1]} +k=1 "
        "+x_0=0 +y_0=0 +ellps=WGS84 +units=m"
    )
    to_local = Transformer.from_crs("EPSG:4326", local, always_xy=True)
    to_wgs = Transformer.from_crs(local, "EPSG:4326", always_xy=True)
    d = json.loads((SITE.out / "district.json").read_text(encoding="utf-8"))
    compound_names = [c["n"] for c in d["compounds"]]

    def ring_geom(b):
        rings = [Polygon([(r[i] * 0.1, r[i + 1] * 0.1) for i in range(0, len(r), 2)]) for r in b["r"]]
        return Polygon(rings[0].exterior.coords, [r.exterior.coords for r in rings[1:]]) if rings else None

    existing = []
    for b in d["buildings"]:
        p = ring_geom(b)
        if p is None or p.is_empty:
            continue
        c = p.centroid
        comp = compound_names[b["k"]] if b.get("k") is not None and b["k"] >= 0 else None
        existing.append({"poly": p, "centroid": c, "height": b["h"] * 0.1, "cls": b["c"], "compound": comp})
    tree = STRtree([e["poly"] for e in existing])
    compound_kinds = {c["n"]: c["k"] for c in d["compounds"]}

    sam = sam_model_registry["vit_b"](checkpoint=str(weights)).to("cuda")
    gen = SamAutomaticMaskGenerator(
        sam,
        points_per_side=24,
        pred_iou_thresh=0.86,
        stability_score_thresh=0.92,
        min_mask_region_area=80,
        crop_n_layers=0,
    )
    h, w = arr.shape[:2]
    candidates = []
    for yy in range(0, h, STRIDE):
        for xx in range(0, w, STRIDE):
            ch = min(CROP, h - yy)
            cw = min(CROP, w - xx)
            if ch < 256 or cw < 256:
                continue
            crop = arr[yy : yy + ch, xx : xx + cw]
            masks = gen.generate(crop)
            print(f"crop {xx},{yy}: {len(masks)} masks", flush=True)
            for m in masks:
                a = m["area"]
                if not (200 <= a <= 24000):
                    continue
                bx, by, bw, bh = m["bbox"]
                if bw < 6 or bh < 6:
                    continue
                fill = a / (bw * bh)
                per = 2 * (bw + bh)
                comp = 4 * math.pi * a / (per * per) if per else 0
                if fill < 0.35 or comp < 0.12:
                    continue
                seg = m["segmentation"].astype("uint8")
                pix = crop[seg > 0]
                if len(pix) == 0:
                    continue
                mean = pix.mean(axis=0) / 255.0
                mx, mn = mean.max(), mean.min()
                sat = 0 if mx == 0 else (mx - mn) / mx
                val = mx
                hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)[seg > 0]
                hm = float(hsv[:, 0].mean()) * 2  # OpenCV H 0-180 -> 0-360
                if 55 <= hm <= 175 and sat > 0.22:
                    continue
                if val < 0.18:
                    continue
                # 屋顶像元占比：树冠/道路整块掩膜不过
                hsv_full = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
                hh = hsv_full[..., 0].astype(float) * 2
                ss = hsv_full[..., 1] / 255.0
                vv = hsv_full[..., 2] / 255.0
                roof = (
                    ((vv > 0.35) & (ss < 0.35))
                    | ((hh < 45) & (ss > 0.3) & (vv > 0.25))
                    | ((hh > 180) & (hh < 270) & (ss > 0.25) & (vv > 0.2))
                )
                if float(roof[seg > 0].mean()) < 0.5:
                    continue
                cnts, _ = cv2.findContours(seg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                if not cnts:
                    continue
                c = max(cnts, key=cv2.contourArea)
                if len(c) < 3:
                    continue
                pts = [pixel_to_local(float(p[0][0] + xx), float(p[0][1] + yy), x0, y0, to_local) for p in c]
                p = Polygon(pts).buffer(0).simplify(0.8)
                if p.is_empty or p.area < MIN_AREA_M2 or p.area > MAX_AREA_M2:
                    continue
                if p.area / (p.length**2 / (4 * math.pi) + 1e-9) < 0.12:
                    continue
                # 与现有轮廓重叠过半则跳过
                hits = [int(j) for j in tree.query(p, predicate="intersects")]
                if hits:
                    covered = unary_union([existing[j]["poly"].intersection(p) for j in hits]).area
                    if covered / p.area > 0.2:
                        continue
                cpt0 = p.centroid
                if any(math.hypot(cpt0.x - e["centroid"].x, cpt0.y - e["centroid"].y) < 12 for e in existing):
                    continue
                # 最近、面积最接近的现有楼
                cpt = p.centroid
                near = sorted(existing, key=lambda e: math.hypot(e["centroid"].x - cpt.x, e["centroid"].y - cpt.y))[:12]
                near = [e for e in near if math.hypot(e["centroid"].x - cpt.x, e["centroid"].y - cpt.y) <= 150]
                if not near:
                    continue
                best = min(near, key=lambda e: abs(math.log(max(p.area, 1) / max(e["poly"].area, 1))))
                if compound_kinds.get(best["compound"]) == "other" and not any(
                    k in str(best["compound"]) for k in ("政务", "小学", "学校")
                ):
                    continue
                candidates.append(
                    {
                        "poly": p,
                        "height": best["height"],
                        "cls": best["cls"],
                        "compound": best["compound"],
                        "prob": float(m["predicted_iou"]),
                    }
                )
    print("原始候选", len(candidates), flush=True)

    # 候选之间去重：保留面积大的
    candidates.sort(key=lambda c: c["poly"].area, reverse=True)
    kept = []
    for c in candidates:
        dup = False
        for k in kept:
            if c["poly"].intersection(k["poly"]).area / c["poly"].area > 0.5:
                dup = True
                break
        if not dup:
            kept.append(c)
    print("去重后", len(kept), flush=True)

    feats = []
    for c in kept:
        p = c["poly"]
        if p.is_empty:
            continue
        geom = mapping(shp_transform(to_wgs.transform, p))
        feats.append(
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
    OUT.write_text(json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False), encoding="utf-8")
    print("写出", OUT, len(feats), flush=True)

    # 叠加图：红=补充，蓝=现有
    scale = 1
    pil = img.copy()
    dr = ImageDraw.Draw(pil)
    inv = Transformer.from_crs(local, "EPSG:4326", always_xy=True)
    # 现有轮廓蓝
    for e in existing:
        pts = []
        for lon, lat in e["poly"].exterior.coords[:0]:  # placeholder
            pass
    # 直接用像素逆变换太慢；用 Web Mercator 近似从 local 反算
    # 现有/新轮廓都通过 local->WGS->GCJ->global pixel
    def local_to_px(x, y):
        lon, lat = to_wgs.transform(x, y)
        glon, glat = amap.wgs84_to_gcj02(lon, lat)
        n = 2**Z
        gx = (glon + 180) / 360 * n * 256
        gy = (1 - math.log(math.tan(math.radians(glat)) + 1 / math.cos(math.radians(glat))) / math.pi) / 2 * n * 256
        return gx - x0 * 256, gy - y0 * 256

    for e in existing:
        pts = [local_to_px(x, y) for x, y in e["poly"].exterior.coords]
        dr.line(pts, fill=(60, 120, 255), width=1)
    for c in kept:
        geoms = [c["poly"]] if c["poly"].geom_type == "Polygon" else list(c["poly"].geoms)
        for g in geoms:
            pts = [local_to_px(x, y) for x, y in g.exterior.coords]
            dr.line(pts, fill=(255, 30, 30), width=2)
    pil.save(PREVIEW)
    print("叠加图", PREVIEW, flush=True)


if __name__ == "__main__":
    main()
