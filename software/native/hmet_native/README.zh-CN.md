[English](README.md) · **简体中文**

# hmet_native

HMET Analyzer 的可选 Rust 计算加速内核（规划见 `docs/architecture/RUST_QML_PLAN.md` Phase R）。
软件运行时并不强制依赖该模块：当扩展未编译、加载失败、算子异常或设置 `HMET_NATIVE=0` 时，`headgaze_v01/native.py` 会自动回退到等价的 NumPy 实现。

## 已迁移算子

| 算子 | Python 调用位置 | 阶段 |
|---|---|---|
| `ivt_spatial_classify` | `headgaze_v01/events/ivt_spatial.py` | R1 |
| `ivt_angular_classify` | `headgaze_v01/events/ivt_angular.py` | R1 |
| `windowed_statistics` | `headgaze_v01/preprocessing/smoothing.py`（`_windowed_statistics`，仅已排序 `all_t`） | R2 |
| `gap_within_max_mask` | `headgaze_v01/preprocessing/interpolation.py`（`max_gap_ms` 过滤，仅已排序 `t_valid`） | R2 |
| `match_sorted_exact` | `headgaze_v01/preprocessing/interpolation.py`（回写索引查找，仅已排序 int64 `t_session_us`） | R2 |
| `rle_encode_mask` | `headgaze_v01/application/aoi/rle.py`（`encode_mask`，任意步长的二维 bool/uint8） | R4 |
| `rle_decode_counts` | `headgaze_v01/application/aoi/rle.py`（`decode_mask` 计数段；超出标准格式或 i64 范围返回 `None` 交由 NumPy） | R4 |
| `mask_bbox_area` | `headgaze_v01/application/aoi/geometry.py`（`mask_to_bbox`、`mask_area`；二维 bool/uint8） | R4 |
| `mask_iou_counts` | `headgaze_v01/application/aoi/fixation/geometry.py`（`compute_mask_core_iou`；同形状二维 bool/uint8） | R4 |

## 本地编译（Windows 开发环境）

前置要求：Rust stable `x86_64-pc-windows-msvc`（rustup）、Visual Studio 2022“使用 C++ 的桌面开发”及 Windows 10/11 SDK，以及在 `aoi_env` 中安装 `pip install maturin`。

请使用 `aoi_env` 下的 Python 解释器执行：

```bat
cd software\native\hmet_native
cargo test
python -m maturin develop --release
```

编译缓存和产物输出到 `TMP/dev/cargo-target`（配置见 `.cargo/config.toml`）。

## 等价性验证

```bat
software\scripts\dev_env.bat pytest tests/unit/events tests/unit/test_native_loader.py -q
```

所有数值等价测试都会同时覆盖 `python` 与 `native` 两条路径；未编译本扩展时，`native` 用例会自动跳过。

## Windows 安装包集成

`software/scripts/packaging/build_windows_exe.py` 在打包 Python 环境中检测到 `hmet_native` 可导入（通过 `find_spec` 检查，不会触发加载）时会自动打入扩展：

- **已安装**（例如通过 `maturin develop` 安装）：脚本打印 `[native] hmet_native 0.1.0 will be bundled (...)`，把 `hmet_native` 加入 PyInstaller hidden imports 并收集 `.pyd` 动态库。
- **未安装**：打印 `[native] hmet_native not installed - packaged app will use Python kernels`，打包后的应用仍走 Python/NumPy 路径。

传入 `--build-native` 可先编译安装 wheel 再执行打包：

```bat
cd software
python scripts\packaging\build_windows_exe.py --build-native
```

该参数会在本目录执行 `python -m maturin build --release --out TMP\dev\software\dist\hmet_native`（先清理旧 wheel），随后执行 `python -m pip install --force-reinstall --no-deps <wheel>`。若缺少 `cargo`（同时检查 `%USERPROFILE%\.cargo\bin`）或 `maturin`，脚本会给出提示并停止。

Inno Setup 安装脚本会递归拷贝整个 `HMETAnalyzer` 目录，因此 `_internal` 下的 `.pyd` 会直接随 `.exe` 安装包分发。

运行时没有任何额外系统依赖；即使删除 `.pyd` 或设置环境变量 `HMET_NATIVE=0`，`headgaze_v01/native.py` 也会无缝切回 NumPy 内核。

## 许可

本 crate 采用 `PolyForm-Noncommercial-1.0.0` 许可，与仓库根目录 [LICENSE](../../../LICENSE) 一致。
