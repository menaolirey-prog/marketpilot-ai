"""Motion reels for the HTML templates: each 9:16 scene is a background and a text layer.

The background drifts slowly, the text rises and fades in, and scenes change with alternating
transitions. Nothing is subtitled: the approved text is already on screen, so it is never shown twice.
Scenes are encoded one at a time (low memory) and then joined.
"""

import subprocess
import tempfile
from pathlib import Path

from marketpilot.creative.reel import (
    _RENDER_LOCK,
    FPS,
    HEIGHT,
    MAX_BYTES,
    MIN_AVAILABLE_MB,
    THREADS,
    TIMEOUT_SECONDS,
    WIDTH,
    _tool,
    available_memory_mb,
    durations,
    validate,
)
from marketpilot.creative.render import RenderError

TRANSITION = 0.5  # must match reel.FADE: durations() already accounts for the overlaps
ZOOM = 0.045
RISE = 44  # pixels the text travels while it appears
TRANSITIONS = ("smoothup", "smoothleft", "fade", "smoothup", "smoothleft")
_BASE = ["-hide_banner", "-loglevel", "error", "-nostdin", "-y",
         "-filter_threads", "1", "-filter_complex_threads", "1"]  # fmt: skip
_ENCODE = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           "-threads", str(THREADS), "-r", str(FPS)]  # fmt: skip


def scene_command(
    ffmpeg: str, background: Path, text: Path, seconds: float, index: int, last: bool, output: Path
) -> list[str]:
    """`background` should be twice the video size so the slow zoom stays smooth."""
    frames = round(seconds * FPS)
    progress = f"on/{max(1, frames - 1)}"
    # Even scenes push in, odd scenes pull back: the cut keeps a rhythm.
    zoom = f"1+{ZOOM}*{progress}" if index % 2 == 0 else f"{1 + ZOOM}-{ZOOM}*{progress}"
    delay = 0.15 if index == 0 else TRANSITION
    rise = f"{RISE}*pow(1-clip((t-{delay:.2f})/0.7\\,0\\,1)\\,3)"
    # The text leaves before the cut, so two texts are never blended on screen.
    leave = "" if last else f",fade=t=out:st={seconds - TRANSITION - 0.3:.2f}:d=0.3:alpha=1"
    graph = (
        f"[0:v]zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:"
        f"s={WIDTH}x{HEIGHT}:fps={FPS}[bg];"
        f"[1:v]scale={WIDTH}:{HEIGHT},format=rgba,fade=t=in:st={delay:.2f}:d=0.55:alpha=1{leave}[fg];"
        f"[bg][fg]overlay=x=0:y='{rise}':shortest=0,trim=duration={seconds},format=yuv420p[out]"
    )
    return [ffmpeg, *_BASE, "-i", str(background),
            "-loop", "1", "-framerate", str(FPS), "-t", f"{seconds}", "-i", str(text),
            "-filter_complex", graph, "-map", "[out]", "-t", f"{seconds}",
            *_ENCODE, "-crf", "16", str(output)]  # fmt: skip


def join_command(ffmpeg: str, clips: list[Path], seconds: list[float], output: Path) -> list[str]:
    cmd = [ffmpeg, *_BASE]
    for clip in clips:
        cmd += ["-threads", "1", "-i", str(clip)]
    graph, last, offset = [], "0:v", 0.0
    for i in range(1, len(clips)):
        offset += seconds[i - 1] - TRANSITION
        graph.append(
            f"[{last}][{i}:v]xfade=transition={TRANSITIONS[(i - 1) % len(TRANSITIONS)]}:"
            f"duration={TRANSITION}:offset={offset:.2f}[v{i}]"
        )
        last = f"v{i}"
    graph.append(f"[{last}]format=yuv420p[out]")
    return [*cmd, "-filter_complex", ";".join(graph), "-map", "[out]", *_ENCODE, "-crf", "23",
            "-movflags", "+faststart", "-fs", str(MAX_BYTES + 1), str(output)]  # fmt: skip


def _run(command: list[str], output: Path) -> None:
    try:
        done = subprocess.run(  # noqa: S603 - arguments built here, no shell, no user text
            command, capture_output=True, timeout=TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired:
        raise RenderError("render_timeout") from None
    if done.returncode != 0 or not output.exists():
        raise RenderError("render_failed")


def render_motion_reel(scenes: list[tuple[bytes, bytes]], texts: list[str]) -> tuple[bytes, int]:
    """(background PNG, transparent text PNG) per scene -> (MP4 bytes, duration in ms)."""
    ffmpeg = _tool("ffmpeg")
    seconds = durations(texts)
    if not _RENDER_LOCK.acquire(blocking=False):
        raise RenderError("renderer_busy")
    try:
        free = available_memory_mb()
        if free is not None and free < MIN_AVAILABLE_MB:
            raise RenderError("insufficient_memory")
        with tempfile.TemporaryDirectory() as directory:
            clips = []
            for i, (background, text) in enumerate(scenes):
                paths = [Path(directory) / f"{name}{i}" for name in ("bg", "fg", "clip")]
                bg, fg, clip = (
                    paths[0].with_suffix(".png"),
                    paths[1].with_suffix(".png"),
                    paths[2].with_suffix(".mp4"),
                )
                bg.write_bytes(background)
                fg.write_bytes(text)
                _run(scene_command(ffmpeg, bg, fg, seconds[i], i, i == len(scenes) - 1, clip), clip)
                clips.append(clip)
            output = Path(directory) / "reel.mp4"
            _run(join_command(ffmpeg, clips, seconds, output), output)
            duration_ms = validate(output)
            return output.read_bytes(), duration_ms
    finally:
        _RENDER_LOCK.release()
