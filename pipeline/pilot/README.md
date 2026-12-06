# Sentinel-2 建筑推断试点（遂宁校区 + 河东一期）

> 校区候选已废弃：这次 10 m 影像试点把操场等误检成楼，校区已改用本机 ArcGIS Pro 的
> `Ver2BDS` 校园建筑标定（见 `pipeline/suining/school_buildings.geojson`）。`campus-candidates.*`
> 与合并文件已撤下；`hedong-candidates.*` 仅保留作试点记录。


只做候选，不写进 `public/data`。用于判断“开放权重模型 + 较新卫星影像”能不能补出可用的建筑轮廓。

## 数据与方法

- 影像：Sentinel-2 L2A，瓦片 48RWU，10 m。目标期 2026-05-05（云量 0.001%），基线 2022-03-07（云量 0.007%）。
- 训练区：105.55–105.66E、30.49–30.57N；两个试点区（校区、河东一期）各外扩 200 m 后从训练样本里留出。
- 标签：现有 CBMF + Overture 建筑轮廓栅格化到 10 m（32242 个正像素，1990 栋）。
- 模型：ImageNet 预训练 ResNet18 编码器 + U-Net 解码器（segmentation-models-pytorch），输入 B02/B03/B04/B08 四通道；1400 个正样本 + 1400 个负样本，128×128，8 epoch；最佳验证 IoU 0.658。
- 后处理：概率 > 0.5，形态学开闭，面积 250–6000 ㎡，紧凑度 > 0.25，NDVI < 0.5，2022→2026 亮度/NDVI 变化 > 0.003，剔除与现有轮廓重叠的像素。

## 结果

- 校区候选已撤下：这次 10 m 影像把操场、服务区等误检成楼，不能用来改校区；校区已改用 `Ver2BDS` 标定。
- 河东一期：12 个候选，300–1200 ㎡，概率 0.49–0.96；分布在东海岸、尚城雅庭/澜庭、中铁龙城/尚城、奥城花园南区、遂宁电力公司附近。
- 叠加图：蓝线是现有 CBMF/Overture 轮廓，红线是模型候选。

## 限制

- 10 m 影像下，候选是近似块状轮廓，边界误差约 5–10 m；小楼、密集步梯和塔楼会漏检或粘连。
- 训练标签只覆盖已有建筑，新增建筑是“未标注正样本”，模型召回有限；部分候选可能是道路、树冠或屋顶色差造成的误检。
- 这是“推断”结果，不是测绘成果；要进正式数据，需要人工逐块核对（最好用 2 m CBERS-04A / 0.8 m 高分二号或现场），并在前端标成单独的 `inferred` 来源，不能与 CBMF 静默混用。

## 文件

- `pipeline/pilot_s2_buildings.py`：完整脚本（下载影像、训练、预测、出图）。
- `pipeline/pilot/out/hedong-candidates.geojson`、`hedong-candidates.png`
- 模型与影像缓存：`pipeline/raw/suining/pilot/`（不进仓库）

重跑：`python pipeline/pilot_s2_buildings.py`。依赖 `torch`、`segmentation-models-pytorch`、`rasterio`、`shapely`、`scipy`。
