# Assistant knowledge pack

`knowledge.hmetkb` holds the AI assistant's reference texts in one file: software
page guides, FAQ, eye-tracking topics and device format notes. The assistant's
docs search reads it at start-up, and the installer ships it next to the app.

The file is compressed and masked, with a SHA-256 checksum that is checked on
every read. The mask only keeps the text out of plain editors; it is not
encryption. A changed or damaged pack is refused and the assistant then answers
without these texts.

The Markdown sources are maintained outside this repository. With the sources
in this folder, `software/scripts/maintenance/build_knowledge_pack.py` rebuilds
the pack, and the search reads the sources directly instead of the pack.
