"""Sentinel-2 + 开放权重 U-Net 的建筑推断试点（川师大遂宁校区 + 河东一期）。

这不是正式数据：只输出候选轮廓和叠加图，供人工判断召回/误检。
- 训练区：遂宁河东 105.55–105.66E、30.49–30.57N；两个试点区各外扩 200 m 后从训练样本里留出。
- 标签：现有 CBMF + Overture 建筑轮廓（district.json）栅格化到 10 m 网格。
- 输入：Sentinel-2 L2A 2026 年低云影像的 B02/B03/B04/B08；2022 年影像做变化检测。
- 模型：ImageNet 预训练 ResNet18 编码器 + U-Net 解码器（segmentation-models-pytorch），4 通道。
- 后处理：概率阈值、形态学、面积/紧凑度/NDVI 过滤、与现有轮廓重叠剔除、2022→2026 变化分数。
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import rasterize, shapes
from rasterio.warp import Resampling, reproject, transform_bounds, transform_geom
from rasterio.windows import from_bounds
from scipy import ndimage
from shapely.geometry import Polygon, shape
from pyproj import Transformer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sites import get_site  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SITE = get_site("suining")
RAW = SITE.raw / "pilot"
OUT = ROOT / "pipeline" / "pilot" / "out"
STAC = "https://earth-search.aws.element84.com/v1/search"

TRAIN_BBOX = (105.55, 30.49, 105.66, 30.57)
AREAS = {
    "campus": (105.614, 30.543, 105.631, 30.559),
    "hedong": (105.578, 30.518, 105.598, 30.532),
}
BASELINE_RANGE = "2022-01-01T00:00:00Z/2022-12-31T23:59:59Z"
TARGET_RANGE = "2026-01-01T00:00:00Z/2026-12-31T23:59:59Z"
PATCH = 128
POSITIVE = 1400
NEGATIVE = 1400
EPOCHS = 8
BATCH = 8
THRESHOLD = 0.5
MIN_AREA_M2 = 250
MAX_AREA_M2 = 6000


def search(bbox: tuple[float, float, float, float], when: str) -> dict:
    body = json.dumps(
        {
            "bbox": list(bbox),
            "datetime": when,
            "collections": ["sentinel-2-l2a"],
            "limit": 50,
            "query": {"eo:cloud_cover": {"lt": 20}},
        }
    ).encode()
    req = urllib.request.Request(STAC, data=body, headers={"Content-Type": "application/json"})
    items = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                items = json.load(resp)["features"]
            break
        except Exception as e:
            print(f"STAC 搜索失败（{attempt + 1}/4）：{e}", flush=True)
            if attempt == 3:
                raise
    items.sort(key=lambda f: f["properties"].get("eo:cloud_cover", 999))
    if not items:
        raise SystemExit(f"{when} 没有可用的 Sentinel-2")
    f = items[0]
    print(f"影像：{f['id']}  云量 {f['properties'].get('eo:cloud_cover'):.3f}%", flush=True)
    return f


def read_stack(item: dict, bbox: tuple[float, float, float, float]) -> tuple[np.ndarray, object, np.ndarray | None]:
    """返回 [red,green,blue,nir] 0–1 与 transform、SCL。"""
    keys = ["red", "green", "blue", "nir"]
    arrays = []
    transform = None
    tag = f"{item['id']}-{bbox[0]:.3f}_{bbox[1]:.3f}_{bbox[2]:.3f}_{bbox[3]:.3f}"
    env = rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
        GDAL_HTTP_TIMEOUT="40",
        GDAL_HTTP_MAX_RETRY="2",
    )
    for k in keys:
        cache = RAW / f"{tag}-{k}.npy"
        if cache.exists():
            arrays.append(np.load(cache))
            continue
        for attempt in range(3):
            try:
                with env, rasterio.open(item["assets"][k]["href"]) as src:
                    x0, y0, x1, y1 = transform_bounds("EPSG:4326", src.crs, *bbox)
                    win = from_bounds(x0, y0, x1, y1, src.transform).round_offsets().round_lengths()
                    if transform is None:
                        transform = src.window_transform(win)
                    a = src.read(1, window=win).astype("float32")
                np.save(cache, a)
                arrays.append(a)
                print(f"  {k} {a.shape} 已缓存", flush=True)
                break
            except Exception as e:
                print(f"  {k} 读取失败（{attempt + 1}/3）：{e}", flush=True)
                if attempt == 2:
                    raise
    if transform is None:
        with env, rasterio.open(item["assets"]["red"]["href"]) as src:
            x0, y0, x1, y1 = transform_bounds("EPSG:4326", src.crs, *bbox)
            win = from_bounds(x0, y0, x1, y1, src.transform).round_offsets().round_lengths()
            transform = src.window_transform(win)
    scl = None
    if "scl" in item["assets"]:
        cache = RAW / f"{tag}-scl.npy"
        if cache.exists():
            scl = np.load(cache)
        else:
            try:
                with env, rasterio.open(item["assets"]["scl"]["href"]) as src:
                    x0, y0, x1, y1 = transform_bounds("EPSG:4326", src.crs, *bbox)
                    win = from_bounds(x0, y0, x1, y1, src.transform).round_offsets().round_lengths()
                    scl = src.read(1, window=win)
                np.save(cache, scl)
            except Exception as e:
                print(f"  SCL 读取失败，跳过云掩膜：{e}", flush=True)
                scl = None
    stack = np.stack(arrays) / 10000.0
    stack = np.clip(stack, 0, 1)
    return stack, transform, scl


def district_polygons() -> list[Polygon]:
    d = json.loads((SITE.out / "district.json").read_text(encoding="utf-8"))
    local = (
        f"+proj=tmerc +lat_0={SITE.origin[0]} +lon_0={SITE.origin[1]} +k=1 "
        "+x_0=0 +y_0=0 +ellps=WGS84 +units=m"
    )
    to_wgs = Transformer.from_crs(local, "EPSG:4326", always_xy=True)
    out: list[Polygon] = []
    for b in d["buildings"]:
        ring = b["r"][0]
        lon, lat = to_wgs.transform(
            np.array(ring[0::2]) * 0.1, np.array(ring[1::2]) * 0.1
        )
        p = Polygon(zip(lon, lat))
        if p.is_valid and p.area > 0:
            out.append(p)
    return out


def patch_dataset(
    image: np.ndarray,
    labels: np.ndarray,
    transform,
    exclude_boxes: list[tuple[float, float, float, float]],
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray]:
    h, w = labels.shape
    exclude = np.zeros_like(labels)
    for bbox in exclude_boxes:
        x0, y0, x1, y1 = transform_bounds("EPSG:4326", "EPSG:32648", *bbox)
        xs, ys = [], []
        for x in (x0, x1):
            for y in (y0, y1):
                col, row = ~transform * (x, y)
                xs.append(col)
                ys.append(row)
        c0, c1 = int(min(xs)) - 20, int(max(xs)) + 20
        r0, r1 = int(min(ys)) - 20, int(max(ys)) + 20
        exclude[max(0, r0) : min(h, r1), max(0, c0) : min(w, c1)] = 1

    pos = np.argwhere((labels > 0) & (exclude == 0))
    patches = []
    for _ in range(POSITIVE):
        r, c = pos[rng.integers(0, len(pos))]
        r = int(np.clip(r - PATCH // 2 + rng.integers(-20, 21), 0, h - PATCH))
        c = int(np.clip(c - PATCH // 2 + rng.integers(-20, 21), 0, w - PATCH))
        patches.append((r, c, 1))
    tries = 0
    while len(patches) < POSITIVE + NEGATIVE and tries < 50000:
        tries += 1
        r = int(rng.integers(0, h - PATCH))
        c = int(rng.integers(0, w - PATCH))
        if exclude[r : r + PATCH, c : c + PATCH].any():
            continue
        if labels[r : r + PATCH, c : c + PATCH].sum() == 0:
            patches.append((r, c, 0))
    rng.shuffle(patches)
    xs = np.stack([image[:, r : r + PATCH, c : c + PATCH] for r, c, _ in patches])
    ys = np.stack([labels[r : r + PATCH, c : c + PATCH] for r, c, _ in patches])[:, None]
    return xs.astype("float32"), ys.astype("float32")


def dice_loss(logits, target):
    import torch

    prob = torch.sigmoid(logits)
    num = 2 * (prob * target).sum(dim=(2, 3)) + 1
    den = prob.sum(dim=(2, 3)) + target.sum(dim=(2, 3)) + 1
    return 1 - (num / den).mean()


def train(xs, ys, mean, std):
    import torch
    from torch.utils.data import DataLoader, TensorDataset
    import segmentation_models_pytorch as smp

    device = "cuda" if torch.cuda.is_available() else "cpu"
    n = len(xs)
    cut = int(n * 0.85)
    train_ds = TensorDataset(torch.from_numpy(xs[:cut]), torch.from_numpy(ys[:cut]))
    val_ds = TensorDataset(torch.from_numpy(xs[cut:]), torch.from_numpy(ys[cut:]))
    train_dl = DataLoader(train_ds, batch_size=BATCH, shuffle=True, num_workers=0)
    val_dl = DataLoader(val_ds, batch_size=BATCH, shuffle=False)
    model = smp.Unet(
        encoder_name="resnet18",
        encoder_weights="imagenet",
        in_channels=4,
        classes=1,
        activation=None,
    ).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=EPOCHS)
    bce = torch.nn.BCEWithLogitsLoss()
    best = -1.0
    for epoch in range(EPOCHS):
        model.train()
        total = 0.0
        for xb, yb in train_dl:
            xb = (xb - mean) / std
            xb, yb = xb.to(device), yb.to(device)
            opt.zero_grad()
            logit = model(xb)
            loss = bce(logit, yb) + dice_loss(logit, yb)
            loss.backward()
            opt.step()
            total += float(loss)
        sched.step()
        model.eval()
        inter = union = 0
        vloss = 0.0
        with torch.no_grad():
            for xb, yb in val_dl:
                xb = (xb - mean) / std
                xb, yb = xb.to(device), yb.to(device)
                logit = model(xb)
                vloss += float(bce(logit, yb) + dice_loss(logit, yb))
                pred = (torch.sigmoid(logit) > 0.5).float()
                inter += float((pred * yb).sum())
                union += float(((pred + yb) > 0).sum())
        iou = inter / max(union, 1)
        print(
            f"epoch {epoch + 1}/{EPOCHS}  train {total / len(train_dl):.3f}  "
            f"val {vloss / max(len(val_dl), 1):.3f}  IoU {iou:.3f}",
            flush=True,
        )
        if iou > best:
            best = iou
            torch.save(
                {"model": model.state_dict(), "mean": mean, "std": std},
                RAW / "model.pt",
            )
    return model, best


def predict_crop(model, stack, mean, std):
    import torch

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model.eval()
    x = (stack - mean) / std
    h, w = x.shape[1:]
    ph = (32 - h % 32) % 32
    pw = (32 - w % 32) % 32
    x = np.pad(x, ((0, 0), (0, ph), (0, pw)), mode="reflect")
    with torch.no_grad():
        logit = model(torch.from_numpy(x[None]).float().to(device))
        prob = torch.sigmoid(logit)[0, 0].cpu().numpy()
    return prob[:h, :w]


def stretch(rgb: np.ndarray) -> np.ndarray:
    out = np.zeros_like(rgb)
    for i in range(3):
        lo, hi = np.percentile(rgb[i], (2, 98))
        out[i] = np.clip((rgb[i] - lo) / max(hi - lo, 1e-6), 0, 1)
    return (out.transpose(1, 2, 0) * 255).astype("uint8")


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(42)

    print("取 Sentinel-2 影像", flush=True)
    target = search(TRAIN_BBOX, TARGET_RANGE)
    baseline = search(TRAIN_BBOX, BASELINE_RANGE)
    image, transform, _ = read_stack(target, TRAIN_BBOX)
    print("训练影像", image.shape, flush=True)

    polys = district_polygons()
    labels = rasterize(
        [(transform_geom("EPSG:4326", "EPSG:32648", p.__geo_interface__), 1) for p in polys],
        out_shape=image.shape[1:],
        transform=transform,
        fill=0,
        all_touched=True,
        dtype="uint8",
    )
    labels = ndimage.binary_dilation(labels, iterations=1).astype("uint8")
    print(f"标签像素 {int(labels.sum())}，建筑 {len(polys)}", flush=True)

    xs, ys = patch_dataset(image, labels, transform, list(AREAS.values()), rng)
    mean = xs.mean(axis=(0, 2, 3), keepdims=True)
    std = xs.std(axis=(0, 2, 3), keepdims=True) + 1e-6
    print(f"样本 {len(xs)}，正样本 {int(ys.sum())} 像素", flush=True)
    if (RAW / "model.pt").exists():
        import torch
        import segmentation_models_pytorch as smp

        device = "cuda" if torch.cuda.is_available() else "cpu"
        model = smp.Unet(encoder_name="resnet18", encoder_weights=None, in_channels=4, classes=1).to(device)
        model.load_state_dict(torch.load(RAW / "model.pt", map_location=device, weights_only=False)["model"])
        model.eval()
        print("复用已训练模型", flush=True)
    else:
        model, best = train(xs, ys, mean.reshape(4, 1, 1), std.reshape(4, 1, 1))
        print(f"最佳验证 IoU {best:.3f}", flush=True)

    all_features = []
    for name, bbox in AREAS.items():
        tstack, ttransform, _ = read_stack(target, bbox)
        bstack, btransform, bscl = read_stack(baseline, bbox)
        if bstack.shape[1:] != tstack.shape[1:]:
            fixed = np.zeros_like(tstack)
            for i in range(4):
                reproject(
                    bstack[i],
                    fixed[i],
                    src_transform=btransform,
                    src_crs="EPSG:32648",
                    dst_transform=ttransform,
                    dst_crs="EPSG:32648",
                    resampling=Resampling.bilinear,
                )
            bstack = fixed
        # 云掩膜：2022 年影像的 SCL 里云/云影不参与变化分
        cloud = np.zeros(tstack.shape[1:], bool)
        if bscl is not None:
            h, w = tstack.shape[1:]
            if bscl.shape != (h, w):
                bscl = ndimage.zoom(bscl, (h / bscl.shape[0], w / bscl.shape[1]), order=0)
                bscl = bscl[:h, :w]
            cloud = np.isin(bscl, [3, 8, 9, 10, 11])
        prob = predict_crop(model, tstack, mean.reshape(4, 1, 1), std.reshape(4, 1, 1))

        rgb = stretch(tstack[:3])
        bright_t = tstack[:3].mean(axis=0)
        bright_b = bstack[:3].mean(axis=0)
        ndvi_t = (tstack[3] - tstack[0]) / (tstack[3] + tstack[0] + 1e-6)
        ndvi_b = (bstack[3] - bstack[0]) / (bstack[3] + bstack[0] + 1e-6)
        change = np.maximum(0, bright_t - bright_b) * 0.5 + np.maximum(0, ndvi_b - ndvi_t) * 0.5
        change[cloud] = 0

        existing = rasterize(
            [(transform_geom("EPSG:4326", "EPSG:32648", p.__geo_interface__), 1) for p in polys],
            out_shape=prob.shape,
            transform=ttransform,
            fill=0,
            all_touched=True,
            dtype="uint8",
        )
        existing = ndimage.binary_dilation(existing, iterations=1)

        mask = prob > THRESHOLD
        mask = ndimage.binary_closing(mask, iterations=1)
        mask = ndimage.binary_opening(mask, iterations=1)
        mask &= ~existing
        mask &= ndvi_t < 0.5
        mask &= bright_t > 0.12
        mask &= change > 0.003

        geoms = []
        for geom, val in shapes(mask.astype("uint8"), transform=ttransform):
            if val != 1:
                continue
            p = shape(geom)
            if p.area < 2:
                continue
            m2 = p.area
            if not (MIN_AREA_M2 <= m2 <= MAX_AREA_M2):
                continue
            compact = 4 * np.pi * p.area / max(p.length**2, 1e-6)
            if compact < 0.25:
                continue
            inside = rasterio.features.geometry_mask(
                [geom], out_shape=prob.shape, transform=ttransform, invert=True
            )
            geoms.append(
                {
                    "type": "Feature",
                    "geometry": transform_geom("EPSG:32648", "EPSG:4326", geom),
                    "properties": {
                        "area_m2": round(m2),
                        "compactness": round(float(compact), 2),
                        "prob": round(float(prob[inside].mean()), 3),
                        "ndvi": round(float(ndvi_t[inside].mean()), 3),
                        "change": round(float(change[inside].mean()), 4),
                        "source": "s2_unet_pilot",
                    },
                }
            )
        print(f"{name}: 候选 {len(geoms)} 个", flush=True)
        for f in geoms:
            f["properties"]["area"] = name
        all_features.extend(geoms)
        (OUT / f"{name}-candidates.geojson").write_text(
            json.dumps({"type": "FeatureCollection", "features": geoms}, ensure_ascii=False),
            encoding="utf-8",
        )

        from PIL import Image, ImageDraw

        pil = Image.fromarray(rgb).resize((rgb.shape[1] * 6, rgb.shape[0] * 6), Image.NEAREST)
        dr = ImageDraw.Draw(pil)
        to_utm = Transformer.from_crs("EPSG:4326", "EPSG:32648", always_xy=True)

        def pixel(lon, lat):
            x, y = to_utm.transform(lon, lat)
            col = (x - ttransform.c) / ttransform.a
            row = (y - ttransform.f) / ttransform.e
            return col * 6, row * 6

        # 现有轮廓蓝线
        for p in polys:
            x0, y0, x1, y1 = p.bounds
            if x0 > bbox[2] or x1 < bbox[0] or y0 > bbox[3] or y1 < bbox[1]:
                continue
            pts = [pixel(lon, lat) for lon, lat in p.exterior.coords]
            if len(pts) > 2 and -100 < min(x for x, _ in pts) and max(x for x, _ in pts) < pil.width + 100:
                dr.line(pts, fill=(60, 120, 255), width=2)
        for f in geoms:
            pts = [pixel(lon, lat) for lon, lat in f["geometry"]["coordinates"][0]]
            if len(pts) > 2:
                dr.line(pts + [pts[0]], fill=(255, 30, 30), width=3)
        pil.save(OUT / f"{name}-candidates.png")

    (OUT / "candidates.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": all_features}, ensure_ascii=False),
        encoding="utf-8",
    )
    print("完成：见", OUT, flush=True)


if __name__ == "__main__":
    main()
