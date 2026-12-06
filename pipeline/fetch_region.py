"""下载片区以外的区域数据：成都地铁线路与车站、可达车站周边的步行网、远景底图。

只负责下载并缓存到 pipeline/raw/，处理在 build_region.py 里做。
分两步，是因为步行网要按"30 分钟内可能到达的车站"去取，得先有地铁数据：

    python pipeline/fetch_region.py metro      # 地铁线路、车站、出入口
    python pipeline/fetch_region.py walk       # 片区周边与候选车站周边的步行网（需先跑 build_region.py --candidates）
    python pipeline/fetch_region.py basemap    # 远景底图：主干道与水系
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_district as bd  # noqa: E402
from sites import SITES, get_site  # noqa: E402


def fetch_metro() -> None:
    bbox = bd.SITE.metro_bbox
    if bbox is None:
        print(f"{bd.SITE.label}没有地铁，跳过", file=sys.stderr)
        return
    bd.overpass(
        f"""
[out:json][timeout:300];
relation["route"="subway"]({bbox});
out geom;
""",
        bd.bd.RAW / "region-metro-routes.json",
    )
    bd.overpass(
        f"""
[out:json][timeout:180];
(
  node["railway"="subway_entrance"]({bbox});
  node["railway"="station"]["station"="subway"]({bbox});
  node["public_transport"="station"]["subway"="yes"]({bbox});
);
out body;
""",
        bd.bd.RAW / "region-metro-nodes.json",
    )


def fetch_walk() -> None:
    """按 raw/region-candidates.json 里的圆（车站周边）与片区外框取步行网"""
    spec = json.loads((bd.RAW / "region-candidates.json").read_text(encoding="utf-8"))
    parts = [f'way["highway"]({spec["bbox"]});']
    for c in spec["circles"]:
        parts.append(f'way["highway"](around:{c["r"]:.0f},{c["lat"]:.6f},{c["lon"]:.6f});')
    body = "\n  ".join(parts)
    bd.overpass(
        f"""
[out:json][timeout:600][maxsize:1073741824];
(
  {body}
);
out geom tags;
""",
        bd.RAW / "region-walk.json",
    )


def fetch_basemap() -> None:
    spec = json.loads((bd.RAW / "region-candidates.json").read_text(encoding="utf-8"))
    q = spec["basemapBbox"]
    bd.overpass(
        f"""
[out:json][timeout:600][maxsize:1073741824];
(
  way["highway"~"^(motorway|trunk|primary|secondary)$"]({q});
  way["waterway"="river"]({q});
  way["natural"="water"]["water"~"^(river|lake|reservoir|pond)$"]({q});
  relation["natural"="water"]({q});
);
out geom tags;
""",
        bd.RAW / "region-basemap.json",
    )


if __name__ == "__main__":
    import argparse

    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="shizishan", choices=sorted(SITES), help="片区（默认狮子山）")
    ap.add_argument("steps", nargs="*", choices=("metro", "walk", "basemap"))
    args = ap.parse_args()
    bd.configure(get_site(args.site))
    steps = {"metro": fetch_metro, "walk": fetch_walk, "basemap": fetch_basemap}
    for name in args.steps or ["metro"]:
        steps[name]()
        print(f"{name} 完成", file=sys.stderr)
