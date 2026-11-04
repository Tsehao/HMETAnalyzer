# Sync Mapping Runtime Materials

This folder is the Software-owned runtime root for the Sync mapping pipeline.
The production service loads MASt3R / DUSt3R / CroCo and CoTracker from this
folder and reads their checkpoints from the adjacent paths. Production Sync no
longer resolves model code or weights through `Test_Sync`.

```text
software/materials/sync_mapping/
├── mast3r/
│   ├── MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth
│   ├── mast3r/
│   └── dust3r/
│       ├── dust3r/
│       └── croco/
└── co-tracker/
    ├── checkpoints/scaled_offline.pth
    └── cotracker/
```

`MODEL_ASSETS_MANIFEST.json` pins the upstream source revisions, checkpoint
sizes and SHA-256 hashes. The two checkpoints total about 2.86 GB and are
excluded from ordinary Git commits; provision them at the paths above before
running Sync or building a distributable package. The Windows distribution
build includes this directory as `materials/sync_mapping`, and includes the
file-loaded transfer pipeline alongside the V01 service. The build validates
each checkpoint's size and SHA-256 against the manifest and stops with the
missing or mismatched paths instead of producing an incomplete bundle.

The source package trees and their upstream license / notice files are not
stored in Git; `software/scripts/fetch_third_party.py` downloads them (see the
README in each folder). The local
`curope.cp311-win_amd64.pyd` is specific to Windows x64, CPython 3.11 and its
PyTorch/CUDA ABI. Do not use it in a different target environment; build a
matching extension there or use CroCo's PyTorch fallback.

Before redistributing the model checkpoints, review the upstream notices and
terms retained beside the corresponding model sources.
