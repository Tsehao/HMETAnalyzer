# Tobii export formats (HMET notes)

HMET's own summary for the custom import wizard, written from public knowledge of the formats. Field names differ between firmware and software versions: always check the user's own file. HMET has no built-in Tobii adapter.

## Tobii Pro Glasses 3: recording folder from the glasses

- Gaze file: `gazedata.gz`, a gzip-compressed text file with one JSON object per line (JSON Lines), not a CSV.
  - Each line looks like `{"type": "gaze", "timestamp": 12.345, "data": {"gaze2d": [x, y], "gaze3d": [x, y, z], "eyeleft": {...}, "eyeright": {...}}}`.
  - `timestamp` is in seconds (float) from the start of the recording, the same clock as the scene video. Convert with unit s.
  - `data.gaze2d` is normalised 0-1 with the origin at the TOP-left of the scene video. Multiply by scene width and height; no y flip.
  - When no gaze was found, `data` is empty (`{}`). Treat a missing `gaze2d` as an invalid sample.
  - Per eye (`eyeleft`, `eyeright`): `gazeorigin` and `gazedirection` (3D), `pupildiameter` in mm.
  - Gaze rate is 50 Hz or 100 Hz depending on the setting.
- Scene video: `scenevideo.mp4`, usually 1920 x 1080 at 25 fps.
- Frame times: there is no per-frame timestamp file. Read frame times from the video container; video time 0 is the gaze clock's 0.
- Other files: `eventdata.gz` (events and sync signals, JSON Lines), `imudata.gz`, `recording.g3` (JSON metadata such as recording name and duration).

## Tobii Pro Glasses 2: recording folder

- Gaze file: `livedata.json.gz` (older firmware: `livedata.json`), JSON Lines. Each line carries one kind of value, identified by its keys: `gp` (gaze point, normalised 0-1, origin top-left), `pd` (pupil diameter, mm, with `eye` "left" or "right"), `gd`/`pc` (3D direction and centre). `ts` is a timestamp in microseconds; `s` is a status code where 0 means valid.
- Gaze rows and pupil rows are separate lines, so a simple column mapping only covers the `gp` lines.
- Scene video: `fullstream.mp4`; frame times come from the video container.

## Tobii Pro Lab: data export (TSV)

- One tab-separated text file per export, header row. The decimal separator follows the export settings and can be a comma; check before reading numbers.
- Typical columns: `Recording timestamp` (microseconds by default; can be set to ms), `Gaze point X`, `Gaze point Y` (pixels in the scene video or the presented media), `Pupil diameter left`, `Pupil diameter right` (mm), `Validity left`, `Validity right` ("Valid" or "Invalid"), `Eye movement type` ("Fixation", "Saccade", "EyesNotFound", "Unclassified"), `Gaze event duration`, `Fixation point X/Y`, `Participant name`, `Recording name`.
- Exports can hold several recordings and participants in one file; filter by `Recording name` before importing one recording.
- `Participant name` and similar columns are personal data; HMET does not need them.
