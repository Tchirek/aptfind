"""Overture Maps 建筑轮廓：补 CBMF 没覆盖到的楼（新校区、近年新建小区）。

Overture 的建筑主题把 OSM、East Asian Buildings（CC BY 4.0）等来源合成一份，
遂宁一带的轮廓比 OSM 全，但几乎不带高度、层数与用途；这里只取轮廓与少量属性，
高度由 build_district.py 用同位置的 CBMF 楼高或邻近楼高推算。

数据按需从 Overture 的 S3 发布版读取，结果缓存在 pipeline/raw/<site>/overture-buildings.json，
原始数据不进仓库。发布版固定，保证多次构建一致。
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import shapely

from sites import Site

RELEASE = "2026-11-18.0"
STAC_CATALOG = "https://stac.overturemaps.org/catalog.json"
STAC_INDEX = f"https://stac.overturemaps.org/{RELEASE}/collections.parquet"
S3_BASE = "https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com"


def _download(url: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "aptfind-pipeline/0.3"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        path.write_bytes(resp.read())


def load(site: Site, bounds: dict[str, float]) -> list[dict]:
    """取片区外框内的 Overture 建筑；有缓存就直接读。"""
    cache = site.raw / "overture-buildings.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    import duckdb

    site.raw.mkdir(parents=True, exist_ok=True)
    stac = site.raw / "overture-stac.parquet"
    if not stac.exists():
        _download(STAC_INDEX, stac)

    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial;")
    con.execute("SET s3_region='us-west-2'; SET enable_http_metadata_cache=true; SET geometry_always_xy=true;")
    s, w, n, e = bounds["south"], bounds["west"], bounds["north"], bounds["east"]
    files = [
        r[0]
        for r in con.execute(
            f"""
            SELECT assets.aws.href FROM read_parquet('{stac.as_posix()}')
            WHERE collection = 'building'
              AND bbox.xmax > {w} AND bbox.xmin < {e}
              AND bbox.ymax > {s} AND bbox.ymin < {n}
            """
        ).fetchall()
    ]
    rows: dict[str, dict] = {}
    for url in files:
        print(f"Overture：读取 {url.rsplit('/', 1)[-1]}", flush=True)
        for rid, name, height, floors, cls, wkb in con.execute(
            f"""
            SELECT id, names.primary, height, num_floors, class, ST_AsWKB(geometry)
            FROM read_parquet('{url}')
            WHERE bbox.xmin < {e} AND bbox.xmax > {w}
              AND bbox.ymin < {n} AND bbox.ymax > {s}
            """
        ).fetchall():
            geom = shapely.wkb.loads(wkb)
            rows[rid] = {
                "id": rid,
                "name": name if isinstance(name, str) else None,
                "height": float(height) if height is not None else None,
                "floors": int(floors) if floors is not None else None,
                "class": cls if isinstance(cls, str) else None,
                "wkt": geom.wkt,
            }
    out = list(rows.values())
    cache.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Overture：{len(out)} 栋，缓存到 {cache.relative_to(site.raw.parent.parent.parent)}")
    return out
