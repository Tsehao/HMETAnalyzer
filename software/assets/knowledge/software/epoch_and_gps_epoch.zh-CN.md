# Epoch 标注、GPS 地理围栏分段与复核导出

## 实验设计与因子水平（Frame Epoch 与 GPS Epoch 共用）

在 HMET Analyzer 中，**Frame Epoch**、**GPS Epoch** 与**复核（Review / Epoch Review）**共用同一套项目级实验设计（Experiment Design）。分析人员需要先在任意 Epoch 页面右侧面板的**因子（Factor）**与**水平（Level）**下拉列表中定义自变量结构：点击列表底部的**添加因子（Add factor）**新建因子（例如“道路类型 / Road type”），选中该因子后点击**添加水平（Add level）**添加水平（例如“高速公路 / Highway”）。每个项目内的所有录制共享这套因子和水平，新增或修改后会双向同步到 Frame Epoch、GPS Epoch 与 Epoch Review 页面。

单个 Epoch 区间只绑定一个**因子（Factor）**和一个**水平（Level）**。界面中的区间编码按`因子_水平`格式显示（超过 18 个字符时保留首尾、省略中间），旧提示语中的 `A1、A2、B1…` 也对应同一套因子与水平映射。同一录制中，**不同因子**的时间区间可以重叠（例如基于 GPS 地理围栏计算的道路区段与基于视频帧手动标注的任务阶段），而**同一因子**下的区间不能重叠。若移除已被已保存区间、GPS 地理围栏或标记规则引用的因子或水平，系统会弹出确认对话框，说明受影响的区间数、已锁定录制数、解绑的 GPS 区域数及待删除的规则数，确认删除后才会解除绑定并释放相关条目。

## Frame Epoch 手动区间标注与视频时间轴

在左侧栏**Epoch › Frame Epoch**中，左侧列表展示项目录制及其状态（如 `AOI 已复核`、`Epoch 草稿`、`Epoch 已完成`），行首复选框用于后续按标记批量生成区间。舞台顶部提供**视频与事件来源（Video and event source）**下拉框，用于切换原场景视频或已同步的外部视频及对应事件运行结果；若当前存在未保存的区间草稿，需先保存或取消后才能切换数据源。工具栏还提供**注视（Gaze）**、**轨迹（Trail）**、**事件（Events）**、**Epoch（Epochs）**、**掩膜（Mask）**与**语义（Semantic）**叠加开关，底部时间轴同步显示事件、AOI 与按因子分行的 Epoch 轨道。

播放控制栏支持 `0.5x`、`1.0x`、`2.0x` 倍速，以及快捷键 `Space`（播放/暂停）、`Left`/`Right`（前后步进 1 帧）、`Shift+Left`/`Shift+Right`（前后步进 10 帧）、`I`（设为**起始帧 / START FRAME**）、`O`（设为**结束帧 / END FRAME**）和 `Ctrl+S`（保存区间）。标注时在右侧面板确认**起始帧（START FRAME）**与**结束帧（END FRAME）**（范围 `0` 至 `总帧数 - 1`，且起始帧不得晚于结束帧），选择**因子（Factor）**和**水平（Level）**后点击**保存 Epoch（Save epoch）**。已保存列表**已保存的 Epoch（Saved epochs）**会列出全部区间（GPS 自动生成条目带 `GPS` 徽章），点击条目可载入编辑并点击**更新 Epoch（Update epoch）**，点击右侧 `×` 可删除。确认无误后点击顶部**标记录制已完成（Mark recording complete）**锁定修订（点击**重新打开（Reopen）**可解锁），随后顶部会出现**导出（Export）**按钮，也可点击**管理版本…（Manage versions…）**管理 Epoch 修订版本。

### 通过标记文件批量生成区间（EpochMarkerDialog）

在 **Frame Epoch** 右侧面板点击**按标记生成…（Generate from markers…）**可打开三步向导对话框（`EpochMarkerDialog`），若左侧录制列表勾选了多条录制，对话框会进入批量生成模式。

第一步**标记来源（Marker source）**：点击**扫描候选（Scan candidates）**检索录制 `source` 目录或已绑定标记流中的候选文件，或点击**载入标记文件…（Load marker file…）**导入 `.csv` 或 `.json` 实验标记文件；也可以输入 `Code` 与**帧（Frame）**（可点**当前帧（Current frame）**读取视频当前帧号），手动**添加（Add）**、**应用修改（Apply changes）**或**删除（Delete）**标记行。

第二步**定义规则（Define rules）**：每条配对规则包含 `START` 代码（**START 代码 / START code**）、`END` 代码（**END 代码 / END code**）以及目标**因子（Factor）**与**水平（Level）**；规则遵循左闭右开语义（`START` 帧包含在内，`END` 帧不包含）。若有无需参与配对的休息或过渡代码，可在**忽略的代码（Ignored codes）**中用逗号分隔填写（例如 `REST,BREAK`），编辑后点击**添加规则（Add rule）**并点击**保存规则（Save rules）**。

第三步**预览与保存（Preview & save）**：选择**提交模式（Commit mode）**——**追加不重叠区间（Append non-overlapping intervals）**或**替换指定生成批次（Replace a generated batch）**——然后点击**生成预览（Generate preview）**。预览表显示**起始帧（Start frame）**、**结束帧（End frame）**、**条件（Condition）**、**开始标记（Start marker）**、**结束标记（End marker）**及**对齐残差 (ms)（Alignment residual (ms)）**，点击行可跳转至对应帧。确认无误后点击**保存生成区间（Save generated intervals）**并在警告条点击**确认（Confirm）**，系统将为单条或批量勾选录制生成新的 Epoch 草稿版本。

## GPS Epoch：轨迹对齐、离线底图与画中画回放

**Epoch › GPS Epoch** 用于结合车辆或被试 GPS 轨迹自动切分路段或空间条件。加载录制时，后台会读取 `source/gps.csv`（或用户通过流绑定关联的 GPS 文件），借助 `source/clock_sync.csv` 中的 `host_monotonic_ns` 与 `host_elapsed_realtime_ns` 锚点将单调时钟对齐到会话微秒时间轴；若外部视频已同步，点位同时携带对应的 `source_time_us`。如果时钟桥接缺失或时间不可对齐，系统不会猜测时间，而是直接提示未对齐原因。

离线地图在**设置（Settings）› 导入的底图（Imported basemaps）**中配置：点击**导入底图文件…（Import basemap files…）**或**打开文件夹（Open folder）**导入本地栅格 `.mbtiles` 文件（Web Mercator `EPSG:3857` 坐标系，PNG、JPEG 或 WebP 瓦片；行车场景建议缩放级别 10–17），并为每个文件指定**卫星（Satellite）**或**道路（Street map）**类型。软件不支持矢量瓦片（`.pbf`、矢量 MBTiles、PMTiles）以及采用 GCJ-02 / BD-09 偏移坐标系的国内在线图源（偏移可达数百米）。当轨迹所在区域没有匹配的离线 MBTiles 时，地图自动退回**矢量网格（备用）（Vector grid fallback）**；地图左上工具栏可在**道路（Road）**和**卫星（Satellite）**视图间切换。

地图舞台右上角默认开启**画中画（PiP）**小窗（显示`场景画中画 · 第 %1 帧 / Scene PiP · Frame %1`），顶部芯片可切换**跟随（Follow）**、**地理围栏（Geofences）**与**画中画（PiP）**；左下角仪表实时显示**速度 · 航向（SPEED · HEADING）**（单位 `km/h` 与 `°`）、**车辆 GPS（VEHICLE GPS）**与**光标 · 缩放（CURSOR · %1）**；右下角提供 `+`、`−` 与**适应（Fit）**按钮。点击轨迹点或播放视频时，场景帧与地图光标保持双向同步。

### 绘制地理围栏与自动计算 Epoch 区间

**GPS Epoch** 的绘制工具在项目至少存在一个带水平的因子后才解锁。切换到右侧**地理围栏（Geofences）**标签后，先在底部**新区域的自动绑定目标（Auto-bind target for new zones）**选择默认**因子（Factor）**和**水平（Level）**。地图工具栏提供**平移（Pan）**、**圆形（Circle）**（手绘最小半径 10.0 m，调整下限 5.0 m）、**多边形（Polygon）**（点击至少 3 个顶点，按 `Return` 或点**完成（Finish）**闭合，`Escape` 清空草稿）与**编辑顶点（Edit pts）**（拖动 `P1–Pn` 顶点或圆半径手柄），并配**撤销（Undo）**与**删除（Del）**；**+ 多边形（+ Poly）**和**+ 圆形（+ Circ）**可在当前 GPS 点附近快速建区（默认圆半径 80.0 m）。

选中区域后，可修改**区域名称（Zone name）**、绑定因子/水平及四项**所选区域的匹配规则（Rules for the selected zone）**：
- **最短停留(s)（MIN DWELL(s)）**：触发有效进入的最短停留时长，默认 `0.5 s`（`500 ms`）。
- **合并(s)（MERGE(s)）**：同一区域两次命中合并的最大间隔，默认 `1.5 s`（`1500 ms`），间隔不超过该值且中间无其他区域命中时合并。
- **缓冲(m)（BUF(m)）**：围栏边界外扩缓冲距离，默认 `3 m`。
- **优先级（PRIO）**：正整数（≥ 1），多个围栏重叠时数值更小者优先。

在左侧勾选一条或多条录制并点击**计算分段（Compute Epochs from Geofences）**，系统按轨迹进出计算草稿区间；同因子手动区间不会被覆盖（重叠处自动裁切避让），不同因子区间可并行保留。需要手工补充或覆盖时，切换到**手动帧（Manual frame）**标签输入起止帧并点击**保存手动区间（Save manual interval）**，完成后点击顶部**标记录制已完成（Mark recording complete）**。

## Epoch 复核：边界核对、定稿发布与结构化导出

**Epoch › 复核（Review / Epoch Review）**提供场景视频与同步 **GPS 轨迹上下文（GPS Trajectory Context）**双视图核验。顶部状态栏展示**状态（STATUS）**（`草稿 / Draft` 或 `已发布 / Published`）、**已复核（REVIEWED）**与**已标记（FLAGGED）**计数（重叠裁切或不足 `0.4 s` 的区间会自动标记）。工具栏支持按**全部（All）**、**未复核（Unreviewed）**、**GPS**、**手动（Manual）**和**已标记（Flagged）**筛选，提供**‹ 上一个（‹ Prev）**、**下一个 ›（Next ›）**、**下一个未复核（Next unreviewed）**及**注视（Gaze）**、**GPS 地图（GPS Map）**开关。

视频底部**边界跳转（Boundary jump）**与快捷键 `1`（**起点 / Start**）、`2`（**中点 / Mid**）、`3`（**终点 / End**）可定位边界帧，**循环播放区间（Loop interval）**用于反复检查进出瞬间。右侧面板显示**来源（Origin）**（`GPS 地理围栏 / GPS Geofence` 或 `手动帧标注 / Manual frame label`）和**边界状态（Boundary state）**（`重叠已裁剪（已标记） / Overlap trimmed (flagged)`、`已修改（未保存） / Modified (unsaved)` 或 `匹配正常 / Matched cleanly`）。需要微调时可改选**因子（Factor）**、**水平（Level）**，或用 `−5f` / `+5f` 和 `I` / `O` 修改**起始帧（START FRAME）**与**结束帧（END FRAME）**，点击**保存编辑（Save Edit）**保存或**恢复 GPS 自动结果（Restore GPS Auto）**还原；核对无误按 `Return` 或点**确认并下一个（Confirm & Next）**，点**删除（Delete）**移除无效区间。

确认后点击**确认并发布 Epoch 复核（Confirm & Publish Epoch Review）**锁定所有区间（`已发布 · 全部 N 个区间已锁定，用于统计与导出`），只有已发布修订可进入统计；**重新打开复核（Reopen Review）**可退回草稿。发布后点击**导出（Export）**（Frame Epoch 完成后同样可用），系统校验无同因子重叠和缺失微秒边界后，导出 `sections.csv`、`section_factors.csv`、`factors.csv`、`levels.csv`、`conditions.json`、`manifest.json` 及溯源 sidecar 文件。
