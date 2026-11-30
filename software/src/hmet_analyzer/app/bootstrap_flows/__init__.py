"""Flow mixins that make up ``ApplicationBootstrap``.

Each module owns one functional area of the former single-file bootstrap.
``hmet_analyzer.app.bootstrap.ApplicationBootstrap`` inherits all of them;
construction, settings/preference wiring, routes, project opening and
shutdown stay in ``bootstrap.py``.

- ``project_flow``: Project lifecycle: create/edit/open/switch projects, batch import,
  backend rebinding, recording list updates and summary recording management.
- ``statistics_flow``: Results/Statistics (Page9) wiring and lazy project-level source
  loading.
- ``analysis_source_flow``: Analysis-source selection (original_scene / sync:*),
  recording-load telemetry, source overlay loading and Sync source refresh.
- ``event_flow``: Event detection (Page5): shared scene player bridge, playback
  artifacts, gaze windows, event-run catalog and pipeline start.
- ``aoi_define_flow``: AOI definition (Page6): shared AOI player, SAM preload, AOI
  library actions, run monitor / tracking and mapping completion.
- ``aoi_review_flow``: AOI mapping review (Page7): review recording load, drafts,
  batches, fixation decisions, publishing and version history.
- ``epoch_flow``: Label Epoch and GPS Epoch: recording/source load, timeline events, GPS
  track and revision refresh.
- ``mapping_review_flow``: Primary Review workspace: mapping-run review, revisions and
  recompute.
- ``analysis_context_flow``: Project-wide analysis context refresh after a
  project/recording change.
- ``analysis_navigation``: Analysis sub-page activation: what loads when a sub page
  becomes visible.
- ``analysis_wiring``: Signal/slot wiring between Analysis pages and their controllers.
"""
