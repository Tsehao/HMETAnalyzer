# Pupil Labs export formats (HMET notes)

HMET's own summary for the custom import wizard, written from public knowledge of the formats. Column names differ between app and cloud versions: always check the header row of the user's own file. HMET has no built-in Pupil Labs adapter.

## Neon and Invisible: Pupil Cloud "Timeseries Data" export

One folder per recording, comma-separated CSV with a header row, UTF-8.

- Gaze file: `gaze.csv`. Typical columns: `section id`, `recording id`, `timestamp [ns]`, `gaze x [px]`, `gaze y [px]`, `worn`, `fixation id`, `blink id`, `azimuth [deg]`, `elevation [deg]`.
  - `timestamp [ns]` is an integer in nanoseconds since the Unix epoch (UTC). Convert with unit ns.
  - `gaze x [px]` and `gaze y [px]` are already scene-camera pixels, origin top-left. No scaling or y flip.
  - `worn` is 1 when the glasses are on the head (0/1). It is the closest column to a validity flag.
  - Gaze rate is about 200 Hz in Cloud exports; lower for data recorded live on the phone.
- Scene video: one `.mp4` file in the folder (name contains date and an id). Neon scene camera is 1600 x 1200; Invisible is 1088 x 1080; both about 30 fps.
- Frame times: `world_timestamps.csv` with `timestamp [ns]` per scene frame, same clock as gaze. Row order is the frame index.
- Other files: `fixations.csv` (`start timestamp [ns]`, `end timestamp [ns]`, `duration [ms]`, `fixation x [px]`, `fixation y [px]`), `blinks.csv`, `events.csv` (`name`, `timestamp [ns]`), `imu.csv`, `3d_eye_states.csv` (Neon; pupil diameter columns in mm, e.g. `pupil diameter left [mm]`), `info.json`, `scene_camera.json` (camera intrinsics).
- Privacy: `info.json` can hold wearer and account names; HMET does not need it.

## Pupil Core: Pupil Player export

Export folder `exports/000/` inside the recording folder, comma-separated CSV.

- Gaze file: `gaze_positions.csv`. Typical columns: `gaze_timestamp`, `world_index`, `confidence`, `norm_pos_x`, `norm_pos_y`, `base_data`, `gaze_point_3d_x/y/z`, `eye_center0_3d_x/y/z`, `gaze_normal0_x/y/z` (and `...1...` for the second eye).
  - `gaze_timestamp` is Pupil time in seconds (float, arbitrary start). Convert with unit s.
  - `norm_pos_x` and `norm_pos_y` are normalised 0-1 with the origin at the BOTTOM-left. Multiply by scene width and height, and flip y (y_px = (1 - norm_pos_y) x height).
  - `confidence` is 0-1; samples below about 0.6 are usually treated as invalid. There is no separate validity flag.
- Scene video: `world.mp4` in the recording folder (often 1280 x 720, frame rate varies).
- Frame times: `world_timestamps.csv` in the export folder, Pupil time in seconds, same clock as gaze; or `world_timestamps.npy` in the recording folder.
- Pupil size: `pupil_positions.csv` has `diameter` (pixels in the eye image) and `diameter_3d` (mm, when the 3D eye model is used), one row per eye per sample (`eye_id` 0 or 1). It is a separate table at the eye-camera rate.
