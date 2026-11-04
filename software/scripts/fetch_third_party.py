#!/usr/bin/env python3
"""Download the third-party source trees HMET Analyzer needs, at pinned revisions.

These trees are NOT stored in this repository (see each folder's README.md).
Run from anywhere:

    python software/scripts/fetch_third_party.py            # fetch everything
    python software/scripts/fetch_third_party.py sam2 cutie # fetch selected
    python software/scripts/fetch_third_party.py --force    # re-download

Requires `git` and internet access. Each upstream commit is shallow-fetched from
github.com and the needed files are copied into the expected folders.
"""
from __future__ import annotations

import argparse
import fnmatch
import sys
import shutil
import subprocess
import tempfile
from pathlib import Path

SOFTWARE = Path(__file__).resolve().parents[1]
TP = SOFTWARE / "assets" / "third_party"
SM = SOFTWARE / "materials" / "sync_mapping"

# Local modifications to Cutie (see software/assets/third_party/cutie/README.md).
# (file relative to the Cutie repo root, anchor text, text inserted after the anchor)
_CORE = "cutie/inference/inference_core.py"
CUTIE_EDITS = [
    ("cutie/inference/image_feature_store.py",
     "            del self._store[index]\n",
     "\n    def clear(self) -> None:\n"
     '        """Drop all cached features after an inference-memory reset."""\n'
     "        self._store.clear()\n"),
    (_CORE, "        self.memory = MemoryManager(cfg=self.cfg, object_manager=self.object_manager)\n",
     "        self.image_feature_store.clear()\n"),
    (_CORE, "        self.memory.clear_non_permanent_memory()\n", "        self.image_feature_store.clear()\n"),
    (_CORE, "        self.memory.clear_sensory_memory()\n", "        self.image_feature_store.clear()\n"),
    (_CORE, "        memory_readout = self.memory.read(",
     None),  # handled specially: inserted BEFORE the anchor
]
_CORE_BEFORE = (
    "        # Quality-driven tracking may clear sensory memory after rejecting a\n"
    "        # candidate.  Recreate zero sensory state before the next read instead\n"
    "        # of assuming every object still has an entry from the previous step.\n"
    "        self.memory.initialize_sensory_if_needed(key, self.object_manager.all_obj_ids)\n\n"
)


# Each part: repo@rev, copy `include` (top-level names, files or dirs) into `dest`,
# skipping any path matching `exclude` globs. `check` must exist afterwards.
COMPONENTS = {
    "sam2": {
        "parts": [
            {
                "repo": "facebookresearch/sam2",
                "rev": "2b90b9f5ceec907a1c18123530e92e794ad901a4",
                "dest": TP / "sam2",
                "include": ["LICENSE", "LICENSE_cctorch", "MANIFEST.in",
                            "pyproject.toml", "setup.py", "sam2"],
            },
        ],
        "check": [TP / "sam2" / "sam2" / "build_sam.py", TP / "sam2" / "setup.py"],
    },
    "dinov2": {
        "parts": [{
            "repo": "facebookresearch/dinov2",
            "rev": "7764ea0f912e53c92e82eb78a2a1631e92725fc8",
            "dest": TP / "dinov2" / "facebookresearch_dinov2_main",
            "include": ["*"],
            "exclude": ["notebooks", "notebooks/*", "docs", "docs/*"],
        }],
        "check": [TP / "dinov2" / "facebookresearch_dinov2_main" / "hubconf.py"],
    },
    "lightglue": {
        "parts": [{
            "repo": "cvg/LightGlue",
            "rev": "eb42fee2d71449efb0aa5c10549752b5d75384d8",
            "dest": TP / "lightglue",
            "include": ["LICENSE", "lightglue"],
        }],
        "check": [TP / "lightglue" / "lightglue" / "__init__.py"],
    },
    "cutie": {
        "parts": [{
            "repo": "hkchengrex/Cutie",
            "rev": "ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a",
            "dest": TP / "cutie" / "repo",
            "include": ["*"],
            "exclude": ["docs", "docs/*", "examples", "examples/*", "README.md"],
        }],
        "edits": CUTIE_EDITS,
        "check": [TP / "cutie" / "repo" / "cutie" / "inference" / "inference_core.py"],
    },
    "mast3r": {
        "parts": [
            {
                "repo": "naver/mast3r",
                "rev": "f5209afc300cec36239a7ac992263f36847bbba0",
                "dest": SM / "mast3r",
                "include": ["LICENSE", "NOTICE", "CHECKPOINTS_NOTICE", "mast3r"],
            },
            {
                "repo": "naver/dust3r",
                "rev": "3cc8c88c413bb9e34c41db0e0eef99c2ee010b12",
                "dest": SM / "mast3r" / "dust3r",
                "include": ["LICENSE", "dust3r"],
            },
            {
                "repo": "naver/croco",
                "rev": "d7de0705845239092414480bd829228723bf20de",
                "dest": SM / "mast3r" / "dust3r" / "croco",
                "include": ["*"],
                "exclude": ["assets", "assets/*", "*.ipynb", "README.md"],
            },
        ],
        "check": [SM / "mast3r" / "mast3r" / "model.py",
                  SM / "mast3r" / "dust3r" / "dust3r" / "model.py"],
    },
    "co-tracker": {
        "parts": [{
            "repo": "facebookresearch/co-tracker",
            "rev": "82e02e8029753ad4ef13cf06be7f4fc5facdda4d",
            "dest": SM / "co-tracker",
            "include": ["LICENSE.md", "cotracker"],
        }],
        "check": [SM / "co-tracker" / "cotracker" / "__init__.py"],
    },
}


def _checkout(repo: str, rev: str, tmp: Path) -> Path:
    """Shallow-fetch exactly one commit with git (no history, no submodules)."""
    print(f"  fetching {repo}@{rev[:10]} ...")
    work = tmp / repo.replace("/", "_")
    work.mkdir(parents=True, exist_ok=True)
    def git(*a):
        subprocess.run(["git", *a], cwd=work, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    git("init", "-q")
    git("fetch", "-q", "--depth", "1", f"https://github.com/{repo}.git", rev)
    git("-c", "core.autocrlf=false", "checkout", "-q", "FETCH_HEAD")
    return work


def _matches(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, p) for p in patterns)


def _extract(part: dict, tmp: Path) -> int:
    src = _checkout(part["repo"], part["rev"], tmp)
    include = part["include"]
    exclude = part.get("exclude", [])
    dest: Path = part["dest"]
    n = 0
    for path in sorted(src.rglob("*")):
        if path.is_symlink() or not path.is_file() or ".git" in path.relative_to(src).parts[:1]:
            continue
        rel = path.relative_to(src).as_posix()
        top = rel.split("/", 1)[0]
        if "*" not in include and not any(
                rel == i or rel.startswith(i.rstrip("/") + "/") for i in include):
            continue
        if "*" in include and top.startswith("."):
            continue  # .github, .gitignore, ...
        if exclude and _matches(rel, exclude):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        n += 1
    return n


def _apply_edits(root: Path, edits) -> bool:
    for rel, anchor, addition in edits:
        path = root / rel
        raw = path.read_bytes()
        crlf = b"\r\n" in raw
        text = raw.decode("utf-8").replace("\r\n", "\n")
        if addition is None:
            addition, before = _CORE_BEFORE, True
        else:
            before = False
        if (addition + anchor if before else anchor + addition) in text:
            continue  # already applied
        if text.count(anchor) < 1:
            print(f"  ERROR: anchor not found in {rel}: {anchor.strip()[:50]}")
            return False
        # insert after EVERY occurrence of the anchor (or before it)
        text = text.replace(anchor, addition + anchor if before else anchor + addition)
        path.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    print("  applied local Cutie modifications")
    return True


def fetch(name: str, force: bool) -> bool:
    comp = COMPONENTS[name]
    if not force and all(p.exists() for p in comp["check"]):
        print(f"[{name}] already present, skipping (use --force to re-download)")
        return True
    print(f"[{name}]")
    for part in comp["parts"]:
        with tempfile.TemporaryDirectory(prefix="hmet_fetch_") as tmp:
            count = _extract(part, Path(tmp))
        print(f"  {count} files -> {part['dest'].relative_to(SOFTWARE)}")
    edits = comp.get("edits")
    if edits and not _apply_edits(comp["parts"][0]["dest"], edits):
        return False
    missing = [p for p in comp["check"] if not p.exists()]
    if missing:
        print("  ERROR: missing after fetch:", *map(str, missing))
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", metavar="NAME",
                    help="components to fetch: " + ", ".join(COMPONENTS) + " (default: all)")
    ap.add_argument("--force", action="store_true", help="re-download even if present")
    args = ap.parse_args()
    names = args.names or list(COMPONENTS)
    bad = [n for n in names if n not in COMPONENTS]
    if bad:
        print("unknown component(s):", *bad)
        return 2
    ok = all([fetch(n, args.force) for n in names])
    print("\nDone." if ok else "\nFinished with errors.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
