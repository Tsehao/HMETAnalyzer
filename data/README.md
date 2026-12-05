# data/

Optional workspace for your own recordings and projects. Its contents are not part of the repository (Git ignores everything here except this file and the demo recording).

`recordings/AIS_Demo_Data_60s` is a 60-second desensitised AIS Glasses recording for trying HMET Analyzer. It may only be used to try and learn the software; see its README for the terms.

`recordings/AOI-Demo_Photo_Lib` has 22 example photos for trying Photo AOIs, with the same kind of terms; see its README.

When this folder exists, the source launcher (`software\run_hmet.bat`) uses it as the workspace; otherwise it uses `software/workspace/`. Original recordings are only read, never modified.

See [docs/DATA_FORMAT.md](../docs/DATA_FORMAT.md) for the project layout and file formats.
