"""片区参数：一套管线跑多个片区，默认仍是狮子山。

每个片区一份参数：投影原点、核心区、原始数据与输出目录、公开信息表的位置。
狮子山的路径与数值保持原样；新增片区放在 pipeline/<slug>/ 与 public/data/<slug>/。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_ROOT = ROOT / "pipeline" / "raw"
DATA_ROOT = ROOT / "public" / "data"
SUINING = ROOT / "pipeline" / "suining"


@dataclass(frozen=True)
class Site:
    slug: str
    label: str
    description: str
    # 投影原点（WGS-84），也是场景坐标原点
    origin: tuple[float, float]
    # 逐窗日照的核心区（约 2 km 见方；遂宁要跨河东一期与科教园，范围更大）
    core: dict[str, float]
    # 核心区外再扩一段，只作为遮挡物
    buffer_deg: float
    raw: Path
    out: Path
    # 前端数据目录（相对 public/），狮子山为空
    data_dir: str
    compound_info: Path
    compound_heights: Path
    primary_schools: Path
    school_catchment: Path
    survey: Path
    names: Path
    names_todo: Path
    survey_todo: Path
    # 区域数据的地铁取数范围；没有地铁的城市为 None
    metro_bbox: str | None
    # 高德采集范围：设施、校内建筑、品牌（外扩）、大型商超（再外扩）
    amap_bounds: dict[str, float]
    amap_campus: dict[str, float] | None
    amap_wide: dict[str, float] | None
    amap_wider: dict[str, float] | None
    # 认定校园地块的关键词，全部命中才算（用于校园边界与无名楼清单）
    campus_keywords: tuple[str, ...]
    # 建筑轮廓的补充来源；None 表示只用 CBMF（狮子山保持原样）
    supplement: str | None = None
    # 校园建筑的人工标定（ArcGIS Pro 导出的 GeoJSON，name/height）；有则替换校园内的 CBMF/补充楼
    school_buildings: Path | None = None
    # 单栋建筑的高度覆盖（公开资料明确层数、但 CBMF 高度明显失真的楼）；按楼名匹配
    building_heights: Path | None = None
    # 卫星影像 + SAM 自动分割补的河东一期建筑轮廓（推断，非实测）
    imagery_buildings: Path | None = None
    # 按高德楼号/实地布局手工补的塔楼（奥城北区 4/5/6 + 1/2/30/31/33）
    layout_towers: Path | None = None
    credits: tuple[str, ...] = ()

    @property
    def amap(self) -> Path:
        return self.raw / "amap"

    @property
    def district_json(self) -> Path:
        return self.out / "district.json"

    @property
    def region_json(self) -> Path:
        return self.out / "region.json"


SHIZISHAN = Site(
    slug="shizishan",
    label="狮子山",
    description="成都·狮子山片区",
    origin=(30.6160, 104.1200),
    core=dict(south=30.6070, west=104.1090, north=30.6250, east=104.1310),
    buffer_deg=0.0035,
    raw=RAW_ROOT,
    out=DATA_ROOT,
    data_dir="",
    compound_info=ROOT / "pipeline" / "compound_info.csv",
    compound_heights=ROOT / "pipeline" / "compound_heights.csv",
    primary_schools=ROOT / "pipeline" / "primary_schools.csv",
    school_catchment=ROOT / "pipeline" / "school_catchment.csv",
    survey=ROOT / "pipeline" / "survey.csv",
    names=ROOT / "pipeline" / "names.csv",
    names_todo=ROOT / "pipeline" / "names_todo.csv",
    survey_todo=ROOT / "pipeline" / "survey_todo.csv",
    metro_bbox="30.30,103.70,30.95,104.50",
    amap_bounds=dict(south=30.6035, west=104.1055, north=30.6285, east=104.1345),
    amap_campus=dict(south=30.6105, west=104.1125, north=30.6215, east=104.1265),
    amap_wide=dict(south=30.578, west=104.075, north=30.655, east=104.165),
    amap_wider=dict(south=30.545, west=104.035, north=30.69, east=104.205),
    campus_keywords=("师范大学", "狮子山"),
)

SUINING_SITE = Site(
    slug="suining",
    label="遂宁·河东",
    description="遂宁·河东新区（四川师范大学遂宁校区一带）",
    # 川师大遂宁校区（河东新区科创西路 88 号），场景原点放在校园
    origin=(30.55135, 105.62245),
    # 北到东升路、南到灵云路，西到德水路、东到校园以东：河东一期与科教园都在核心区
    core=dict(south=30.5120, west=105.5730, north=30.5585, east=105.6370),
    buffer_deg=0.0035,
    raw=RAW_ROOT / "suining",
    out=DATA_ROOT / "suining",
    data_dir="suining/",
    compound_info=SUINING / "compound_info.csv",
    compound_heights=SUINING / "compound_heights.csv",
    primary_schools=SUINING / "primary_schools.csv",
    school_catchment=SUINING / "school_catchment.csv",
    survey=SUINING / "survey.csv",
    names=SUINING / "names.csv",
    names_todo=SUINING / "names_todo.csv",
    survey_todo=SUINING / "survey_todo.csv",
    metro_bbox=None,
    amap_bounds=dict(south=30.508, west=105.569, north=30.562, east=105.641),
    amap_campus=dict(south=30.5455, west=105.6165, north=30.5575, east=105.6290),
    amap_wide=dict(south=30.489, west=105.545, north=30.581, east=105.664),
    amap_wider=dict(south=30.458, west=105.515, north=30.612, east=105.695),
    campus_keywords=("师范大学",),
    supplement="overture",
    school_buildings=SUINING / "school_buildings.geojson",
    building_heights=SUINING / "building_heights.csv",
    imagery_buildings=SUINING / "imagery_buildings.geojson",
    layout_towers=SUINING / "aocheng_towers.geojson",
    credits=(
        "建筑：CBMF 影像较早；用 Overture Maps（2026-11-18 发布版，East Asian Buildings，CC BY 4.0）"
        "补了 CBMF 没有的楼；川师大遂宁校区改用本机 ArcGIS Pro 的学校建筑标定（Ver2BDS，63 个建筑/构件，"
        "带名称与高度）替换校园内的 CBMF/Overture 轮廓，校区以外的楼仍按 CBMF 与 Overture 的数据；"
        "市民中心与敏捷·锦绣源著/珑玥府按公开资料校正层数；"
        "河东一期缺失的部分建筑由高德卫星影像 + SAM 自动分割补充（推断，未逐栋实测）",
        "房价、租金：房天下、安居客等平台公开的小区页与挂牌信息，2026 年 11 月读取；"
        "房价为小区挂牌参考价，租金为整租折算",
        "车流人流：沿用既有的时间规律（成都交管与地铁的分时规律、国务院节假日安排、学校校历）推算，"
        "未取得遂宁本地的逐路流量监测数据，只作相对强弱的参考",
    ),
)

SITES = {s.slug: s for s in (SHIZISHAN, SUINING_SITE)}


def get_site(slug: str) -> Site:
    try:
        return SITES[slug]
    except KeyError:
        raise SystemExit(f"未知片区 {slug}，可选：{'、'.join(SITES)}") from None
