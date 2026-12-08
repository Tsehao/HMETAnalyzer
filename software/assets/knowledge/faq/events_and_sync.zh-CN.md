# 事件检测与视频同步常见问题

## 事件检测与预处理问题

这一组问题发生在事件页（Events）执行“重新计算（Recompute）”或切换到“设备原生（Device native）”时，包括注视点数量过少或为零、注视被切碎或合并、预处理过滤器因缺少设备标记报错，以及旧版像素阈值算法无法发起新运行的情况。

### 注视点数量为零或异常偏低

出现位置：在事件页（Events）运行检测后，顶部 `注视点（FIXATIONS）` 计数为 0 或极低，或状态栏提示“注视点数量异常偏低（{fix_cnt}）”、“没有可用的有效眼动数据（No valid gaze data available）”。

原因：对于头戴式眼动仪，头动和传感器噪声会抬高瞬时角速度；若“速度阈值（Velocity threshold）”设得过低（例如按屏幕眼动仪常见的 `30 deg/s` 而非软件默认推荐的 `100 deg/s`），多数注视采样会被误判为扫视，导致无法形成满足“最短注视（Min fixation）”（默认 `60 ms`）的连续区间。此外，同时开启“去除设备标记的眨眼（Remove device-labelled blinks）”或“去除画面外的注视点（Remove gaze outside the frame）”也会在有效样本不足时大量剔除数据。

处理步骤：
1. 在事件页右侧参数区确认检测器为 `3D 角速度 I-VT（3D Angular Velocity I-VT）`，将“速度阈值（Velocity threshold）”从过低值调回或提高至 `100 deg/s`（可调范围 `5–1000 deg/s`，步长 `5 deg/s`），必要时可适度上调至 `120–150 deg/s`。
2. 点击“数据预处理（Preprocessing）”核对过滤开关：临时关闭“去除画面外的注视点（Remove gaze outside the frame）”，并检查“眨眼前后范围（Blink margin）”是否设置过大导致误删大量有效点。
3. 确认录制的原始有效样本比例（在概览页或事件列表查看“眼动有效率”）是否过低，勾选录制后重新点击“检测事件（Detect events）”。

相关页面：事件（Events）、概览（Overview）

### 注视点过度碎片化或被错误合并

出现位置：在事件页（Events）时间轴和“注视时长（Fixation duration）”直方图中，出现大量极短的注视片段（中位数显著偏小），或者连续两次注视与扫视被合并成一个超长注视。

原因：碎片化通常由速度阈值偏低、高频采样噪声触发假性尖峰，或短时间失跟踪缺口把一次注视打断所致；过度合并则往往是因为速度阈值设得过高（小幅度扫视未能跨过阈值），或“最短注视（Min fixation）”门槛设置不合理，以及平滑滤波窗口过大模糊了快速扫视峰值。

处理步骤：
1. 针对过度碎片化：适当提高“速度阈值（Velocity threshold）”，在“数据预处理（Preprocessing）”中开启“平滑滤波（Smoothing）”（可选 `移动平均（Moving average）`、`中值滤波（Median）`、`Savitzky-Golay`、`启发式去尖峰（Heuristic peak filter）` 或 `One Euro 滤波（One Euro filter）`），并开启“缺口插值（Gap interpolation）”（`线性（Linear）` 或 `三次样条（Cubic spline）`，默认最大缺口 `100 ms`）来桥接极短的信号缺失。
2. 若使用 `Savitzky-Golay` 时提示样本不足或找不到连续数据，按提示增加“窗口长度（Window length，默认 20 ms）”或降低“多项式阶数（Polynomial order）”。
3. 针对注视被错误合并：适当降低“速度阈值（Velocity threshold）”（例如从偏高值回调到 `100 deg/s` 或更低），缩短平滑窗口或关闭过度平滑，并确认“最短注视（Min fixation）”处于合理时长（默认 `60 ms`，可调范围 `1–10000 ms`）。

相关页面：事件（Events）

### 设备原生事件不可用或旧版像素阈值无法启动新运行

出现位置：在事件页（Events）选择“事件来源（Event source）”为“设备原生（Device native）”时列表不可用、缺少事件或提示“事件来源加载失败。（Event sources failed to load.）”；或在“检测器（Detector）”下拉列表中找不到基于像素的 `ivt_spatial` 来发起新检测。

原因：设备原生事件直接读取 `gaze_samples.parquet` 中的厂商原生列（`sample_id`、`t_session_us`、`vendor_event_type`、`vendor_event_number_raw`），若原始导出文件未包含厂商事件标记（或通过自定义导入接入），则原生事件不可用。另外，软件现已统一采用基于 3D 角速度（`deg/s`）的 `ivt_angular`（`3D 角速度 I-VT`），旧版像素阈值算法 `ivt_spatial` 的历史运行结果仍可选择查看，但不再允许发起新的计算任务。

处理步骤：
1. 若无设备原生事件，将“事件来源（Event source）”切换为“重新计算（Recompute）”，使用 `3D 角速度 I-VT（3D Angular Velocity I-VT）` 重新生成注视与扫视事件。
2. 如需查看以往版本留下的像素阈值结果，可在顶部的“事件运行（Event run）”下拉框中直接切换历史运行，不必重新运行。
3. 若`3D 角速度 I-VT`也提示“本记录不包含该算法所需的字段”或“没有数据”，需回概览页检查源数据是否包含 3D 注视方向列或场景相机标定文件。

相关页面：事件（Events）、概览（Overview）

### 缺乏眼动数据、眨眼标记或画面外标记导致预处理报错

出现位置：在事件页（Events）选中录制或启动检测时，报错“无眼动数据（No gaze data）”、“这份录制没有设备眨眼标记。请关闭“去除设备标记的眨眼”后重试。（This recording has no device blink labels. Turn off blink removal and try again.）”或“这份录制没有标明哪些注视点在画面外。请关闭“去除画面外的注视点”后重试。（This recording does not show which gaze points are outside the frame. Turn off their removal and try again.）”。

原因：部分录制的源数据缺少标准 `gaze_samples.parquet` 或有效行数为 0；有些设备导出或自定义导入数据不包含显式眨眼标签列或画面外标记列，但当前预处理配置开启了对应的强制剔除开关。

处理步骤：
1. 若提示缺少眨眼标记或画面外标记，展开“数据预处理（Preprocessing）”下的“有效性过滤（Validity filter）”，分别关闭“去除设备标记的眨眼（Remove device-labelled blinks）”或“去除画面外的注视点（Remove gaze outside the frame）”开关，再重新点击“检测事件（Detect events）”。
2. 若状态显示“无眼动数据（No gaze data）”或“缺少 gaze_samples.parquet”，回到数据导入（Data Import）检查该录制是否完整导入并完成规范眼动表转换。

相关页面：事件（Events）、数据导入（Data Import）

## 外部视频发现与时间对齐问题

这一组问题发生在同步页（Sync）及设置页（Settings）的外部摄像机检索配置中，涉及外部视频自动发现失败、多文件歧义、运动特征时间对齐无重叠或置信度不足，以及长录制中的时钟漂移与运动灵敏度 `min_motion_sigma` 参数调优。

### 未自动发现外部摄像机视频或出现多候选歧义

出现位置：打开同步页（Sync）后，右侧外部摄像机区域显示“未找到外部摄像机视频（No external camera video found）”或“请先找到外部摄像机视频（Find the external camera video）”，状态栏提示“无外部视频（No ext video）”；或存在多个视频时不确定系统优先选中了哪一个。

原因：自动发现功能按确定顺序检查每条录制的 `source/` 子目录及录制根目录，仅匹配扩展名为 `.mp4`、`.mov`、`.m4v`（不区分大小写）且无扩展名的主文件名依次为 `sceneaction`、`actionview`、`action`、`external`、`external_camera` 的文件；若设置页关闭了“自动发现外部摄像机视频（Auto-discover external camera video）”或清空了“外部视频检索文件名（External video search basenames）”，或外部视频使用了其他文件名/存放在录制目录之外，则无法自动发现。此外，若同时存在多个匹配候选，系统会标记为存在歧义并要求显式绑定。

处理步骤：
1. 在同步页（Sync）直接点击“选择视频…（Choose video…）”或“导入外部视频…（Import external video…）”手动指定该录制的外部视频文件，或在概览页通过“绑定附加数据…（Bind extra data…）”绑定“外部视频（External video）”。
2. 如需批处理自动识别，打开设置（Settings）的“视频解码与外部摄像机（Video decoding & External camera）”部分，确保开启“自动发现外部摄像机视频”，并在“外部视频检索文件名”中添加实际使用的文件名（逗号分隔、不含扩展名，优先级从高到低）。
3. 检查文件后缀是否为 `.mp4`、`.mov` 或 `.m4v`，并尽量置于录制目录下的 `source/` 子文件夹中，避免同一目录存在多个同优先级视频文件。

相关页面：同步（Sync）、设置（Settings）、概览（Overview）

### 时间对齐失败或需要复核

出现位置：在同步页（Sync）第 1 步点击“运行对齐（Run alignment）”后，报错“视频同步失败（Video sync failed）”、未找到可用时间重叠（`No usable temporal overlap was found during the lag scan` / `DTW could not construct a valid path around any coarse lag`）、状态显示“需要检查（Needs review）”及“请复核对齐结果，然后确认（Review the alignment, then confirm it）”，或确认时提示“无法确认：需要两段视频的实际 FPS。（Cannot confirm: the actual FPS of both videos is required.）”。

原因：两段视频的起止时间差超过了当前设置的“最大偏移（Max offset）”（默认 `30 s`），或仅用开头的“对齐范围（Alignment range）”（`30 s`/`60 s`/`120 s`）不足以涵盖共同画面；有时录制内出现多个相似动作峰导致时序匹配存在多峰歧义；若 FFmpeg/ffprobe 未安装或无法读取视频实际帧率，也会阻塞帧对应关系的确认。

处理步骤：
1. 在“对齐范围（Alignment range）”中选择“全程（Full）”，并在“高级对齐（Advanced alignment）”中将“最大偏移（Max offset）”从 `30 s` 提高到 `60 s` 或 `120 s` 后重新点击“运行对齐（Run alignment）”。
2. 若两台相机起始时间差极大或画面长期静止导致自动搜索失败，可在“手动起始帧（Manual start frames）”中分别将两段视频拉到同一明显动作瞬间，点击“使用当前帧（Use current frames）”对齐起始帧，再点击“确认并下一步（Confirm & next）”。
3. 若提示缺少实际 FPS 或 FFmpeg 不可用，到设置（Settings）检查 FFmpeg / ffprobe 环境状态与视频文件完整性。

相关页面：同步（Sync）、设置（Settings）

### 时钟漂移较大或运动灵敏度 min_motion_sigma 导致检查点不足

出现位置：同步对齐结果显示较大的时间漂移（“起始偏移 ... 帧 · 漂移 ... 帧（Start shift ... · drift ...）”），或同步锁定播放时外部视频反复触发纠偏跳转，以及长视频分段检查点未能有效抑制漂移。

原因：不同设备晶振时钟存在细微快慢差异，若未开启“漂移补偿（Drift compensation）”，单靠起始偏移外推会导致长录制后半段错位；开启漂移补偿后，算法每隔“检查间隔（Check interval）”（`2 min`、`5 min`、`10 min`）截取一段“检查窗口（Check window）”（`10 s`、`15 s`、`25 s`），并要求窗口平均运动能量不低于基于 `min_motion_sigma` 的阈值（`标准 2.0σ`、`灵敏 1.5σ`、`宽松 2.5σ`）。在低动态场景中，若灵敏度阈值过严或窗口过短，检查点会跳过导致分段锚点不足。

处理步骤：
1. 确保开启“漂移补偿（Drift compensation）”开关，并将“对齐范围（Alignment range）”设为“全程（Full）”。
2. 如果录制画面运动平缓、检查点难以触发，打开“高级对齐（Advanced alignment）”，将“运动灵敏度（Motion sensitivity）”从 `标准 2.0σ（Standard 2.0σ）` 调整为 `宽松 2.5σ（Relaxed 2.5σ）`（降低所需运动能量门限）或增大“检查窗口（Check window）”至 `25 s`。
3. 对齐完成后，在“置信条（Trust bar）”点击需复核区间跳转核对，并在开启“锁定同步（Lock sync）”播放时确认双视频动作同步（偏差超过 15 帧时播放器会自动修正）。

相关页面：同步（Sync）

## 空间注视转移与性能问题

这一组问题发生在同步页（Sync）第 2 步“注视映射（Gaze mapping）”与构建外部分析源时，涉及运行环境或前置步骤缺失（`GAZE_TRANSFER_UNAVAILABLE`）、空间转移与帧映射失败（`GAZE_TRANSFER_FAILED`、`FRAME_MAPPING_FAILED`），以及大模型计算耗时过长或 GPU 显存溢出（OOM）的调优办法。

### 空间注视转移不可用或前置步骤未解锁（GAZE_TRANSFER_UNAVAILABLE）

出现位置：同步页（Sync）第 2 步无法点击或提示“请先完成时间对齐（Finish time alignment first）”、“请先检测事件（Detect events first）”、“映射环境不可用。（The mapping environment is unavailable.）”、“注视转移前需要一个已接受的仿射时间映射。（An accepted affine time map is required before gaze transfer.）”或“FFmpeg 不可用（FFmpeg unavailable）”。

原因：空间注视转移需要先在本地完成三项前置条件：存在可用的事件结果（设备原生事件或已完成的“事件运行”）、第 1 步时间对齐结果已保存并处于已确认状态，且系统已安装配置好 MASt3R（以及启用 CoTracker 模式时的 CoTracker）模型权重与 FFmpeg/ffprobe 工具。

处理步骤：
1. 若提示“请先检测事件（Detect events first）”，点击提示上的“前往事件（Go to Events）”先对勾选录制执行一次事件检测，或确认“输入事件（Input events）”下拉框已选中有效事件源。
2. 若第 2 步处于锁定状态，先在步骤 1 运行并点击“确认并下一步（Confirm & next）”固化时间对齐结果。
3. 若提示“映射环境不可用（The mapping environment is unavailable.）”或模型依赖缺失，打开设置（Settings）检查“模型权重（Model checkpoints）”中 MASt3R（及所需的 CoTracker）权重是否已下载并校验就绪，同时检查“外部开源依赖库（Third-party open-source libraries）”中的 FFmpeg 状态。

相关页面：同步（Sync）、事件（Events）、设置（Settings）

### 注视转移或帧映射失败（GAZE_TRANSFER_FAILED 与 FRAME_MAPPING_FAILED）

出现位置：执行“开始映射（Start mapping）”或预览外部叠加层时，报错 `GAZE_TRANSFER_FAILED`（“注视转移失败 / Gaze transfer failed”、“映射失败：{text}”）、`FRAME_MAPPING_FAILED`（“帧映射失败 / Frame mapping failed”），或提示“{label} 视频 FPS 与当前对齐不一致，请重新运行对齐。（The {label} video FPS no longer matches this alignment. Run alignment again.）”以及“无法创建外部完整分析源（Cannot create the full external analysis source）”。

原因：时间对齐保存后，关联的场景视频或外部视频文件被更换、重新编码或损坏，导致实际 FPS 或总帧数与对齐时记录的元数据不一致；或者选择的事件来源与录制不匹配、输入 `gaze_samples.parquet` 缺少必需列，或运行过程写入完整分析源时未通过发布校验。

处理步骤：
1. 如果提示 FPS 或帧数与对齐不匹配，回到同步页（Sync）第 1 步重新点击“运行对齐（Run alignment）”并确认，刷新 `frame_sync_map` 元数据后再次运行映射。
2. 检查“输入事件（Input events）”选择是否有效，并确认磁盘上原始场景视频与外部视频文件未被移动、截断或覆盖。
3. 映射显示“已完成（Completed）”后，确认结果状态生成“完整外部分析源”；若自动构建失败，点击页面上的“创建来源（Create source）”或“重建来源（Rebuild source）”按钮手动触发校验与发布，并可在运行监控（Run Monitor）查看具体报错日志。

相关页面：同步（Sync）、运行监控（Run Monitor）

### 同步映射运行过慢或触发 GPU 显存不足

出现位置：点击“开始映射（Start mapping）”前弹出“性能提示（Performance notice）”——“当前性能配置不满足，运行速度将会很慢。（Current hardware does not meet the requirements; running will be very slow.）”；或者运行途中因显存不足（CUDA out of memory）中断、取消过程卡顿并提示“当前步骤还没有结束。加载模型可能需要一分钟”。

原因：默认空间映射模式“全样本映射（Full-sample mapping，即 `cross_fixation_keyframe_mast3r`）”使用 `384 px` 输入尺寸与 `FP16` 精度；若用户切换为耗时与内存占用更高的“逐样本 MASt3R（Sample-wise MASt3R，`samplewise_mast3r`）”或“逐样本 + CoTracker（Sample-wise + CoTracker，`visual_control_cotracker`）”，或将输入尺寸设为 `512 px`、精度设为 `FP32`、输出设为同时渲染两段视频的“完整 QA（Full QA）”，会在显卡显存低于 `5800 MiB`（尤其低于 `3800 MiB`）或无 CUDA GPU 时严重变慢甚至显存溢出。

处理步骤：
1. 在“映射方法（Mapping method）”中保留或切回推荐的“全样本映射（Full-sample mapping）”模式，避免在长录制上使用“逐样本 + CoTracker”或“逐样本 MASt3R”。
2. 展开“高级映射（Advanced mapping）”，将“MASt3R 输入尺寸（MASt3R input size）”保持为 `384 px（推荐）` 或降为 `256 px（最快，精度较低）`；在 NVIDIA 显卡上将“MASt3R 精度（MASt3R precision）”保持为 `FP16（推荐）` 以减少显存占用。
3. 将“输出（Output）”设为“结果表（Result table）”以跳过耗时的叠加视频渲染，并在运行前关闭其他占用 GPU 显存的程序（如浏览器硬件加速或其他深度学习进程）。

相关页面：同步（Sync）、设置（Settings）、运行监控（Run Monitor）
