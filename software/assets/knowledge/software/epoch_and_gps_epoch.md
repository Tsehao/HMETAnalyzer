# Epoch Labeling, GPS Geofence Segmentation, and Epoch Review

## Experiment Design: Factors, Levels, and Conditions

In HMET Analyzer, **Frame Epoch**, **GPS Epoch**, and **Review** (**Epoch Review**) share a single project-wide experiment design. Before labeling intervals or drawing geofences, open the **Factor** and **Level** selectors in the right inspector panel of any Epoch page: use **Add factor** (`+ Add factor`, e.g. `Road type`) to create an independent variable, then use **Add level** (`+ Add level`, e.g. `Highway`) to add condition levels under it. Every recording in the project shares these factors and levels, and edits synchronize bidirectionally across Frame Epoch, GPS Epoch, and Epoch Review.

Each saved Epoch interval binds to one **Factor** and one **Level**. Condition labels display in `Factor_Level` form (truncated in the middle beyond 18 characters; legacy guard prompts also refer to `A1, A2, B1…` coding). Within a recording, intervals belonging to **different factors** may overlap (for example, a task phase labeled on video frames inside a GPS-derived road zone), whereas intervals belonging to the **same factor** must not overlap. If you remove a factor or level that is referenced by saved epochs, bound GPS geofence zones, or marker pairing rules, a confirmation dialog (`DesignRemovalDialog`) lists the affected intervals, finalized recordings that will reopen as drafts, unbound GPS zones, and removed rules before releasing them.

## Frame Epoch: Manual Interval Marking and Video Timeline

Under **Epoch › Frame Epoch**, the left recording list shows each recording's pipeline status (such as `AOI reviewed`, `Epoch draft`, or `Epoch done`) together with multi-select checkboxes used for batch marker generation. Above the stage, the **Video and event source** dropdown switches between the original scene video and synced external video paired with an event run; switching sources is blocked while an unsaved interval draft is open. Toolbar chips toggle **Gaze**, **Trail**, **Events**, **Epochs**, **Mask**, and **Semantic** overlays, and the bottom timeline displays event, AOI, and per-factor Epoch tracks.

Playback supports `0.5x`, `1.0x`, and `2.0x` speeds along with keyboard shortcuts: `Space` (play/pause), `Left`/`Right` (±1 frame), `Shift+Left`/`Shift+Right` (±10 frames), `I` (capture **START FRAME**), `O` (capture **END FRAME**), and `Ctrl+S` (save). In the right inspector, set **START FRAME** and **END FRAME** (`0` to `totalFrames - 1`, with start not after end), pick **Factor** and **Level**, and click **Save epoch** (or **Update epoch** when editing a row from **Saved epochs**). GPS-computed intervals carry a `GPS` badge in **Saved epochs**; clicking any row loads it for editing, and `×` deletes it. Click **Mark recording complete** in the header to lock the revision (**Reopen** unlocks it), after which **Export** becomes available; **Manage versions…** opens the data manager for epoch revisions.

### Generating Intervals from Marker Files (EpochMarkerDialog)

Click **Generate from markers…** in **Frame Epoch** to open the three-step **Generate intervals from markers** dialog (`EpochMarkerDialog`). When multiple recordings are checked in the left list, the dialog runs in batch mode across those checked recordings.

In Step 1 (**Marker source**), click **Scan candidates** to inspect the recording's `source` folder or bound `markers` stream, or click **Load marker file…** to import a `.csv` or `.json` marker file (`Marker files (*.csv *.json)`). You can also enter a `Code` and **Frame** (or click **Current frame** to copy the playhead frame) and use **Add**, **Apply changes**, or **Delete** to manage manual markers.

In Step 2 (**Define rules**), each pairing rule pairs a **START code** (`START`) and an **END code** (`END`) with one **Factor** and **Level**. Intervals are half-open: the `START` frame is included and the `END` frame is excluded. Enter comma-separated codes to skip in **Ignored codes** (for example `REST,BREAK`), click **Add rule**, and then click **Save rules**.

In Step 3 (**Preview & save**), choose a **Commit mode**—**Append non-overlapping intervals** or **Replace a generated batch**—and click **Generate preview**. The preview table lists **Start frame**, **End frame**, **Condition**, **Start marker**, **End marker**, and **Alignment residual (ms)**; clicking any preview row seeks the video to its start frame. Click **Save generated intervals** and then **Confirm** in the warning bar to create a new Epoch draft version for the active recording or all checked recordings.

## GPS Epoch: Track Alignment, Offline Basemaps, and PiP Playback

**Epoch › GPS Epoch** aligns vehicle or participant GPS trajectories with video frames to derive spatial condition intervals. When loading a recording, Core reads `source/gps.csv` (or a user-bound GPS stream) and aligns its `elapsedRealtime` monotonic clock to the session microsecond timeline using `host_monotonic_ns` and `host_elapsed_realtime_ns` anchors in `source/clock_sync.csv`; when synced external video is active, points map to `source_time_us`. If the clock bridge is missing or unalignable, the service reports the failure reason without guessing timestamps.

Offline basemaps are configured under **Settings › Imported basemaps** via **Import basemap files…** or **Open folder**. Import raster `.mbtiles` files (PNG, JPEG, or WebP tiles in Web Mercator `EPSG:3857`; zoom levels 10–17 are recommended for driving) and label each file as **Satellite** or **Street map**. Vector tiles (`.pbf`, vector MBTiles, PMTiles) and Chinese web maps using GCJ-02 or BD-09 coordinates (which shift roads by up to several hundred meters from GPS tracks) are unsupported. When no imported MBTiles covers the track, the map uses **Vector grid fallback**. Above the map, the segmented control switches between **Road** and **Satellite** modes.

The top-right **PiP** window (`Scene PiP · Frame %1`) displays synchronized scene video; toolbar chips toggle **Follow**, **Geofences**, and **PiP**. Bottom-left HUD cards show **SPEED · HEADING** (in `km/h` and `°`), **VEHICLE GPS**, and **CURSOR · %1**, while bottom-right controls provide `+`, `−`, and **Fit**. Clicking a GPS track point or playing the video keeps map cursor and video frame synchronized.

### Drawing Geofences and Auto-Computing Epoch Intervals

Circle and polygon drawing tools in **GPS Epoch** stay locked until the project has at least one factor with a level. Under the **Geofences** inspector tab, pick the default **Factor** and **Level** in **Auto-bind target for new zones**. Above the map, the toolstrip offers **Pan**, **Circle** (drag from center to set radius; minimum drawn `10.0 m`, minimum resized `5.0 m`), **Polygon** (click at least 3 vertices, then press `Return` or click **Finish**; press `Escape` to clear the draft), and **Edit pts** (drag `P1–Pn` vertices or circle radius handles), alongside **Undo** and **Del**. Quick-create buttons **+ Poly** and **+ Circ** place a default zone (circle radius `80.0 m`) near the current GPS point.

Select any zone to edit its **Zone name**, bound **Factor** and **Level**, and the four **Rules for the selected zone**:
- **MIN DWELL(s)**: minimum continuous duration inside the zone to trigger an interval, defaulting to `0.5 s` (`500 ms`).
- **MERGE(s)**: maximum gap between consecutive hits in the same zone to merge when no other zone intervenes, defaulting to `1.5 s` (`1500 ms`).
- **BUF(m)**: outward spatial buffer around the zone boundary in meters, defaulting to `3 m`.
- **PRIO**: integer priority (`≥ 1`); when zones overlap at a track point, the lowest number wins.

Check one or more recordings in the left list and click **Compute Epochs from Geofences** to generate draft intervals. Auto-computation clips around existing manual intervals of the same factor rather than overwriting them, while intervals of different factors may overlap. Switch to the **Manual frame** tab to add or override individual intervals via **Save manual interval**, and click **Mark recording complete** when finished.

## Epoch Review: Boundary Verification, Publishing, and Structured Export

**Epoch › Review** (**Epoch Review**) pairs scene video with a synchronized **GPS Trajectory Context** map to verify intervals before statistics. Header stats show **STATUS** (`Draft` or `Published`), **REVIEWED**, and **FLAGGED** (intervals with `overlap_trimmed` or duration under `0.4 s` are flagged automatically). Toolbar controls filter intervals by **All**, **Unreviewed**, **GPS**, **Manual**, or **Flagged**, step with **‹ Prev**, **Next ›**, and **Next unreviewed**, and toggle **Gaze** and **GPS Map** overlays.

Below the video, **Boundary jump:** buttons and shortcuts `1` (**Start**), `2` (**Mid**), and `3` (**End**) seek directly to interval boundaries, while **Loop interval** repeats playback across the active interval. In the inspector, check **Origin** (`GPS Geofence` or `Manual frame label`) and **Boundary state** (`Overlap trimmed (flagged)`, `Modified (unsaved)`, or `Matched cleanly`). Adjust **Factor**, **Level**, or **START FRAME** / **END FRAME** using the `−5f` / `+5f` nudges or `I` / `O` shortcuts, then click **Save Edit** to save changes or **Restore GPS Auto** to revert to the original GPS bounds. Press `Return` or click **Confirm & Next** to mark an interval confirmed, or **Delete** to remove it.

Once intervals are ready, click **Confirm & Publish Epoch Review** to finalize and lock all intervals (`Published · All N interval(s) locked for Statistics & Export`). Only published Epoch revisions can enter Statistics; **Reopen Review** unlocks a published revision for further edits. After publishing (or once finalized on Frame Epoch), click **Export** to validate that no same-factor intervals overlap and no microsecond time bounds are unresolved, then write `sections.csv`, `section_factors.csv`, `factors.csv`, `levels.csv`, `conditions.json`, and `manifest.json` (plus marker or GPS origin provenance sidecars when applicable).
