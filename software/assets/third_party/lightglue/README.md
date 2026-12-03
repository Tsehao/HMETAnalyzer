# LightGlue

This folder is **not** shipped with the HMET Analyzer repository. It holds third-party source code that is downloaded from its upstream project, so that it stays under its original license and authorship.

| | |
|---|---|
| Upstream | <https://github.com/cvg/LightGlue> |
| Revision used | `eb42fee2d71449efb0aa5c10549752b5d75384d8` |
| License | Apache-2.0 (`LICENSE`) |
| Expected location | `software/assets/third_party/lightglue` |

## What HMET uses

`LICENSE` and the `lightglue/` package (feature matching for Photo AOI). Upstream's README and demo material are not used.

## Local modifications

None.

## How to obtain it

From the repository root:

```bat
python software/scripts/fetch_third_party.py
```

The script fetches exactly the revision above (needs `git` and internet access) and copies the files listed here into this folder. To fetch only this component: `python software/scripts/fetch_third_party.py lightglue`.

The SuperPoint weights LightGlue can load are not redistributed; see `docs/THIRD_PARTY_NOTICES.md`.

If the code differs from what you see upstream, or something does not work with it, please open an issue at <https://github.com/Tsehao/HMETAnalyzer/issues>.
