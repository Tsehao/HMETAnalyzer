**English** · [简体中文](THIRD_PARTY_NOTICES.zh-CN.md)

# Third-Party Notices

HMET Analyzer's own source code is released under [PolyForm Noncommercial 1.0.0](../LICENSE) for non-commercial use only. Running the application depends on the third-party source trees, model weights, and tools listed below, each governed by its own license. Several restrict commercial use, require attribution, or prohibit redistribution. Please read each component's license text before using, modifying, or redistributing it.

- **Source trees:** Third-party source trees are not committed to this repository. Each folder ships only a `README.md` naming the upstream project, revision, and license. You can fetch pinned revisions either via `software/scripts/fetch_third_party.py` or inside **Settings → Model checkpoints**; upstream license and notice files (`LICENSE`, `NOTICE`, etc.) are included when fetched (see Section 4).
- **Model weights:** Due to license restrictions or file sizes, weights are not bundled in git. Download them inside **Settings → Model checkpoints** (or place them manually and scan/link); the app verifies every file against SHA-256 hashes recorded in [`software/assets/MODEL_ASSETS_MANIFEST.json`](../software/assets/MODEL_ASSETS_MANIFEST.json) and [`software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json`](../software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json).
- If anything in this summary differs from the manifests above or the upstream license files, the manifests and upstream license texts prevail.

## 1. Components with usage restrictions or copyleft terms

| Component | Purpose | Upstream | License | Bundled in git | Conditions |
| --- | --- | --- | --- | --- | --- |
| MASt3R, DUSt3R, CroCo (NAVER) | Video synchronisation | [mast3r](https://github.com/naver/mast3r) (`f5209afc`), [dust3r](https://github.com/naver/dust3r) (`3cc8c88c`), [croco](https://github.com/naver/croco) (`d7de0705`) | CC BY-NC-SA 4.0; MASt3R weights carry additional training-data terms (see `CHECKPOINTS_NOTICE`) | Source: No (fetched to `software/materials/sync_mapping/mast3r/`); Weights: No | Attribution, ShareAlike, non-commercial only. The `curope` extension is tied to Python/PyTorch/CUDA and must be compiled locally. |
| CoTracker (Meta) | Point tracking for video sync | [co-tracker](https://github.com/facebookresearch/co-tracker) (`82e02e80`) | CC BY-NC 4.0 | Source: No (fetched to `software/materials/sync_mapping/co-tracker/`); Weights: No | Attribution, non-commercial only. |
| SuperPoint v1 weights (Magic Leap) | Keypoint extraction for LightGlue | [SuperPointPretrainedNetwork](https://github.com/magicleap/SuperPointPretrainedNetwork) | Magic Leap Non-Commercial Research License (non-transferable) | No | **No redistribution.** Users must obtain directly from upstream for their own non-commercial research. |
| Ultralytics & `yolo26n-seg` weights | Instance segmentation for Frame / Photo AOI | [ultralytics](https://github.com/ultralytics/ultralytics) | AGPL-3.0 | Library: No. Not included in the Windows installer either; downloaded from the official repository (tag `v8.4.193`) in **Settings → Model checkpoints → Third-party open-source libraries** to `software/assets/third_party/ultralytics/`, or installed via pip in a source setup. Weights: No | Redistribution must comply with AGPL-3.0 including corresponding source. AGPL-3.0 does not forbid commercial use; Ultralytics requires an Enterprise License if the whole project is not open-sourced. |
| BDD100K YOLO26s weights (`bdd100k_yolo26s/best.pt`) | YOLO semantic AOI (10 driving classes) | [dronefreak/bdd100k-yolo26s](https://huggingface.co/dronefreak/bdd100k-yolo26s) (third-party fine-tune on BDD100K) | AGPL-3.0 per model card; BDD100K dataset restricted to educational/research/non-profit use (commercial rights via UC Berkeley) | No | Model card specifies non-commercial redistribution only; review both model card and BDD100K terms before use. |
| Satellite basemap (EOX Sentinel-2 cloudless) | GPS Epoch offline map | [s2maps.eu](https://s2maps.eu), [cloudless.eox.at](https://cloudless.eox.at) | CC BY-NC-SA 4.0 | No; built locally via `software/scripts/maintenance/prepare_basemaps.py` | Attribution ([EOX Non-Commercial License](https://cloudless.eox.at/license-non-commercial)), ShareAlike, non-commercial only. |
| Road basemap (OpenStreetMap) | GPS Epoch offline map | © OpenStreetMap contributors; regional extracts from [download.tiles.coalition.space](https://download.tiles.coalition.space) | ODbL 1.0 | No; built locally | Retain `"© OpenStreetMap contributors"` attribution; derived databases under ODbL; do not bulk-scrape `tile.openstreetmap.org`. |
| `ffmpeg` / `ffprobe` (Windows GPL builds) | Video decoding and probing | [ffmpeg.org](https://ffmpeg.org) | GPL-3.0 (`--enable-gpl --enable-version3`) | No. Not included in the Windows installer either; downloaded in **Settings → Model checkpoints → Third-party open-source libraries** (gyan.dev 7.1.1 essentials build, [GyanD/codexffmpeg](https://github.com/GyanD/codexffmpeg/releases/tag/7.1.1)) to `software/tools/ffmpeg/`, or user-provided under `software/bin/` or `PATH` | HMET runs them as separate programs. Redistributing these binaries triggers GPL-3.0 source/written-offer obligations; the build includes x264/x265, which may be subject to patent licensing in some countries. |

## 2. Permissively licensed components

| Component | Purpose | Upstream | License | Bundled in git | Conditions |
| --- | --- | --- | --- | --- | --- |
| SAM2 (Meta) | Interactive segmentation for Frame AOI | [sam2](https://github.com/facebookresearch/sam2) | Apache-2.0 (`cctorch` component BSD-3-Clause) | Source: No (fetched to `software/assets/third_party/sam2/`); Weights (`sam2.1_hiera_tiny.pt`, Apache-2.0): No | Retain license and notice files. |
| DINOv2 (Meta) | Visual features for AOI mapping | [dinov2](https://github.com/facebookresearch/dinov2) | Apache-2.0 (code and weights) | Source: No (fetched to `software/assets/third_party/dinov2/`); Weights: No | Retain license and copyright notices. |
| LightGlue (CVG) | Local feature matching | [LightGlue](https://github.com/cvg/LightGlue) (`eb42fee2`) | Apache-2.0 | Source: No (fetched to `software/assets/third_party/lightglue/`); Weights (Apache-2.0): No | Retain license files. |
| Cutie | Video object tracking | [Cutie](https://github.com/hkchengrex/Cutie) (`ec5cdd4c`) | MIT (`gui/ritm/` carries its own notices) | Source: No (local inference patches in `software/assets/third_party/cutie/local-changes.diff`); Weights (`base` / `small-mega`, MIT): No | Retain license and copyright notices. |
| llama.cpp (ggml-org) | Local LLM runtime (`llama-server`) for the AI assistant | [llama.cpp](https://github.com/ggml-org/llama.cpp) (`b13024`) | MIT | Source: No; Release zip: No (downloaded from the release page to `software/tools/llama.cpp/` when the user asks for it) | HMET runs it as a separate program. The release zip has no license file of its own; see the upstream [LICENSE](https://github.com/ggml-org/llama.cpp/blob/b13024/LICENSE). Keep the copyright notice if you redistribute it. |
| Granite 4.2 3B (IBM); Gemma 4 E2B / E4B and EmbeddingGemma 2 (Google); Qwen3.5 4B (Alibaba Qwen); NVIDIA Nemotron 3.5 Bolt E4B (NVIDIA, post-trained from Gemma 4 E4B) (GGUF) | Local chat and embedding models for the AI assistant | [ibm-granite/granite-4.2-3b-GGUF](https://huggingface.co/ibm-granite/granite-4.2-3b-GGUF), [ggml-org/gemma-4-E2B-it-GGUF](https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF), [ggml-org/gemma-4-E4B-it-GGUF](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF), [ggml-org/Qwen3.5-4B-GGUF](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF), [ggml-org/embeddinggemma-2-GGUF](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF), [nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB) | Apache-2.0 (Granite, Gemma, EmbeddingGemma, Qwen3.5); OpenMDW-1.1 (Nemotron, [licence](https://openmdw.ai/license/1-1/)) | No (downloaded on request; the list is in `software/assets/LLM_MODEL_CATALOG.json`) | Retain license and notice files with any copy you redistribute. |

## 3. Python dependencies

Declared in `software/pyproject.toml` and `requirements-aoi-env.txt`. PySide6 is used under LGPL-3.0 via unmodified dynamic linking. The Windows installer does not include PyTorch or the NVIDIA CUDA/cuDNN runtime libraries: the app downloads the official PyTorch 2.14 wheel (BSD-3-Clause; CUDA builds carry NVIDIA's license terms) from `download.pytorch.org` in **Settings → Model checkpoints**. PyTorch, `numpy`, `pandas`, `pyarrow`, `opencv-python`, `matplotlib`, `kornia`, `hydra-core`, `pydantic`, `loguru`, and other listed libraries carry MIT, BSD, or Apache-family licenses; `ultralytics` is AGPL-3.0 (Section 1). Exact terms are governed by the license files shipped with each package.

## 4. License file locations (after fetching sources)

These files appear after running `fetch_third_party.py` or completing in-app dependency setup:

- Video sync: `software/materials/sync_mapping/mast3r/{LICENSE,NOTICE,CHECKPOINTS_NOTICE}`, `mast3r/dust3r/LICENSE`, `mast3r/dust3r/croco/{LICENSE,NOTICE}`, `co-tracker/LICENSE.md`
- AOI & tracking: `software/assets/third_party/sam2/{LICENSE,LICENSE_cctorch}`, `third_party/dinov2/facebookresearch_dinov2_main/LICENSE`, `third_party/lightglue/LICENSE`, `third_party/cutie/repo/LICENSE`

## 5. Rust crates inside optional `hmet_native`

`hmet_native` (authored for this project under PolyForm Noncommercial 1.0.0) compiles with PyO3 and `rust-numpy`. Resolved normal/build-time dependencies from `cargo metadata` (including proc-macro crates used at compile time):

| Crate | Version | License | Upstream |
| --- | --- | --- | --- |
| `heck` | 0.5.0 | MIT OR Apache-2.0 | [withoutboats/heck](https://github.com/withoutboats/heck) |
| `indoc` | 2.0.8 | MIT OR Apache-2.0 | [dtolnay/indoc](https://github.com/dtolnay/indoc) |
| `libc` | 0.2.191 | MIT OR Apache-2.0 | [rust-lang/libc](https://github.com/rust-lang/libc) |
| `matrixmultiply` | 0.3.11 | MIT/Apache-2.0 | [bluss/matrixmultiply](https://github.com/bluss/matrixmultiply/) |
| `memoffset` | 0.9.1 | MIT | [Gilnaa/memoffset](https://github.com/Gilnaa/memoffset) |
| `ndarray` | 0.16.1 | MIT OR Apache-2.0 | [rust-ndarray/ndarray](https://github.com/rust-ndarray/ndarray) |
| `num-complex` | 0.4.6 | MIT OR Apache-2.0 | [rust-num/num-complex](https://github.com/rust-num/num-complex) |
| `num-integer` | 0.1.47 | MIT OR Apache-2.0 | [rust-num/num-integer](https://github.com/rust-num/num-integer) |
| `num-traits` | 0.2.19 | MIT OR Apache-2.0 | [rust-num/num-traits](https://github.com/rust-num/num-traits) |
| `numpy` (`rust-numpy`) | 0.25.0 | BSD-2-Clause | [PyO3/rust-numpy](https://github.com/PyO3/rust-numpy) |
| `once_cell` | 1.21.4 | MIT OR Apache-2.0 | [matklad/once_cell](https://github.com/matklad/once_cell) |
| `portable-atomic` | 1.15.0 | Apache-2.0 OR MIT | [taiki-e/portable-atomic](https://github.com/taiki-e/portable-atomic) |
| `portable-atomic-util` | 0.2.8 | Apache-2.0 OR MIT | [taiki-e/portable-atomic](https://github.com/taiki-e/portable-atomic) |
| `proc-macro2` | 1.0.107 | MIT OR Apache-2.0 | [dtolnay/proc-macro2](https://github.com/dtolnay/proc-macro2) |
| `pyo3` | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| `pyo3-build-config` | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| `pyo3-ffi` | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| `pyo3-macros` | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| `pyo3-macros-backend` | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| `quote` | 1.0.47 | MIT OR Apache-2.0 | [dtolnay/quote](https://github.com/dtolnay/quote) |
| `rawpointer` | 0.2.1 | MIT/Apache-2.0 | [bluss/rawpointer](https://github.com/bluss/rawpointer/) |
| `rustc-hash` | 2.1.3 | Apache-2.0 OR MIT | [rust-lang/rustc-hash](https://github.com/rust-lang/rustc-hash) |
| `syn` | 2.0.119 | MIT OR Apache-2.0 | [dtolnay/syn](https://github.com/dtolnay/syn) |
| `target-lexicon` | 0.13.6 | Apache-2.0 WITH LLVM-exception | [bytecodealliance/target-lexicon](https://github.com/bytecodealliance/target-lexicon) |
| `unicode-ident` | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | [dtolnay/unicode-ident](https://github.com/dtolnay/unicode-ident) |
| `unindent` | 0.2.4 | MIT OR Apache-2.0 | [dtolnay/indoc](https://github.com/dtolnay/indoc) |

License texts for these crates ship with their crates.io source archives. Preserve these notices when redistributing `hmet_native` wheels or packaged installers.
