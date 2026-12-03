[English](README.md) · **简体中文**

# 卫星离线地图（MBTiles）

GPS Epoch 页面把 GPS 轨迹画在本地的 MBTiles 地图上，使用时不会联网下载图块。仓库不附带地图包，需要你自己准备。地图可以是世界上任何地方，只要地图包覆盖你的 GPS 轨迹范围即可。

## 地图包的要求

| 项目 | 要求 |
| --- | --- |
| 格式 | MBTiles（SQLite），栅格图块，256 × 256 px，JPEG 或 PNG，行号为 MBTiles 标准的 TMS 排列 |
| `metadata` 表 | 需要 `minzoom`、`maxzoom`；建议提供 `bounds`（`西,南,东,北`，WGS84 度），软件据此判断地图是否覆盖轨迹 |
| 地图类型 | `metadata` 中的 `hmet_map_type`：`satellite`（卫星，缺省值）或 `road`（道路） |
| 缩放级别 | 建议 z8–z14。级别越高、范围越大，文件越大 |
| 文件名 | 任意，扩展名为 `.mbtiles` |

## 放在哪里，怎么导入

把 `.mbtiles` 文件复制到 `software/basemaps/`（也可放在仓库根目录的 `data/basemaps/`）。不需要在软件里手动导入：打开 GPS Epoch 页面时，软件会在这些文件夹中选出覆盖当前轨迹、且最大缩放级别最高的地图包，并在地图工具栏的“卫星”模式中显示。放入文件后重新进入该页面即可。如果没有覆盖当前轨迹的地图包，页面会提示缺图，其余功能不受影响。

## 从哪里获得

推荐的数据来源：

- **卫星影像：** [EOX Sentinel-2 cloudless](https://cloudless.eox.at)（也可在 [s2maps.eu](https://s2maps.eu) 浏览），全球覆盖。许可为 CC BY-NC-SA 4.0，仅限非商业使用，必须署名，见 [EOX 非商业许可](https://cloudless.eox.at/license-non-commercial)。请遵守其使用条款，只下载自己需要的小范围，不要批量抓取全球图块。
- **自行制作：** 用 [QGIS](https://qgis.org) 的“Generate XYZ tiles (MBTiles)”工具，可以把任意栅格图层（包括你有权使用的影像）导出为 MBTiles。导出后请核对 `metadata` 表中有上表所需的字段。

本仓库也提供一个脚本，从 EOX 下载指定范围的卫星图块并生成符合要求的地图包：

```powershell
python software\scripts\maintenance\prepare_basemaps.py --satellite --bounds 西,南,东,北 --name 地区名 --plan
python software\scripts\maintenance\prepare_basemaps.py --satellite --bounds 西,南,东,北 --name 地区名
```

- `--bounds`：范围，WGS84 度，例如 `--bounds 139.60,35.60,139.80,35.75`。
- `--name`：生成文件名的前缀，只能用字母、数字、`-` 和 `_`。
- `--plan`：只显示图块数量，不下载。建议先运行它估算范围大小。
- `--maxzoom`：最大缩放级别，13–16，默认 14。
- `--budget-mb`：体积上限，默认 25 MB。超限或缺图会中止，不会安装不完整的地图，也不会覆盖已有文件。

成功后脚本把地图包安装到 `software/basemaps/`，并在工作目录（默认 `TMP/basemaps/`）留下记录大小、SHA-256 和范围的 `manifest.json`。

## 道路地图（可选）

软件也支持道路类型的 MBTiles：在 `metadata` 中设置 `hmet_map_type` 为 `road`，同样放入上述文件夹，地图工具栏即可切换到“道路”。可用已有的 OSM 离线图块（例如 [download.tiles.coalition.space](https://download.tiles.coalition.space) 提供的区域下载）制作；脚本支持把覆盖 `--bounds` 的 XYZ PNG ZIP（`z/x/y.png`）转换为道路地图包：

```powershell
python software\scripts\maintenance\prepare_basemaps.py --road-zip 图块.zip --bounds 西,南,东,北 --name 地区名
```

请不要从 `tile.openstreetmap.org` 公共服务器批量下载图块。若没有道路类型的地图包，页面会提示缺失，不会用卫星图代替。

## 许可与署名

- 卫星影像（EOX）：CC BY-NC-SA 4.0，仅限非商业，署名为 “EOxCloudless, EOX IT Services GmbH（Contains modified Copernicus Sentinel data）”，衍生地图包需以相同方式共享。
- 道路数据（OpenStreetMap）：ODbL 1.0，需保留 “© OpenStreetMap contributors”。

汇总见 [THIRD_PARTY_NOTICES.zh-CN.md](../../docs/THIRD_PARTY_NOTICES.zh-CN.md)。
