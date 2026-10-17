#!/usr/bin/env python3
"""archive_sprint5.py — Archive Sprint 5 tracks in conductor/archive/ and update registries."""

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

root = Path(__file__).resolve().parent.parent
tracks_dir = root / "conductor" / "tracks"
archive_dir = root / "conductor" / "archive"
archive_dir.mkdir(parents=True, exist_ok=True)
now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

sprint5_track_ids = [
    "spatial_activity_rail_navigation_20261018",
    "collapsible_inspector_drawer_20261018",
    "test_spatial_ui_components_coverage_20261018",
]

for tid in sprint5_track_ids:
    src = tracks_dir / tid
    dst = archive_dir / tid
    if not src.exists():
        print(f"Skipping {tid}, not in tracks/")
        continue

    # Mark all tasks in plan.md as checked
    plan_file = src / "plan.md"
    if plan_file.exists():
        content = plan_file.read_text(encoding="utf-8")
        updated_content = content.replace("- [ ]", "- [x]")
        plan_file.write_text(updated_content, encoding="utf-8")

    # Update metadata
    meta_file = src / "metadata.json"
    if meta_file.exists():
        with open(meta_file, "r", encoding="utf-8") as f:
            meta = json.load(f)
        meta["status"] = "archived"
        meta["archived_at"] = now_iso
        with open(meta_file, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)

    # Move to archive (remove existing dst if any)
    if dst.exists():
        shutil.rmtree(dst)
    shutil.move(str(src), str(dst))
    print(f"Archived: {tid} -> {dst}")

print("Sprint 5 tracks archived successfully.")
