# 杭州道路／卫星离线地图（本地生成）

GPS Epoch 页面使用本地 MBTiles 离线底图，交互时不会联网下载。仓库不附带 `.mbtiles` 底图包：底图数据的许可条款（非商用／署名要求）与体积决定了它们不随仓库分发，需按本说明在本机生成，成功后安装到 `software/basemaps/`。

## 计划覆盖与体积

WGS84 范围：119.80,30.10,120.40,30.50。覆盖杭州市区及示例 GPS 轨迹所在范围，不是整个杭州行政区域。
道路建议 z8–z15，卫星建议 z8–z14；两套各限制 25 MB，总目标 50 MB。预算超限或缺图会中止，不安装不完整地图，也不覆盖既有地图。放大层级不代表影像原始分辨率提高。

## 来源

道路：https://download.tiles.coalition.space/ ，使用其明确支持离线区域下载的 OSM Bright、256px XYZ PNG ZIP。FAQ 明确允许其他软件使用，要求保留 OpenStreetMap 署名；服务方表示每周更新底层数据。不得使用 tile.openstreetmap.org 公共服务器批量下载。

卫星：EOX Sentinel-2 cloudless 2025，CC BY-NC-SA 4.0，仅适用于符合非商业许可的用途；不是实时卫星影像。来源与必需署名见 https://cloudless.eox.at/license-non-commercial 。发布商用软件前需另行取得适当许可。

## 准备命令

从项目根运行（需要允许联网的本机终端）。先在道路下载站选择上述范围、z8–z15、单一 OSM Bright 样式并下载 ZIP。脚本不会自动访问 OSM 公共图块服务器。

```powershell
software/scripts/dev_env.bat run python scripts/maintenance/prepare_hangzhou_basemaps.py --satellite --task-dir <项目根>/TMP/tasks/<日期-basemaps>
software/scripts/dev_env.bat run python scripts/maintenance/prepare_hangzhou_basemaps.py --road-zip <实际ZIP绝对路径> --task-dir <项目根>/TMP/tasks/<日期-basemaps>
```

增加 `--plan` 可只查看图块数量。脚本验证图块尺寸、覆盖完整性、TMS 行号、SQLite 完整性及体积，成功后安装到 software/basemaps，并在任务目录留下 SHA256、大小、范围和来源 manifest。失败数据库保留在任务目录，不会成为软件候选底图。道路 ZIP 必须覆盖整个指定矩形范围与所有层级；只下载多边形可能缺少边缘图块。

成功后重新进入 GPS Epoch 页面，地图工具栏可切换道路／卫星。当前没有道路包时会提示缺失，不会把卫星图冒充道路图。页面按当前轨迹范围和所选模式查找底图；若所选模式或区域没有匹配底图，会显示缺图提示，不会用另一种地图模式冒充。AIS 的 GPS 文件仍作为原始来源保留，这不表示 GPS 已自动转换成统一 gaze 表。
