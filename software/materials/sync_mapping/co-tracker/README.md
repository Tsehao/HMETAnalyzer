# CoTracker

This folder is **not** shipped with the HMET Analyzer repository. It holds third-party source code that is downloaded from its upstream project, so that it stays under its original license and authorship.

| | |
|---|---|
| Upstream | <https://github.com/facebookresearch/co-tracker> |
| Revision used | `82e02e8029753ad4ef13cf06be7f4fc5facdda4d` |
| License | CC BY-NC 4.0 (`LICENSE.md`) |
| Expected location | `software/materials/sync_mapping/co-tracker` |

## What HMET uses

`LICENSE.md` and the `cotracker/` package (point tracking for synchronisation). Demos, notebooks and training code are not used.

## Local modifications

None.

## How to obtain it

From the repository root:

```bat
python software/scripts/fetch_third_party.py
```

The script fetches exactly the revision above (needs `git` and internet access) and copies the files listed here into this folder. To fetch only this component: `python software/scripts/fetch_third_party.py co-tracker`.

The checkpoint `scaled_offline.pth` is separate; see `docs/INSTALL.md`.

If the code differs from what you see upstream, or something does not work with it, please open an issue at <https://github.com/Tsehao/HMETAnalyzer/issues>.
