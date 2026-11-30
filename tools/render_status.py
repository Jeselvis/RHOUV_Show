#!/usr/bin/env python3
"""
render_status.py — check progress of a running or paused render job.

Usage:
    .venv/bin/python tools/render_status.py [workdir]

workdir defaults to .render_work
"""
import json
import sys
from datetime import datetime
from pathlib import Path


def _hms(seconds: float) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s"


def main() -> None:
    work_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".render_work")
    progress_path = work_dir / "progress.json"

    if not progress_path.exists():
        print(f"No progress.json in {work_dir}")
        print("Run with --workdir to enable progress tracking.")
        sys.exit(1)

    p = json.loads(progress_path.read_text())
    completed = p.get("completed_scenes", [])
    total_scenes = p.get("total_scenes", "?")
    n_done = len(completed)

    frames_dir = work_dir / "frames"
    frame_files = sorted(frames_dir.glob("frame_*.jpg")) if frames_dir.exists() else []
    frame_count = len(frame_files)

    # Latest frame activity
    if frame_files:
        latest_mtime = frame_files[-1].stat().st_mtime
        last_activity = datetime.fromtimestamp(latest_mtime).strftime("%H:%M:%S")
        # Frames per second estimate from last 100 frames
        if len(frame_files) >= 100:
            oldest_of_last = frame_files[-100].stat().st_mtime
            elapsed = latest_mtime - oldest_of_last
            fps_render = 100 / elapsed if elapsed > 0 else 0
        else:
            fps_render = 0
    else:
        last_activity = "none"
        fps_render = 0

    # Estimate total frames from completed scene average
    if completed:
        frames_per_scene = sum(s["frame_count"] for s in completed) / len(completed)
        est_total = int(frames_per_scene * total_scenes) if isinstance(total_scenes, int) else "?"
        pct = f"{100 * frame_count // est_total}%" if isinstance(est_total, int) and est_total > 0 else "?"
    else:
        est_total = "?"
        pct = "?"

    started = p.get("started_at", "")[:19].replace("T", " ")
    updated = p.get("last_updated", "")[:19].replace("T", " ")

    print(f"Episode:  {Path(p['episode']).name}")
    print(f"Output:   {p['output_path']}")
    print(f"Started:  {started}  |  Last checkpoint: {updated}")
    print(f"Scenes:   {n_done}/{total_scenes} complete")
    print(f"Frames:   {frame_count:,} written  (~{est_total:,} est. total, {pct})" if isinstance(est_total, int) else f"Frames:   {frame_count:,} written")
    print(f"Activity: last frame at {last_activity}" + (f"  ({fps_render:.1f} frames/sec)" if fps_render > 0 else ""))

    if completed:
        print()
        print("Completed scenes:")
        for s in sorted(completed, key=lambda x: x["index"]):
            print(f"  Scene {s['index']:02d}  start={s['frame_start']:>6,}  frames={s['frame_count']:>5,}")


if __name__ == "__main__":
    main()
