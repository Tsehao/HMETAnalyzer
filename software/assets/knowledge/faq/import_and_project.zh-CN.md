# 导入与项目管理常见问题

## 项目创建、工作区进入与存储检查

这一组问题通常发生在在欢迎页（Welcome）或项目页（Projects）新建项目、打开已有项目、切换分析工作区或执行批量导入前预检时。常见原因包括目标路径同名冲突、工作区未激活当前项目、原始目录层级过深或文件数量超出扫描上限，以及 Windows 环境下相对链接导入权限或磁盘位置不满足要求。

### 项目已存在（PROJECT_ALREADY_EXISTS）

出现位置：新建项目（Create a new project）对话框提交后，或在核心项目服务创建项目时弹出错误提示“项目已存在（Project already exists）”及“项目名已存在（Project name already exists）”，完整提示为“所选路径中已存在名为“{value}”的项目。应用不会自动覆盖或重用它。”

原因：工作区目录下已经存在同名项目文件夹，或者之前创建项目失败后在目标路径留下了空的残留项目目录。为避免覆盖已有数据，系统拒绝自动重用该名称或目录。

处理步骤：
1. 在“项目名称（Project name）”输入框中更换一个新的项目名称，然后重新提交创建。
2. 如果确实需要沿用原名称，先打开文件管理器检查分析工作区路径，确认残留目录为空或不再需要后手动删除或移走，再回到新建项目页面重试。

相关页面：欢迎页（Welcome）、项目页（Projects）、新建项目（Create a new project）

### 找不到项目或未打开项目无法进入工作区（PROJECT_NOT_FOUND）

出现位置：点击左侧分析导航（如事件、同步、AOI、Epoch）时出现引导提示“请先打开或创建一个项目，才能进入此工作区。（Open or create a project before entering this workspace.）”；或在打开、导入已有项目时报错“找不到项目（Project not found）”。

原因：当前应用会话尚未加载任何有效项目；或项目目录、清单文件 `project.json` 已被移动、重命名或删除，导致索引中的项目路径失效。

处理步骤：
1. 在欢迎页（Welcome）或项目页（Projects）点击“打开项目（Open project）”或“打开其他…（Open other…）”，重新选择包含 `project.json` 的有效项目文件夹，或点击“+ 新建项目（+ New project）”建立新项目。
2. 如果项目文件夹曾在磁盘上被移动，请通过“打开其他…（Open other…）”定位到新目录；若 `project.json` 已丢失，需重新创建项目并导入原始录制数据。

相关页面：欢迎页（Welcome）、项目页（Projects）、概览（Overview）

### 导入目录过大（DISCOVERY_LIMIT_EXCEEDED）

出现位置：新建项目（Create a new project）扫描“数据来源文件夹（Data source folder）”或执行目录发现时，弹出“导入目录过大（Import folder too large）”，或扫描日志提示目录数、深度或候选录制数达到上限而提前停止。

原因：所选根目录范围过宽（例如直接选择了整个盘符或包含大量无关子目录的上级文件夹），触及内置发现边界：默认最大扫描深度为 8 层（`max_depth` 上限 32）、最大访问目录数为 5000 个（`max_directories` 上限 50000）、最大候选录制数为 500 条（`max_candidates` 上限 5000）。

处理步骤：
1. 在“数据来源文件夹（Data source folder）”中缩小选择范围，直接指向存放本次实验录制文件夹的父目录，不要选择盘符根目录或整个文档库。
2. 如果单批录制确实超过 500 条或目录较深，可按被试组或日期拆分为多个子批次，先创建项目并导入首批数据，再通过数据导入（Data Import）分批追加其余录制。

相关页面：新建项目（Create a new project）、数据导入（Data Import）

### 导入存储条件未满足（IMPORT_STORAGE_PREFLIGHT_FAILED）

出现位置：在新建项目（Create a new project）或批量导入预检阶段，报错“导入存储条件未满足（Import storage requirements not met）”，常见子提示为“Windows 当前进程没有创建文件符号链接的权限（WinError 1314）。相对链接导入已停止，未回退为复制。”或提示“当前存储位置无法创建所需的相对文件链接”。

原因：新建项目默认采用相对链接模式（`relative_link`），使原始视频保留在原目录而不重复占用磁盘空间，但这要求系统允许创建文件符号链接（symlink），且源数据目录与项目工作区位于同一磁盘卷，并且不含有超过 64 MiB 的未识别二进制附件或路径中嵌套符号链接目录。

处理步骤：
1. 遇到 WinError 1314 时，在 Windows 设置中开启“开发人员模式（Developer Mode）”，或请系统管理员为当前账户授予创建符号链接权限后重试。
2. 确认“数据来源文件夹（Data source folder）”与分析工作区处于同一个本地磁盘分区，避免跨盘符或挂载网络驱动器使用相对链接模式。
3. 若提示包含大于 64 MiB 的未识别二进制附件，请确认这些文件非录制必需输入后将其移出录制文件夹，再重新执行检查与导入。

相关页面：新建项目（Create a new project）、数据导入（Data Import）、设置（Settings）

## 设备识别、格式校验与自定义导入

这一组问题发生在数据导入页（Data Import）点击“检查源数据（Inspect Source Data）”、在导入检查弹窗（Import check）复核候选组，或使用“添加未支持的数据（Add unsupported data）”自定义导入向导时。内容涵盖设备适配器匹配失败、必需文件缺失、质量或状态阻塞，以及自定义映射的列与格式限制。

### 无法识别设备类型（ADAPTER_NOT_RECOGNIZED）

出现位置：在数据导入页（Data Import）点击“检查源数据（Inspect Source Data）”后，校验清单显示“来源文件夹未匹配到设备（The source folder did not match a device）”，或系统报错“无法识别设备类型（Device type not recognized）”；在导入检查（Import check）表格中对应行的“设备（Device）”列显示“未识别（Unrecognized）”，“说明（Notes）”列显示“未识别的设备格式（Unrecognized format）”。

原因：所选文件夹的目录结构和文件名不符合内建适配器（Sol Glasses、AIS Class 4、MindLink）的规范，或者手动选择的“设备适配器（Device adapter）”与实际录制的设备型号不匹配，也可能是选中了多条录制的上层汇总文件夹而非单条录制目录。

处理步骤：
1. 确认“来源文件夹（Source folder）”指向的是单个设备导出录制目录，而不是包含多个被试目录的上层目录。
2. 将“设备适配器（Device adapter）”切换为“自动检测（Auto-detect）”，或手动选回实际录制该数据的设备型号，再点击“检查源数据（Inspect Source Data）”。
3. 如果数据来自官方暂不支持的眼动仪，请到新建项目（Create a new project）界面点击“添加未支持的数据（Add unsupported data）”创建自定义设备映射规则。

相关页面：数据导入（Data Import）、新建项目（Create a new project）、导入检查（Import check）

### 缺少必需文件（REQUIRED_FILE_MISSING）

出现位置：在数据导入页（Data Import）运行“检查源数据（Inspect Source Data）”后，状态栏显示“检查失败——{issues} 个阻塞问题（Inspection Failed）”，错误码为 `REQUIRED_FILE_MISSING`（“缺少必需文件 / Required file missing”）；或在导入检查弹窗（Import check）中该行状态为“受阻（Blocked）”，提示“请补齐必需文件（Add the required files）”。

原因：录制目录内缺少对应设备适配器要求的核心文件（例如场景视频文件、原始眼动数据表、时间戳文件或标定配置文件），或者文件虽存在但已被损坏、为空或被其他软件重命名。

处理步骤：
1. 展开“2. 校验清单（2. Validation checklist）”或鼠标悬停在导入检查表格的“必需文件（Required files）”列上，查看具体缺失的文件名列表。
2. 回到设备原始导出工具重新完整导出该次录制，或将缺失的场景视频与眼动 CSV/JSONL 文件补齐到原文件夹中，注意保持原始文件名不变。
3. 补齐后重新点击“检查源数据（Inspect Source Data）”，待校验清单全部通过且“开始导入（Start Import）”按钮解锁后再执行导入。

相关页面：数据导入（Data Import）、导入检查（Import check）

### 数据质量不合格与录制数据被阻止（QC_BLOCKED 与 RECORDING_BLOCKED）

出现位置：导入检查或批量导入结果中报错“数据质量不合格（Data quality check failed）”或“录制数据被阻止（Recording blocked）”；在导入检查（Import check）弹窗中状态标为“受阻（Blocked）”，说明列提示“请修正数据源（Fix the data source）”；从回收站恢复录制时若目标录制 ID 已存在，也会触发 `RECORDING_BLOCKED`。

原因：源数据虽包含基本文件，但核心内容未通过结构或质量门禁（例如眼动数据表有 0 行记录、缺少必需字段、时间戳全部无效）；或在恢复录制时，当前项目的 `recordings` 目录下已存在同 ID 的活跃录制，恢复操作会引发覆盖冲突而被阻止。

处理步骤：
1. 若在导入阶段被阻止，先在原设备配套软件中检查该录制是否完整可读、是否包含有效注视样本，修正或剔除空录制后重新校验。
2. 若在导入检查弹窗（Import check）中仅部分数据组显示“受阻（Blocked）”，可直接点击“确认（Confirm）”导入其余显示“可导入（Importable）”的数据组，受阻组会自动跳过。
3. 若在恢复已排除录制时遇到 `RECORDING_BLOCKED`，先在数据管理（Data management）抽屉中确认当前项目是否已有同一录制 ID，必要时先将现有版本排除后再执行恢复。

相关页面：数据导入（Data Import）、导入检查（Import check）、概览（Overview）

### 不允许的数据列与数据格式不支持（COLUMN_NOT_ALLOWED 与 SOURCE_SCHEMA_UNSUPPORTED）

出现位置：在自定义导入向导“添加未支持的数据（Add unsupported data）”的字段映射与检查步骤，或读取眼动 Parquet 表时，报错“不允许的数据列（Column not allowed）”或“数据格式不支持（Data format not supported）”；向导中提示“只能选择列出的列和换算方式（Only listed columns and conversions can be chosen）”或出现红色检查项如“采样率不在 30–2000 Hz 之间（Sample rate is outside 30–2000 Hz）”、“眼动时间与视频没有重叠（Gaze time does not overlap the video）”。

原因：自定义导入要求所有字段列和换算方式只能从程序探测出的白名单中选取，不能输入未列出的列名；或者时间单位（秒/毫秒/微秒/纳秒）选错，导致计算出的采样率超出 30–2000 Hz 合理区间；或在查询 Parquet 表时请求了不在允许列表（或缺失 AIS 扩展元数据）的列。

处理步骤：
1. 在“3 字段映射（3 Mapping）”中仅从下拉列表选择已列出的源文件列和单位；若时间单位提示有误，按“4 检查并保存（4 Check and save）”页面的建议切换“时间（Time）”单位（如将毫秒改为微秒或秒）。
2. 若“帧时间（Frame times）”文件无时间列或单位不明确，可将该下拉框切换为“从视频文件读取（From the video file）”。
3. 核对“注视点（Gaze point）”坐标系换算（像素 `Pixels`、左上原点 0–1 或左下原点 0–1）和“抽查画面（Spot-check frames）”红点位置，待红色错误全部消除后再点击“保存设备（Save device）”。

相关页面：新建项目（Create a new project）、添加未支持的数据（Add unsupported data）

## 附加流绑定、数据源读取与录制管理

这一组问题发生在项目概览页（Overview）的“绑定附加数据（Bind extra data）”向导、批量流绑定，以及“数据管理（Data management）”抽屉中移除产物、排除录制或恢复录制时。重点说明外部文件不可读、现有结果依赖冲突、原生保护机制与恢复回滚的处理办法。

### 数据源不可读（SOURCE_NOT_READABLE）

出现位置：在“绑定附加数据（Bind extra data）”向导读取 GPS、IMU、外部事件（External events）或外部视频（External video）文件时，或在目录发现校验根路径权限时，报错“数据源不可读（Data source not readable）”，界面提示“读不了文件 {name}。（The file {name} cannot be read.）”或“无法读取这个视频，请检查文件是否完整。（This video cannot be read. Check that the file is complete.）”。

原因：所选 CSV/TSV/JSON 或视频文件编码损坏、结构不完整、被其他程序独占锁定，或当前账户对文件所在路径没有读取权限；也有可能文件所在位置不属于该项目约定的数据目录范围。

处理步骤：
1. 确认文件未在其他软件（如 Excel、视频编辑器）中以独占方式打开，并检查文件大小是否正常（非 0 字节损坏文件）。
2. 如果绑定外部表文件或视频，确保文件已复制到项目关联的数据文件夹内（与原始录制处于同一数据根目录），不要选择项目结果文件夹内的派生文件。
3. 对于表格文件，确认其为纯文本分隔格式（逗号、制表符、分号或竖线分隔）且包含表头行；修复后在向导第一步重新点击“浏览…（Browse…）”选择文件。

相关页面：概览（Overview）、绑定附加数据（Bind extra data）

### 附加流绑定被阻止或时间未对齐（STREAM_BINDING_HAS_RESULTS 与 STREAM_ALIGNMENT_BLOCKED）

出现位置：在概览页（Overview）替换或保存 GPS、IMU、外部事件或外部视频绑定时，遇到两类拦截：第一类提示“已有结果用到这份数据（{kinds}）。确认后这些结果会标为过期。（Results already use this data ({kinds}). Confirm to keep them marked as out of date.）”或提示该录制已有基于其他外部视频的同步结果；第二类在检查步骤显示“没有一行落在录制时间内。请检查时间单位和对时方式。（None of the rows fall inside the recording. Check the time unit and how the times match the recording.）”。

原因：第一类属于 `STREAM_BINDING_HAS_RESULTS`，即下游已生成 GPS 分段（GPS Epochs）、由事件生成的分段（Epochs made from events）、注视映射结果或同步结果，直接替换源流会导致这些结果过期或产生视频冲突；第二类属于 `STREAM_ALIGNMENT_BLOCKED`，通常是时间列单位（秒/毫秒/微秒/纳秒/ISO 日期时间）或时钟匹配方式（UTC 日期时间 vs 与录制同一时钟）选错，导致数据时间范围与录制完全不重叠。

处理步骤：
1. 若出现依赖结果提示，在“4 检查并保存（4 Check and save）”步骤勾选“把它们标为过期，并绑定新文件（Mark them out of date and bind the new file）”后再点击“绑定（Bind）”；若是更换外部视频且已有同步结果，请先在数据管理面板删除旧同步结果或改回原视频文件。
2. 若出现时间不重叠阻止保存，点击“上一步（Back）”返回“3 时间（3 Time）”步骤，核对时间单位，并确认录制是否带有 UTC 开始时间；若无 UTC 时间，切换为“手动填写录制开始时间（Enter the recording's start time）”或“和录制用同一个时钟（Same clock as the recording）”，必要时填写毫秒级平移量后重新检查。

相关页面：概览（Overview）、绑定附加数据（Bind extra data）

### 原始数据源受保护或记录删除被阻止（ORIGINAL_SOURCE_PROTECTED 与 RECORDING_DELETE_BLOCKED）

出现位置：在概览页（Overview）打开“数据管理（Data management）”抽屉试图单独删除原始场景视频、厂商原生事件或某条录制时，界面提示“原始场景视频与厂商原生事件均受保护。（Original scene video and vendor native events are protected.）”，或报错“原始数据源受保护（Original data source is protected）”、“记录删除被阻止（Recording deletion blocked）”。

原因：为防止破坏数据溯源，`original_scene`（原始场景视角）及其厂商原生事件/标记属于受保护原生数据，不允许单独删除数据源文件；此外，当录制仍被已锁定的下游产物（如旧版同步数据集或共享统计数据集）引用时，直接删除录制也会被依赖检查阻止。

处理步骤：
1. 如需彻底移除原始场景数据，请不要在数据源层级单独删除，而是点击数据管理面板右上方的“从项目排除（Exclude from project）”，将整条录制条目及项目内派生缓存移入 `.trash` 目录（磁盘上的原始录制文件不会被删除）。
2. 若“从项目排除（Exclude from project）”被阻止，查看面板中的阻塞原因（Blocked），先删除引用该录制的下游产物（如同步结果、AOI 映射分支或未清除依赖的统计数据集），再刷新录制状态并重新执行排除。

相关页面：概览（Overview）、数据管理（Data management）

### 录制恢复失败（RECORDING_RESTORE_FAILED）

出现位置：尝试从项目 `.trash/recordings` 恢复已排除的录制时，报错“录制恢复失败（Restoring the recording failed）”或提示恢复操作已回滚（“Recording restore was rolled back”）。

原因：恢复过程需要将回收站中的录制目录移回 `recordings` 并重写 `project.json` 与活跃源选择配置；若目标文件被其他程序占用、磁盘权限不足、路径长度超出限制，或目标位置已存在同名目录或符号链接，恢复操作会自动回滚以防数据半途损坏。

处理步骤：
1. 关闭所有可能正在读取该项目文件夹的文件管理器窗口、脚本或外部查看器，解除文件锁。
2. 确认项目所在磁盘剩余空间充足、当前用户对项目 `recordings` 目录和 `.trash` 目录具有写入权限，且项目路径层级不过长。
3. 在概览页（Overview）重新检查并再次触发恢复操作；若提示目标录制 ID 已存在，先排除或清理现有冲突条目后再试。

相关页面：概览（Overview）、数据管理（Data management）
