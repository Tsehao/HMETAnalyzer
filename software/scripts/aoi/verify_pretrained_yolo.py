"""Utility script to verify local pretrained YOLO checkpoints for driving/traffic semantic AOI."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path


def verify_weights(weights_path: Path, image_path: Path | None = None) -> int:
    print(f"Target weights path: {weights_path.resolve()}")
    if not weights_path.is_file():
        print(f"[STATUS: NOT FOUND] Checkpoint file does not exist at: {weights_path}")
        print("Please download 'best.pt' from https://huggingface.co/dronefreak/bdd100k-yolo26s")
        print(f"and place it at: {weights_path.resolve()}")
        return 1

    size_mb = weights_path.stat().st_size / (1024 * 1024)
    print(f"[STATUS: FOUND] File size: {size_mb:.2f} MB ({weights_path.stat().st_size} bytes)")

    sha256 = hashlib.sha256(weights_path.read_bytes()).hexdigest()
    print(f"SHA-256: {sha256}")

    try:
        from ultralytics import YOLO

        model = YOLO(str(weights_path))
        print(f"Ultralytics Model Task: {getattr(model, 'task', 'unknown')}")
        names = getattr(model, "names", {})
        print(f"Model Categories ({len(names)} classes):")
        for k, v in (names.items() if isinstance(names, dict) else enumerate(names)):
            print(f"  [{k}] {v}")

        if image_path and image_path.is_file():
            print(f"Running test inference on: {image_path}")
            results = model.predict(str(image_path), conf=0.25)
            print(f"Inference complete, detected {len(results[0].boxes)} objects.")

        print("[STATUS: VERIFIED] Model checkpoint loaded and validated successfully.")
        return 0
    except Exception as exc:
        print(f"[STATUS: ERROR] Failed to load checkpoint with Ultralytics: {exc}")
        return 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify Pretrained YOLO driving checkpoint.")
    default_weights = (
        Path(__file__).resolve().parents[2]
        / "assets"
        / "checkpoints"
        / "aoi_semantic"
        / "bdd100k_yolo26s"
        / "best.pt"
    )
    parser.add_argument(
        "--weights",
        type=Path,
        default=default_weights,
        help="Path to YOLO .pt weights file",
    )
    parser.add_argument(
        "--image",
        type=Path,
        default=None,
        help="Optional image path to test predict",
    )
    args = parser.parse_args()
    exit(verify_weights(args.weights, args.image))


if __name__ == "__main__":
    main()
