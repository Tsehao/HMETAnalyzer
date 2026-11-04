# DINOv2

This folder is **not** shipped with the HMET Analyzer repository. It holds third-party source code that is downloaded from its upstream project, so that it stays under its original license and authorship.

| | |
|---|---|
| Upstream | <https://github.com/facebookresearch/dinov2> |
| Revision used | `7764ea0f912e53c92e82eb78a2a1631e92725fc8` |
| License | Apache-2.0 for the code (see the `LICENSE*` files after fetching); check the upstream model card for the weights |
| Expected location | `software/assets/third_party/dinov2/facebookresearch_dinov2_main` |

## What HMET uses

The repository tree loaded through `torch.hub` with a local source (`hubconf.py` and the `dinov2/` package), used by Photo AOI for reference-photo matching. `docs/` and `notebooks/` are omitted.

## Local modifications

None.

## How to obtain it

From the repository root:

```bat
python software/scripts/fetch_third_party.py
```

The script fetches exactly the revision above (needs `git` and internet access) and copies the files listed here into this folder. To fetch only this component: `python software/scripts/fetch_third_party.py dinov2`.

Pretrained weights are separate; see `docs/INSTALL.md`.

If the code differs from what you see upstream, or something does not work with it, please open an issue at <https://github.com/Tsehao/HMETAnalyzer/issues>.
