# Model assets

- `checkpoints/`: model weights. They are not stored in the repository; download them from their official sources and link them in the application (Settings → Models & Weights). See [docs/INSTALL.md](../../docs/INSTALL.md).
- `third_party/`: third-party source trees. Only a `README.md` per component is stored here (upstream, revision, license). Run `python software/scripts/fetch_third_party.py` to download the sources.
- `MODEL_ASSETS_MANIFEST.json`: size and SHA-256 of each checkpoint, and the source files required at runtime. The application uses it to verify linked weights.

The video synchronisation components live in `software/materials/sync_mapping/` and have their own manifest.
