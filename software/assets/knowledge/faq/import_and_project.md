# Import and Project Troubleshooting

## Project Setup, Workspace Access, and Import Preflight

Issues in this category occur on the Welcome page, Projects page, or New Project dialog when creating a project, opening an existing workspace, navigating into analysis pages, or running folder discovery and storage preflight checks before import. Typical causes include duplicate project names, missing project manifests, oversized source directory trees, or Windows symbolic-link restrictions under relative-link mode.

### Project already exists (PROJECT_ALREADY_EXISTS)

Where: Shown when submitting the "Create a new project" dialog as "Project already exists" (`PROJECT_ALREADY_EXISTS`) or "Project name already exists" with the message "A project named “{value}” already exists at the selected path. The app does not overwrite or reuse it automatically."

Cause: A project folder with the same name already exists in the selected workspace, or an earlier failed creation attempt left an empty project directory at that location. The application never overwrites or reuses existing project folders automatically.

How to fix:
1. Enter a different name in the "Project name" field of the "Create a new project" dialog and submit again.
2. If you want to keep the original name, open the analysis workspace folder in your file manager, verify whether the existing folder is an empty leftover from a failed run, remove or rename it manually if safe, and retry.

Related pages: Welcome, Projects, Create a new project

### Project not found or workspace guard blocks entry (PROJECT_NOT_FOUND)

Where: Clicking an Analysis workspace tab (such as Events, Sync, AOI, or Epoch) displays the guard message "Open or create a project before entering this workspace.", or opening/importing into an existing project fails with "Project not found" (`PROJECT_NOT_FOUND`).

Cause: No valid project is currently active in the application session, or an existing project directory or its `project.json` manifest was moved, renamed, or deleted on disk so the stored project reference no longer resolves.

How to fix:
1. On the Welcome or Projects page, click "Open project" or "Open other…" to select a valid project directory containing `project.json`, or click "+ New project" to create one.
2. If the project folder was moved on disk, locate it again via "Open other…". If `project.json` is missing, create a new project and re-import the raw recordings.

Related pages: Welcome, Projects, Overview

### Import folder too large (DISCOVERY_LIMIT_EXCEEDED)

Where: Reported during folder scanning in "Create a new project" or batch discovery as "Import folder too large" (`DISCOVERY_LIMIT_EXCEEDED`), or discovery warnings indicate that scanning stopped early after reaching directory, depth, or candidate limits.

Cause: The selected "Data source folder" points too high in the directory tree (such as a drive root or a broad parent directory with unrelated folders), exceeding discovery bounds: default `max_depth` is 8 levels (ceiling 32), `max_directories` is 5000 (ceiling 50000), and `max_candidates` is 500 recordings (ceiling 5000).

How to fix:
1. Narrow the "Data source folder" selection to the immediate parent folder containing the study's recordings rather than a drive root or large archive folder.
2. If your dataset genuinely contains more than 500 recordings or deeper nesting, split recordings into smaller subfolders by session or participant group and import them in batches via the Data Import page.

Related pages: Create a new project, Data Import

### Import storage requirements not met (IMPORT_STORAGE_PREFLIGHT_FAILED)

Where: Raised during "Create a new project" or batch import preflight as "Import storage requirements not met" (`IMPORT_STORAGE_PREFLIGHT_FAILED`), often accompanied by "This Windows process has no permission to create file symbolic links (WinError 1314). Relative-link import stopped and did not fall back to copying." or "The required relative file links cannot be created at this storage location".

Cause: New projects use relative-link storage mode (`relative_link`) so videos are linked without duplication. This requires file symbolic-link permission on Windows, source recordings and the project workspace on the same disk volume without symlinked parent directories, and no unrecognized binary attachments larger than 64 MiB inside the recording folder.

How to fix:
1. For WinError 1314, enable Developer Mode in Windows Settings or ask an administrator to grant symbolic-link creation rights to your account, then retry.
2. Place the "Data source folder" and the project workspace on the same local volume and avoid symlinked or network-mapped paths.
3. If preflight reports unrecognized binary attachments larger than 64 MiB, confirm they are not recording inputs, move them out of the recording folder, and re-run the check.

Related pages: Create a new project, Data Import, Settings

## Device Recognition, Quality Checks, and Custom Import

Issues in this category appear on the Data Import page when clicking "Inspect Source Data", in the "Import check" review dialog, or inside the "Add unsupported data" custom import wizard. They cover unrecognized device folder layouts, missing required files, data quality or conflict blocks, and column allowlist or schema restrictions during custom mapping and Parquet queries.

### Device type not recognized (ADAPTER_NOT_RECOGNIZED)

Where: After clicking "Inspect Source Data" on the Data Import page, the checklist reports "The source folder did not match a device" or raises "Device type not recognized" (`ADAPTER_NOT_RECOGNIZED`); in the "Import check" dialog, the row shows "Unrecognized" under Device and "Unrecognized format" under Notes.

Cause: The selected folder layout and filenames do not match any built-in device adapter (Sol Glasses, AIS Class 4, MindLink), the selected "Device adapter" does not match the actual recording device, or the selected path points to a parent folder instead of an individual recording folder.

How to fix:
1. Confirm that "Source folder" points to a single raw recording export folder rather than a multi-subject parent directory.
2. Set "Device adapter" to "Auto-detect" or choose the exact device that recorded the data, then click "Inspect Source Data" again.
3. If the eye tracker is not officially supported, open "Create a new project" and click "Add unsupported data" to define a custom device import rule.

Related pages: Data Import, Create a new project, Import check

### Required file missing (REQUIRED_FILE_MISSING)

Where: Running "Inspect Source Data" on the Data Import page reports "Inspection Failed — {issues} blocking issue(s)" with `REQUIRED_FILE_MISSING` ("Required file missing"), or the "Import check" dialog marks the group as "Blocked" with the note "Add the required files".

Cause: One or more mandatory raw files required by the device adapter (such as the scene video, raw gaze table, frame timestamp file, or calibration metadata) are missing from the source folder, empty, or renamed.

How to fix:
1. Expand "2. Validation checklist" on Data Import or hover over the "Required files" column in the "Import check" dialog to identify the exact missing filenames.
2. Re-export the complete recording from the vendor software or restore the missing files into the source folder with their original filenames intact.
3. Click "Inspect Source Data" again so all checklist items pass and "Start Import" unlocks.

Related pages: Data Import, Import check

### Data quality check failed and recording blocked (QC_BLOCKED and RECORDING_BLOCKED)

Where: Import validation or batch processing fails with "Data quality check failed" (`QC_BLOCKED`) or "Recording blocked" (`RECORDING_BLOCKED`); the "Import check" dialog lists the group status as "Blocked" with "Fix the data source". `RECORDING_BLOCKED` also appears when restoring a trashed recording if a recording with the same ID already exists.

Cause: Required files exist on disk, but the contents fail quality or integrity gates (for example, an empty gaze table with 0 rows, unreadable timestamps, or missing valid samples). During trash restore, an active recording directory or symlink with the target recording ID already exists in `recordings/` and would be overwritten.

How to fix:
1. For blocked imports, verify in the vendor software that the recording is complete and contains valid gaze samples, then replace or exclude the faulty recording before re-inspecting.
2. In the "Import check" dialog, if only some groups are "Blocked", click "Confirm" to proceed with the "Importable" groups while skipping blocked entries.
3. When restoring a recording fails with `RECORDING_BLOCKED`, check "Data management" on the Overview page and exclude or remove the conflicting active recording before retrying the restore.

Related pages: Data Import, Import check, Overview

### Column not allowed and data format not supported (COLUMN_NOT_ALLOWED and SOURCE_SCHEMA_UNSUPPORTED)

Where: In the "Add unsupported data" wizard or when querying canonical gaze Parquet files, errors report "Column not allowed" (`COLUMN_NOT_ALLOWED`) or "Data format not supported" (`SOURCE_SCHEMA_UNSUPPORTED`). The wizard also displays "Only listed columns and conversions can be chosen" or red checks such as "Sample rate is outside 30–2000 Hz" and "Gaze time does not overlap the video".

Cause: Custom import restricts field assignments and unit conversions strictly to the columns and options detected in the sample file, or an incorrect timestamp unit (seconds, milliseconds, microseconds, nanoseconds) places the derived sample rate outside 30–2000 Hz. In Parquet queries, `COLUMN_NOT_ALLOWED` occurs when requesting columns outside the allowlist or optional AIS columns missing from that recording.

How to fix:
1. In step "3 Mapping" of "Add unsupported data", pick only columns and conversions from the dropdown lists; if step "4 Check and save" flags a wrong time unit, follow its hint to switch the "Time" unit (for example from milliseconds to microseconds or seconds).
2. If the frame-times file lacks a clear time column or unit, set "Frame times" to "From the video file".
3. Verify the "Gaze point" coordinate conversion (`Pixels`, `0–1, origin top-left`, or `0–1, origin bottom-left`) against the spot-check frames until no red checks remain, then click "Save device".

Related pages: Create a new project, Add unsupported data

## Stream Binding, Unreadable Sources, and Recording Management

Issues in this category arise on the Project Overview page when binding optional data streams (GPS, IMU, external events, or external video) via "Bind extra data…", running batch stream binding across recordings, or using the "Data management" drawer to delete derived artifacts, exclude recordings from the project, or restore excluded items from `.trash`.

### Data source not readable (SOURCE_NOT_READABLE)

Where: Raised when reading a bound GPS, IMU, external events, or external video file, or validating a discovery root, showing "Data source not readable" (`SOURCE_NOT_READABLE`), "The file {name} cannot be read.", or "This video cannot be read. Check that the file is complete."

Cause: The selected table or video file is corrupted, truncated, in an unsupported encoding or container, locked exclusively by another application, lacks read permissions, or resides outside the project's allowed data folder boundary.

How to fix:
1. Close any external programs (such as spreadsheet editors or video players) that may lock the file, and verify that the file is non-empty and playable or readable locally.
2. Move or copy the stream file into the shared data folder alongside the recordings rather than selecting derived files inside the project folder.
3. For tabular streams (GPS, IMU, external events), confirm the file is plain delimited text (comma, tab, semicolon, or bar) with a valid header row, then re-select it with "Browse…".

Related pages: Overview, Bind extra data

### Stream binding blocked by existing results or time alignment (STREAM_BINDING_HAS_RESULTS and STREAM_ALIGNMENT_BLOCKED)

Where: Saving or replacing a stream binding on the Overview page either stops with `STREAM_BINDING_HAS_RESULTS` ("Results already use this data ({kinds}). Confirm to keep them marked as out of date." or a conflict with sync results from another external video) or fails the check step with `STREAM_ALIGNMENT_BLOCKED` ("None of the rows fall inside the recording. Check the time unit and how the times match the recording.").

Cause: Replacing a stream that already feeds downstream GPS Epochs, marker-based Epochs, gaze mapping, or sync results requires explicit confirmation to mark those outputs as stale. For `STREAM_ALIGNMENT_BLOCKED`, a mismatched timestamp unit or clock-matching mode shifts all rows outside the recording's time span.

How to fix:
1. When prompted about existing results, check "Mark them out of date and bind the new file" on step "4 Check and save" before clicking "Bind"; when replacing an external video that already has sync results, delete the old sync results in "Data management" first or keep the original video file.
2. If no rows fall inside the recording, click "Back" to step "3 Time", verify the timestamp unit, and switch between "Both use real date and time", "Same clock as the recording", or "Enter the recording's start time" with an optional millisecond offset until overlap passes.

Related pages: Overview, Bind extra data

### Original data source protected or recording deletion blocked (ORIGINAL_SOURCE_PROTECTED and RECORDING_DELETE_BLOCKED)

Where: In the "Data management" drawer on the Overview page, attempting to delete the original scene video or native events displays "Original scene video and vendor native events are protected." or raises "Original data source is protected" (`ORIGINAL_SOURCE_PROTECTED`), while excluding a recording raises "Recording deletion blocked" (`RECORDING_DELETE_BLOCKED`).

Cause: The `original_scene` source and vendor-native event projections are immutable provenance anchors and cannot be deleted independently of the recording. Recording exclusion is blocked when a referenced downstream artifact (such as a linked synced dataset or blocking dependency) still locks the recording.

How to fix:
1. To remove original scene data from the project, click "Exclude from project" in "Data management" rather than deleting the `original_scene` source on its own; this moves the project entry and derived cache to `.trash` without modifying raw files on disk.
2. If "Exclude from project" is blocked, inspect the listed dependency reasons in the drawer, delete the blocking downstream artifacts (for example synced external packages or dependent statistics datasets) first, then refresh and retry excluding the recording.

Related pages: Overview, Data management

### Restoring the recording failed (RECORDING_RESTORE_FAILED)

Where: Attempting to restore an excluded recording from `.trash/recordings` raises "Restoring the recording failed" (`RECORDING_RESTORE_FAILED`) with the detail "Recording restore was rolled back".

Cause: Restoring moves the recording directory back into `recordings/` and updates `project.json` and active source selections. If another process locks files inside `.trash` or `recordings/`, write permissions are missing, or path length limits are exceeded, the move fails and rolls back automatically to prevent partial state.

How to fix:
1. Close file explorers, terminals, or media players accessing files inside the project folder so no handles remain open.
2. Verify sufficient free disk space, write permissions on both `recordings/` and `.trash/`, and a short enough workspace path.
3. Refresh the Overview page and retry the restore; if a recording with the same ID already exists in the project, exclude the conflicting entry first.

Related pages: Overview, Data management
