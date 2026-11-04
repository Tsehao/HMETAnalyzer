# SAM 2 (Segment Anything Model 2)

This folder is **not** shipped with the HMET Analyzer repository. It holds third-party source code that is downloaded from its upstream project, so that it stays under its original license and authorship.

| | |
|---|---|
| Upstream | <https://github.com/facebookresearch/sam2> |
| Revision used | `2b90b9f5ceec907a1c18123530e92e794ad901a4` |
| License | Apache-2.0 (`LICENSE`, `LICENSE_cctorch`) |
| Expected location | `software/assets/third_party/sam2` |

## What HMET uses

`LICENSE`, `LICENSE_cctorch`, `MANIFEST.in`, `pyproject.toml`, `setup.py` and the `sam2/` package (Frame AOI, interactive segmentation). Upstream's README, demos, notebooks, training code and checkpoints are not used.

## Local modifications

None. The files are unmodified upstream files.

## How to obtain it

From the repository root:

```bat
python software/scripts/fetch_third_party.py
```

The script fetches exactly the revision above (needs `git` and internet access) and copies the files listed here into this folder. To fetch only this component: `python software/scripts/fetch_third_party.py sam2`.

The package is installed in editable mode by `requirements-aoi-env.txt` (`-e ./software/assets/third_party/sam2`), so run the fetch script **before** `pip install -r requirements-aoi-env.txt`. Model weights (`sam2.1_hiera_*.pt`) are separate; see `docs/INSTALL.md`.

If the code differs from what you see upstream, or something does not work with it, please open an issue at <https://github.com/Tsehao/HMETAnalyzer/issues>.
