**English** · [简体中文](CHANGELOG.zh-CN.md)

# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). HMET Analyzer is currently in beta: interfaces and data formats may still adjust between releases.

## [0.2.1-beta] - 2026-12-08

### Added

- **Per-video playback on the Sync page**: Each video has its own play button, playback bar and frame number, so the same moment can be found in both by hand. The bottom bar plays both videos together and is enabled once an alignment is saved.
- **Clearer manual start frames**: "Take frames shown now" fills both start frames, a line under them shows the resulting offset and how it is saved from frame 0, and "Confirm these frames" saves them with a frame-by-frame map.

### Changed

- **Starts as administrator**: The installed app asks for administrator rights at every start, so file links for projects can be created on computers without Windows Developer Mode. Files can no longer be dragged into the app from an Explorer window that runs without administrator rights; use the folder buttons instead.
- **Shorter IDs**: New recordings and sync runs get 10-character IDs instead of 26, which keeps sync output paths under the Windows path limit. Existing projects keep their IDs.
- **Projects on portable drives**: When the drive cannot hold file links (for example exFAT or FAT32), a new project copies the recording files instead, after a notice.
- **No NVIDIA GPU**: Sync switches to CPU settings (FP32) when CUDA is not available, including with the CPU build of PyTorch, and names the installed PyTorch build in the log. A failed sync shows its first error and where the error log is.
- **Logs**: Sync steps and errors are also written to `pipeline.log` and `error.log` in `%LOCALAPPDATA%\HMET Analyzer\logs`.

### Fixed

- Sync failed in the installed app with "No module named 'scipy.cluster'": the scipy modules used by MASt3R were missing from the installer.
- Buttons on the Data Import page flickered when the pointer rested on their bottom edge.
- The automatic alignment status no longer moves the run button when its message changes length.
- Hand-set start frames saved without a prior automatic alignment kept an incorrect reverse offset.
- On the New Project page, a focus ring stayed on the first device card after an error dialog closed.

## [0.2.0-beta] - 2026-12-08

This release includes the unreleased 0.1.8 and 0.1.9 work.

### Added

- **Local AI assistant (optional, off by default)**: Settings has an AI assistant section with a switch at the top. When the switch is on, you download the llama.cpp runtime and a chat model (Granite 4.2 3B, Gemma 4 E2B/E4B, Qwen3.5 4B or Nemotron 3.5 Bolt E4B), choose the context size and a graphics-memory limit, and press Start. Everything runs on this computer and nothing is uploaded. A model on the graphics card stops by itself when a sync or AOI job needs the memory.
- **Ask HMET**: With the assistant on, the search field in the top bar becomes an ask field that opens into a conversation bubble. Answers stream in and cite numbered passages from the documents shipped with HMET. Questions about the open project ("how many recordings", "fixation count of the second recording") are answered from read-only project data. The assistant can open a page, or propose event detection, which starts only after you press Run on its card. It cannot change or delete project data. Without a running model, the bubble lists the matching passages.
- **Bundled knowledge base**: Page guides, an error FAQ and eye-tracking topics (event detection, data quality, pupillometry, head-mounted recording, AOI metrics and reporting), in English and Chinese. The assistant searches them by keyword and, with the optional EmbeddingGemma 2 model, by meaning.
- **External AI tools (MCP)**: Settings → AI assistant → External connection lets tools such as Claude Code or Codex read the open project while HMET runs. The connection is local only (127.0.0.1), needs an access key and is read-only. Copy buttons give ready-made settings.
- **Custom import wizard**: Recordings from trackers without a built-in adapter (for example Pupil Labs or Tobii) can be imported with a saved rule. The wizard reads one sample folder, proposes the files, columns and units (with help from the local model when it runs; every answer is checked), test-converts the first 1,000 samples with spot-check frames, and saves the rule as a device you can reuse, edit or remove. Such imports are marked as not officially supported.
- **Extra data per recording**: GPS, IMU, external events and an external video can be bound to a recording, replaced or removed on the project overview, one recording at a time or for many recordings with a file name rule. The import preview lists what each recording already has; a moved or changed file is reported instead of being used silently, and results that a new file would change are marked out of date first.
- **Network check for downloads**: When a model download fails, a check tells whether the download sites can be reached from this computer.

### Changed

- **Pupil change in statistics**: `pupil_change_mean_mm` is replaced by `pupil_change_rate_mean_mm_s`, the mean rate of change in mm/s between neighbouring samples of the same eye mode. Pupil samples within ±20 ms of a blink are left out of all pupil measures. **Exported datasets use the new column name; rebuild datasets made with earlier versions** before comparing pupil values.
- **Saccade measures**: Saccade amplitude and peak velocity are "not applicable" (`NO_SACCADE`) when a cell has no saccade, instead of being reported as missing input.
- **First fixation latency**: Shown as "Time to first fixation (TTFF)"; it counts only fixations that start at or after the onset.
- **Interface look**: Reviewed against Apple's Human Interface Guidelines. Secondary text is darker (about 4.8:1 contrast instead of 2.5:1) and warning text uses a darker amber. Boxes, tags and buttons have rounded corners throughout. Segmented controls have an outline and share the width evenly. Motion follows the system setting or the choice in Settings → Interface.
- **Buttons**: Delete buttons on pages are outlined in red; a solid red button appears only in the delete confirmation. Buttons that move to another page are secondary; only a page's own main action is filled.
- **AOI Review**: The low-confidence block is white with an amber caption instead of a filled colour.
- **Recording list**: Names are shortened in the middle, so the recording number at the end stays visible, and the list is a little wider.
- **Sync page**: Before an alignment is run, the inspector says what to do instead of staying empty.
- **Overview**: Each data quality bar marks the 90% valid-sample line, and a legend explains the colours.
- **Licence badges**: Only models with use or redistribution limits are marked amber.

### Fixed

- **Opening a project**: The loading card no longer freezes while the project loads. It is drawn in its own view, so the orbit keeps turning while the rest of the app prepares the pages. The app itself also pauses less while a project opens (longest pause about 0.3 s instead of 1.2–1.4 s): pages that are not on screen update when they are opened, the sidebar no longer rebuilds when a step status changes, and recording sizes are counted faster.
- **Chinese interface**: Table headers and status words on the Recordings and Overview pages were shown in English. They are translated and follow a language switch.

## [0.1.7-beta] - 2026-12-04

### Fixed

- **Gaze on synced sources**: An analysis source built from a synced video placed each gaze sample with one straight-line time fit instead of the frame sync map that the Sync page uses. Near the end of a long recording the gaze could be several hundred frames off on the AOI and Epoch pages, and events were shifted the same way. The builder now looks up each sample's frame in the frame sync map and stops with a message if the map is missing or has changed. **Synced sources built with 0.1.6-beta or earlier must be rebuilt**; results computed from them (AOI mapping, AOI review, events) should be redone.
- **GPS on synced sources**: GPS Epoch, Epoch Review and geofence epochs used the eye-tracker clock on a synced video, which runs about 5 s later in our recordings. They now convert GPS times to the synced video's time with the frame sync map. A synced source without the map gives no geofence epochs and says so, instead of wrong ones.
- **Video stutter while loading**: On the AOI and Epoch pages, playback stuttered for several seconds when the rest of the gaze data was read in the background. That read now waits while a video is playing or a tip is open.
- **Photo AOI**: Save AOI saved nothing and opening the editor could crash; both work again. The model check dialog closes when mapping starts, and after mapping a button opens Review.
- **Page freezes**: Switching analysis sources, Epoch tabs and pages froze the window less. Timelines, gaze lookups and event blocks are prepared once and shared, and unchanged data is no longer sent again.
- **Statistics export**: Each condition now has an `Outside_AOI` row for gaze outside every AOI, zero rows for AOIs that were never looked at, and an "All" row. AOI rows and transition rows are sorted the same way in every condition (All, Outside_AOI, then the AOI library order). Some measure columns were lost when the dataset was saved; they are kept now. In the transition graph `Outside_AOI` is grey and labels no longer overlap.
- **AOI Review**: After Finish review, the button no longer flashes back to the unfinished state while the saved result is read in.
- **AOI default colours**: A new AOI gets a colour that no other AOI in the library shows, whether it is made from frames, YOLO or photos.

### Changed

- **Faster gaze transfer**: MASt3R now runs at FP16 and 384 px by default (512 px FP32 before). Each match takes about half the time, with the same accuracy in our tests, so a run makes about twice as many matches. Size and precision can be changed in Settings and on the Sync page; FP16 needs an NVIDIA GPU. Video frames are no longer decoded several times during tracking.
- **Synced gaze display**: Inside fixations the synced gaze point is steadied, and a single empty frame shows the previous point. Samples that need review are drawn normally.
- **Condition names**: Conditions are shown as `factor_level` (for example `Road_Urban`) instead of codes such as A1 and B2 on the GPS Epoch, Frame Epoch, Epoch Review and Statistics pages. Long names are shortened in the middle. Exported files keep their column names.
- **Overlapping intervals**: Intervals of different factors may now overlap, for example a frame-labelled task phase and a GPS road type. Intervals of one factor still may not. GPS intervals carry a GPS badge in the interval list.
- **Epoch Review**: The timeline shows only the fixation and Epoch lanes.
- **Frame fields**: Start and end frames can be typed, stepped with + and −, or set to the paused video frame with Current.
- **AOI Review**: Low confidence has two arrow buttons, previous and next, so you can step both ways through low-confidence fixations.
- **Photo AOI dialog**: The dialog can be moved by its header. While saving, the main window is dimmed and a loading animation is shown.
- **Run Monitor**: Shows this launch's run history and a terminal with the program log, which can be exported as a `.log` file.
- **Offline maps**: Settings > Storage imports `.mbtiles` files and explains where to get offline map data. Each imported map can be marked as satellite or street map.
- **Uninstall**: The uninstaller removes the downloaded tools, runtime and models, and asks before deleting your settings and user data.
- **Documents**: CHANGELOG, CONTRIBUTING, SECURITY and THIRD_PARTY_NOTICES moved into `docs/`.

### Added

- **Photo AOI tips**: Both steps of the Photo AOI dialog have step-by-step tips on naming the AOI, choosing photos and marking the object with SAM2.
- **Statistics tips**: The Conditions & metrics and Dataset steps have their own step-by-step tips. A loading animation covers the dataset and export tables while a preview is built.
- **Feedback**: Settings > Feedback has a QR code and a link to the feedback questionnaire, and shows where the log files are.

## [0.1.6-beta] - 2026-12-02

### Added

- **Photo AOI with a trained model**: The Photo button on the AOI page works again. Mark the object in each photo with SAM2 and save; with two or more photos the AOI is found by a YOLO model trained on your photos, and with one photo by reference matching as before. Saving does not train. When you run mapping and a model is needed, a window lists the AOIs, photo counts and estimated time; training runs in the background with progress and cancel. Afterwards it shows results on frames from the current recording, and the model is used only after you confirm it. All photo AOIs in a project share one model, which is reused until photos or marks change, and an AOI you did not mark in a photo is ignored there rather than treated as background. A fixation matches an AOI when its average score inside the detected mask reaches 0.50. In our test, 22 photos trained in about 2.5 minutes on an RTX 3070 Ti and used about 3.1 GB of GPU memory; training and mapping cannot run at the same time. Results have not yet been checked against hand-labelled fixations.
- **Choosing the external video**: When no external camera video is found under a recording's names, the Sync page offers **Import external video…** on the external pane. The recording keeps the file's location relative to itself, so it is found again after the data folder moves, and every page reads the same file. The video has to be inside the data folder, like the recordings. A chosen video can be changed or removed until sync results are made with it; after that only the same file can be chosen again, for example after it was moved.

### Changed

- **Factors and levels**: The Experiment design tab is gone. Factors and levels are added with **+** at the bottom of the Factor and Level lists, and removed with the minus beside an item (click twice to confirm), on the Labels, GPS Epoch and Review pages. Changes no longer create a new design version, so saved epochs stay valid and Statistics can still combine recordings labelled before and after the change. Removing a factor or level that saved epochs, geofence zones or marker rules use first lists them. If you confirm, those epochs are deleted (a recording marked complete becomes a draft again), the zones keep their shapes but lose the binding, and those marker rules are removed. A removed item bursts into particles, and lists near the bottom of the window open upwards. Adding a removed name again brings it back. Recordings labelled with an older design move to the current one at their next save if their factors and levels keep the same names.
- **Epoch page headers**: **Frame Epoch** (the former Labels tab), **GPS Epoch** and **Review** are one group of rounded tabs in a white track; the current tab is dark. The group sits at the right end of the header, in the same place on all three pages, and fades from the previous page's tab when you switch pages. The counts are centred in one row, with the buttons on the same line. GPS Epoch shows speed and heading on the map instead of the header.
- **Side panels**: On the AOI, Events, Sync and Epoch pages the right-hand panel now has two parts. Lists, results and hints fill the top; settings and buttons sit at the bottom, right above the main action. The main list or the charts take the free height, so the panel has no large empty area. When the window is too short, the whole panel scrolls.
- **GPS Epoch zones**: The zone panel no longer lists the vertex or centre coordinates of the selected zone. Zones are still drawn and edited on the map.
- **Manage versions button**: On the Epoch, Sync and AOI Review pages it now has the same style as the other header buttons.

### Fixed

- **Video playback**: Videos now play with FFmpeg 7.0 and newer, including the 7.1.1 build downloaded in the app. Before, playback failed with `FFmpeg exited with code 4294967274`. After FFmpeg is downloaded, the app decodes a short test video before replacing the installed version.
- **PyTorch build**: When the NVIDIA driver is missing or too old, the app no longer downloads the CPU build on its own. It asks you to install or update the driver, and lets you check again or choose the CPU build. If the CPU build is installed on a computer that can use the GPU build, you can switch in Settings; if PyTorch is in use, it is replaced after a restart. The app always downloads the build you agreed to. RTX 50 series GPUs now only use the CUDA 13.0 build, which needs driver 580 or newer.
- **Hardware information**: The new path appears as soon as FFmpeg is downloaded, and a restart message appears after PyTorch is downloaded. The app now checks the hardware in the background after each start instead of relying on old saved results. The check runs in a separate process and does a small calculation on the GPU to confirm that it works. NVIDIA GPUs are also recognised when no driver is installed.

## [0.1.5-beta2] - 2026-12-01

### Fixed

- **Downloads**: The app now also uses its bundled root certificates. On computers where Windows did not have GitHub's root certificate, every GitHub download failed, including FFmpeg, Cutie, SuperPoint, LightGlue and YOLO26n, while other sources worked. Certificate checks stay on. Interrupted downloads are retried more often and continue where they stopped if the server supports it. Cancelling no longer waits for the network and also works while files are checked or unpacked. Files briefly locked by security software are retried. Certificate, server and installation errors now have their own messages instead of “Network problem”.

## [0.1.5-beta] - 2026-11-29

### Added

- **Interactive onboarding guide**: Per-page spotlight walkthroughs (`GuideOverlay` / `GuideController`) with step navigation, keyboard shortcuts (`Left`/`Right`/`Esc`, `F1` to replay), and per-page "don't show again" or global "skip all tips" controls.
- **Rust native compute kernels (`hmet_native`)**: AOI mask RLE encode/decode, bounding box/area and IoU can use an optional Rust PyO3 extension, with automatic NumPy fallback. Event detection and preprocessing run in Python with NumPy: Rust made almost no difference to the total time, and the results are identical.
- **Data Management lineage tree**: Interactive causal lineage tree (`Recording → Sync → Events → AOI → Epochs → Statistics`) in the Overview drawer for inspecting derived runs and safely deleting selected versions into `.trash`, while protecting original recordings and vendor native events. Backed by a project-level metadata cache (`derived/data_management_index.json`) for fast loading.
- **In-app dependency downloads and Windows installer (`.exe`)**: Download model checkpoints and third-party source dependencies directly in **Settings → Model checkpoints**, one at a time or as a batch: select the items, review all of their terms on one page and agree once, then follow the queue (skip, stop, retry) in the task centre. Each agreement is recorded locally. Model weights and PyTorch are verified by SHA-256. This release also adds a packaged Windows 64-bit `.exe` installer built with PyInstaller and Inno Setup.

### Changed

- **Full UI upgrade (PySide6 / QML)**: Redesigned every page on a unified Graphite/Slate design system with collapsible left navigation, synchronized dark/light visual hierarchy, GPS Epoch geofence editing, and runtime English / Simplified Chinese switching.
- **Unified version single source of truth**: Centralized the application version (`0.1.5 beta`) across the splash screen, sidebar badge, welcome page, settings citation metadata, and Windows installer.

### Fixed

- **Event detection**: New recomputed runs use a deg/s threshold, with a default of 100 deg/s. Recordings with an exact scene-camera model use directions calculated from scene gaze; other supported recordings use 3D gaze directions. Each run saves which source it used. Existing pixel-based runs can still be viewed, and their saccade chart uses deg and deg/s when true angles are available; saved and exported values stay in pixels. The page now applies the selected detector and threshold, whereas earlier runs always used the 2D detector with its default threshold. Device native runs no longer fail, and detectors without usable data are unavailable.
- **Preprocessing results**: Each recording is now processed as a whole, so results no longer change where data was split into batches. A gap is filled only if the time between the valid samples on both sides is within the limit; otherwise, the whole gap stays empty. Cubic spline interpolation uses nearby samples only, and switches to a straight line if there are too few or the curve strays too far. The One Euro filter uses the real time between samples instead of a fixed 60 Hz, and the heuristic filter no longer delays the signal. These changes affect results, so each run now records its algorithm versions and results from other versions are not reused. Detect events again before comparing them with older results.
- **Preprocessing options**: Savitzky-Golay is now available and supports uneven sampling. New options remove device-labelled blinks, with an adjustable margin, and gaze outside the frame. The page always removes samples marked invalid by the device, so the switch that had no effect is gone. Smoothing and gap filling now also apply to recorded 3D gaze directions used when no scene-camera model is available. Methods and settings are explained and translated, value errors appear beside their fields, and results show how many samples were removed, smoothed or filled.
- **Batch records**: The saved command hash for a batch now includes its preprocessing settings.
- **Event page messages**: Old errors clear when settings change or a new run starts. Invalid preprocessing settings show a short reason. The heuristic filter has a default value, One Euro rejects cutoff values that caused an error, and the cancel button shows progress.
- **Event detection status**: The page now follows a running detection, so it can be cancelled and cannot be started twice by accident. Failures are also shown for checked recordings that are not on screen, with the recording name. Batches say how many recordings failed and give a reason, and end as failed if all of them fail. Failed and cancelled tasks no longer stay "running" in the task centre, and stopping a batch no longer counts the current recording as failed. Overview also updates after batches and after runs of other recordings.
- **Event page errors**: Each error clears once its cause is resolved. Errors from other pages, projects or recordings no longer stay on the page, and failed statistics show the reason instead of an internal code.
- **Event page settings**: A typed parameter value is used even if you click Detect without pressing Enter. An invalid value stays visible and must be fixed before detection can start, and moving to another field no longer interrupts typing. Preprocessing is hidden for Device native because it is not used there. The "Next: AOI" button, which opened Sync, is now "Next: Sync".
- **Sync results in data management**: Time alignments and files left by deleted datasets are now listed under Sync and can be deleted. All alignments of a recording are deleted together, so a deleted result cannot come back, and synced datasets are kept. Deletion is blocked while a sync task runs, or when an older dataset still needs the alignment. Deleting a dataset now also removes its intermediate files, and the Sync page updates straight away.
- **Sync page**: Opening the page or moving to another frame no longer shows "The frame request was cancelled". A frame interrupted by a pause is read again. Old errors clear once their cause is resolved. Progress is shown only on the buttons, including while a source is being created, and alignment states are translated.
- **Cancelling and closing**: Progress updates no longer replace the mapping cancel message. If cancelling takes longer than 10 seconds, the Sync page explains why. After the window closes, the app no longer stays in the background indefinitely because of a stuck task: cancelled tasks get 15 seconds to stop, while saves and other tasks that cannot be cancelled can still finish. If a drive does not respond at all, Windows may keep the process until the drive responds or is disconnected.
- **AOI page**: The "no AOI that can take part in mapping" message clears once an AOI is added and the check passes. Mapping progress now updates after almost every fixation. The short YOLO step no longer counts as half of the work, and the time left no longer includes model loading. The AOI count at the top now has a frame and lines up with the buttons.
- **AOI mapping settings**: Frame coverage, candidates per frame and lead margin now affect reference matching and the custom-model step. Before, they had no effect. A minimum match score below 0.40 now works too, although separate rules can still reject very low scores. Reference matching no longer keeps an extra candidate above the limit. Each frame has at most three, so limits of 3 or more give the same result. The default settings (25%, 4, 0.60 and 0.06) give the same results as before.
- **Photo AOI**: The Photo button on the AOI page is grayed out for now. Clicking it caused an error before the window opened. Inside the photo window, photo-trained YOLO is now grayed out and marked as not available yet. The app cannot train this model, so AOIs saved with this option were skipped during mapping. Any number of photos now uses reference matching by default, with the first as the main photo. You can choose another one. Matching uses only the main photo. Older drafts with the YOLO option are kept as they are and show how to continue.
- **AOI review timeline**: In the Chinese UI, unmatched fixations no longer appear as gray blocks in the AOI lane or as marks in the Confidence lane. They remain in the Fixation lane. Whether a fixation is matched no longer depends on the UI language.
- **AOI review page**: After a fixation is changed, cleared or restored, the result card on the video updates too. Manual decisions show “Manually confirmed” instead of the match score. The AOI library fills the free height, and the version and review sections sit at the bottom. “Next low-conf” is now an orange button in the review section and replaces “Non-fixation”. The toolbar above the video takes one row on smaller windows, which leaves more height for the video.
- **Next low-conf on the AOI review page**: It no longer goes through every unmatched fixation. It now lists scores within ±0.05 of the match cutoff that each method used in that run. This includes weak matches and near misses. High scores that failed another rule and ambiguous results are also included; scores of objects outside the AOI library are not. The button shows how many fixations are listed. The range can be changed above it in steps of 0.01 (0.01 to 0.50) and goes back to 0.05 after a restart. The reason is shown for each listed fixation. Automatic results do not change. Runs without saved cutoffs list only ambiguous results and low-confidence matches.
- **Finishing an AOI review**: The button shows progress while saving. When it is done, “Review complete” stays on the page with the version, time and number of manual and automatic results. A new edit changes it to “Confirm new edits”. If saving fails, the reason is shown under the button. The page now switches to the new version after saving. Before, it stayed on the old version, so saved edits seemed to disappear. Any edits made there were saved to a separate branch and were not included when the review was confirmed again. Results are no longer shown on another recording if you switch while saving. The version list now shows local time instead of UTC.
- **Data management**: When saved information is out of date, recalculating it is faster. In one test project, the preview and two result lists took 1.3 s instead of 8.6 s. This was measured without the app window, with the files already cached by Windows. Each calculation lists the files once, and the same preview is no longer read twice at the same time. The results do not change.
- **Sync sources and Statistics**: One Sync run creates a transfer source and a full source. They could have the same name in menus, so the AOI review and Epochs could be saved on different ones. Statistics then showed “To review” and was blocked. Once both are confirmed to come from the same run, only the full source is offered, and existing selections switch to it. Until it has its own Epochs, it uses those saved on the transfer source without changing their files. A transfer source with AOI data, markers or Epochs that cannot be shared stays available under a different name. Statistics now says which source holds the AOI review and whether the current source lacks event data. Longer explanations can use two lines.
- **Projects with more than 50 recordings**: Opening a project, or refreshing it after an import, deletion or restore, now loads every recording. Before, only the newest 50 were loaded, so pages could miss older ones. Overview and Statistics are no longer limited to 500.
- **Faster project opening**: For synced recordings, opening a project now reads gaze for only the first 900 frames. The rest is read when you first open a page that shows it, such as AOI, Epoch or GPS Epoch. If you jump to a later frame meanwhile, nearby gaze is read first. Large Epoch gaze data is converted in the background. In one test project, opening took about 9 s instead of 17 s.
- **GPS Epoch and Epoch Review**: The gaze dot and trail now appear even if gaze was loaded before you opened the page.
- **Event charts**: Axis titles are larger, so dense Chinese characters stay clear.
- **Overview progress**: AOI and Epoch progress, along with recent activity, now match the results that remain after a deletion. Affected AOI and event lists refresh too.

## [0.1.4] - 2026-10-31 (alpha)

First public source release.

- Import of AIS Glasses and Sol Glasses recordings into a common data format.
- Gaze event detection (fixation, saccade, blink).
- Synchronisation with an external high-definition camera video.
- AOI definition and mapping: select on the video (SAM 2), match a reference photo, or use pretrained YOLO models.
- Epoch labelling and GPS Epoch with offline maps.
- Fixation-based statistics with CSV/Parquet export, a data dictionary and SPSS syntax.
