**English** · [简体中文](README.zh-CN.md)

# hmet_native

Optional Rust kernels for HMET Analyzer (plan: `docs/architecture/RUST_QML_PLAN.md`, Phase R).
The app never needs this module: `headgaze_v01/native.py` falls back to the NumPy code when it
is missing, fails to load, a kernel errors, or `HMET_NATIVE=0` is set.

## Kernels

| Kernel | Python call site | Step |
|---|---|---|
| `ivt_spatial_classify` | `headgaze_v01/events/ivt_spatial.py` | R1 |
| `ivt_angular_classify` | `headgaze_v01/events/ivt_angular.py` | R1 |
| `windowed_statistics` | `headgaze_v01/preprocessing/smoothing.py` (`_windowed_statistics`, sorted `all_t` only) | R2 |
| `gap_within_max_mask` | `headgaze_v01/preprocessing/interpolation.py` (`max_gap_ms` filter, sorted `t_valid` only) | R2 |
| `match_sorted_exact` | `headgaze_v01/preprocessing/interpolation.py` (write-back index lookup, int64 sorted `t_session_us` only) | R2 |
| `rle_encode_mask` | `headgaze_v01/application/aoi/rle.py` (`encode_mask`, 2-D bool/uint8, any strides) | R4 |
| `rle_decode_counts` | `headgaze_v01/application/aoi/rle.py` (`decode_mask` count part; `None` = NumPy for tokens outside `ws* [+-]?[0-9]+ ws*` or beyond i64) | R4 |
| `mask_bbox_area` | `headgaze_v01/application/aoi/geometry.py` (`mask_to_bbox`, `mask_area`; 2-D bool/uint8) | R4 |
| `mask_iou_counts` | `headgaze_v01/application/aoi/fixation/geometry.py` (`compute_mask_core_iou`; same-shape 2-D bool/uint8) | R4 |

## Build (Windows, dev)

Prerequisites: Rust stable `x86_64-pc-windows-msvc` (rustup), Visual Studio 2022 "Desktop
development with C++" incl. a Windows 10/11 SDK, and `pip install maturin` in `aoi_env`.

Run the Python commands with the `aoi_env` interpreter (activate the environment, or
replace `python` with its full path).

```bat
cd software\native\hmet_native
cargo test
python -m maturin develop --release
```

Build output goes to `TMP/dev/cargo-target` (see `.cargo/config.toml`).

## Verify

```bat
software\scripts\dev_env.bat pytest tests/unit/events tests/unit/test_native_loader.py -q
```

Every equivalence test runs on both the `python` and `native` path; the native copies are
skipped while the module is not built.

## Packaging

`software/scripts/packaging/build_windows_exe.py` bundles `hmet_native` only when it is
importable in the build Python (checked with `find_spec`, the extension is not loaded):

- **Installed** (for example by `maturin develop`): the script prints
  `[native] hmet_native 0.1.0 will be bundled (...)`, adds `hmet_native` to the PyInstaller
  hidden imports and collects its `.pyd` with `collect_dynamic_libs`.
- **Not installed**: it prints `[native] hmet_native not installed - packaged app will use
  Python kernels`; the generated spec is unchanged.

`--build-native` builds and installs the wheel first, then packages:

```bat
cd software
python scripts\packaging\build_windows_exe.py --build-native
```

It runs `python -m maturin build --release --out TMP\dev\software\dist\hmet_native` in this
crate (stale wheels are removed first) and then `python -m pip install --force-reinstall
--no-deps <wheel>`. It stops with a message if `cargo` (also looked up in
`%USERPROFILE%\.cargo\bin`) or `maturin` is missing.

The Inno Setup installer copies the whole `HMETAnalyzer` folder recursively, so the `.pyd`
under `_internal` ships without any installer change.

At runtime the app needs nothing extra. If the `.pyd` is removed from the bundle, or the app
is started with `HMET_NATIVE=0`, `headgaze_v01/native.py` uses the NumPy kernels.

## License

The crate is licensed under `PolyForm-Noncommercial-1.0.0`, the same license as the
repository `LICENSE`.
