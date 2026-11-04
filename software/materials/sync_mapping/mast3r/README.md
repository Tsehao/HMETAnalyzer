# MASt3R, DUSt3R and CroCo

This folder is **not** shipped with the HMET Analyzer repository. It holds third-party source code that is downloaded from its upstream project, so that it stays under its original license and authorship.

| | |
|---|---|
| Upstream | <https://github.com/naver/mast3r> |
| Revision used | `f5209afc300cec36239a7ac992263f36847bbba0` |
| License | CC BY-NC-SA 4.0 (`LICENSE`, `NOTICE`, `CHECKPOINTS_NOTICE`); checkpoints carry their own non-commercial terms |
| Expected location | `software/materials/sync_mapping/mast3r` |

## What HMET uses

The `mast3r/` package plus its two dependencies, fetched into nested folders:

| Component | Upstream | Revision | Location |
|---|---|---|---|
| DUSt3R | <https://github.com/naver/dust3r> | `3cc8c88c413bb9e34c41db0e0eef99c2ee010b12` | `dust3r/` |
| CroCo | <https://github.com/naver/croco> | `d7de0705845239092414480bd829228723bf20de` | `dust3r/croco/` |

Used for the GPS/video synchronisation reconstruction. Demos, assets and notebooks are omitted.

## Local modifications

None.

## How to obtain it

From the repository root:

```bat
python software/scripts/fetch_third_party.py
```

The script fetches exactly the revision above (needs `git` and internet access) and copies the files listed here into this folder. To fetch only this component: `python software/scripts/fetch_third_party.py mast3r`.

The optional `curope` CUDA extension is not shipped; build it as described in `docs/INSTALL.md` if you want it. The MASt3R checkpoint is separate.

If the code differs from what you see upstream, or something does not work with it, please open an issue at <https://github.com/Tsehao/HMETAnalyzer/issues>.
