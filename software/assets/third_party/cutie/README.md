# Cutie (video object segmentation)

This folder is **not** shipped with the HMET Analyzer repository. It holds third-party source code that is downloaded from its upstream project, so that it stays under its original license and authorship.

| | |
|---|---|
| Upstream | <https://github.com/hkchengrex/Cutie> |
| Revision used | `ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a` |
| License | MIT (`repo/LICENSE`) |
| Expected location | `software/assets/third_party/cutie/repo` |

## What HMET uses

The `cutie/` package and its configuration (mask propagation through the video). Upstream's `docs/`, `examples/` (demo images and masks) and README are omitted.

## Local modifications

Two files are patched by the fetch script (the script applies them automatically):

- `cutie/inference/image_feature_store.py`: adds `ImageFeatureStore.clear()`.
- `cutie/inference/inference_core.py`: clears the image-feature cache whenever memory is reset, and re-creates the sensory state before a memory read (sensory memory may have been cleared after a rejected candidate).

The exact change is listed in [`local-changes.diff`](local-changes.diff) for review.

## How to obtain it

From the repository root:

```bat
python software/scripts/fetch_third_party.py
```

The script fetches exactly the revision above (needs `git` and internet access) and copies the files listed here into this folder. To fetch only this component: `python software/scripts/fetch_third_party.py cutie`.

Weights (`cutie-base-mega.pth`) are separate; see `docs/INSTALL.md`.

If the code differs from what you see upstream, or something does not work with it, please open an issue at <https://github.com/Tsehao/HMETAnalyzer/issues>.
