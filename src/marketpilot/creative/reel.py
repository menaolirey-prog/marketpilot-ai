"""Vertical reels with local FFmpeg: approved carousel PNGs + burned-in subtitles + crossfades.

Silent video (no voice, no music). Low-resource by design: 720x1280, 2 encoder threads, one render
at a time per process, free-memory check, hard timeout and output validation with ffprobe.
"""

import io
import json
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageDraw

from marketpilot.creative.render import Brand, RenderError, Slide, _font, _rgb, _wrap

WIDTH, HEIGHT, FPS = 720, 1280, 30
IMAGE_HEIGHT = 900  # 1080x1350 slide scaled to 720x900; subtitles below
FADE = 0.5
MIN_SECONDS, MAX_SECONDS = 15.0, 30.0
MAX_NARRATED_SECONDS = 45.0  # a narrated reel follows its voice instead of hurrying it
THREADS = 2
TIMEOUT_SECONDS = 150
MIN_AVAILABLE_MB = 300
MAX_BYTES = 10 * 1024 * 1024
_RENDER_LOCK = threading.Lock()


def subtitle_for(slide: Slide) -> str:
    """Subtitle = the slide's own approved text, verbatim."""
    return " ".join(t for t in (slide.headline, slide.body, slide.cta) if t)


def durations(subtitles: list[str]) -> list[float]:
    """Seconds per scene by reading length; the final video (with overlaps) lasts 15-30 s."""
    if not 2 <= len(subtitles) <= 6:
        raise RenderError("invalid_scene_count")
    raw = [2.5 + 0.32 * len(s.split()) for s in subtitles]
    overlap = FADE * (len(raw) - 1)
    total = sum(raw) - overlap
    target = min(MAX_SECONDS - 0.5, max(MIN_SECONDS + 0.5, total))
    scale = (target + overlap) / sum(raw)
    result = [round(d * scale, 2) for d in raw]
    if min(result) <= 2 * FADE:
        raise RenderError("text_too_unbalanced")
    return result


def frame(brand: Brand, slide_png: bytes, subtitle: str) -> bytes:
    canvas = Image.new("RGB", (WIDTH, HEIGHT), _rgb(brand.background))
    with Image.open(io.BytesIO(slide_png), formats=["PNG"]) as source:
        canvas.paste(source.convert("RGB").resize((WIDTH, IMAGE_HEIGHT)), (0, 0))
    draw = ImageDraw.Draw(canvas)
    box = (24, IMAGE_HEIGHT + 24, WIDTH - 24, HEIGHT - 56)
    draw.rounded_rectangle(box, radius=24, fill=(17, 17, 17))
    for size in range(36, 21, -2):
        font = _font(brand.font, size, False)
        lines = _wrap(subtitle, font, box[2] - box[0] - 48)
        step = int(size * 1.35)
        if lines is not None and len(lines) * step <= box[3] - box[1] - 32:
            y = box[1] + (box[3] - box[1] - len(lines) * step) // 2
            for line in lines:
                draw.text((WIDTH // 2, y), line, font=font, fill=(255, 255, 255), anchor="ma")
                y += step
            out = io.BytesIO()
            canvas.save(out, "PNG")
            return out.getvalue()
    raise RenderError("subtitle_does_not_fit")


def available_memory_mb() -> int | None:
    """Linux (container). None where it cannot be read."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        return None
    return None


def _tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise RenderError("ffmpeg_not_available")
    return path


def command(ffmpeg: str, frames: list[Path], seconds: list[float], output: Path) -> list[str]:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
           "-filter_threads", "1", "-filter_complex_threads", "1"]  # fmt: skip
    for path, duration in zip(frames, seconds, strict=True):
        cmd += ["-threads", "1", "-loop", "1", "-framerate", str(FPS), "-t", f"{duration}",
                "-i", str(path)]  # fmt: skip
    graph, last, offset = [], "0:v", 0.0
    for i in range(1, len(frames)):
        offset += seconds[i - 1] - FADE
        graph.append(
            f"[{last}][{i}:v]xfade=transition=fade:duration={FADE}:offset={offset:.2f}[v{i}]"
        )
        last = f"v{i}"
    graph.append(f"[{last}]format=yuv420p[out]")
    return [*cmd, "-filter_complex", ";".join(graph), "-map", "[out]", "-an", "-c:v", "libx264",
            "-preset", "veryfast", "-crf", "23", "-threads", str(THREADS), "-r", str(FPS),
            "-movflags", "+faststart", "-fs", str(MAX_BYTES + 1), str(output)]  # fmt: skip


def validate(path: Path, audio: bool = False) -> int:
    """Checks the real file; returns its duration in milliseconds."""
    data = path.read_bytes()
    if not 1000 <= len(data) <= MAX_BYTES or data[4:8] != b"ftyp":
        raise RenderError("invalid_video")
    probe = subprocess.run(  # noqa: S603 - fixed arguments, own temporary file
        [_tool("ffprobe"), "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height,pix_fmt:format=duration", "-of", "json", str(path)],
        capture_output=True, timeout=30, check=False,
    )  # fmt: skip
    if probe.returncode != 0:
        raise RenderError("invalid_video")
    info = json.loads(probe.stdout)
    streams = info.get("streams", [])
    seconds = float(info.get("format", {}).get("duration", 0))
    kinds = [s.get("codec_type") for s in streams]
    if (
        kinds != (["video", "audio"] if audio else ["video"])
        or (streams[0].get("codec_name"), streams[0].get("pix_fmt")) != ("h264", "yuv420p")
        or (streams[0].get("width"), streams[0].get("height")) != (WIDTH, HEIGHT)
        or not MIN_SECONDS <= seconds <= (MAX_NARRATED_SECONDS if audio else MAX_SECONDS)
    ):
        raise RenderError("invalid_video")
    return int(seconds * 1000)


def render_reel(brand: Brand, scenes: list[tuple[bytes, str]]) -> tuple[bytes, int]:
    """(slide PNG, subtitle) per scene -> (MP4 bytes, duration in ms)."""
    ffmpeg = _tool("ffmpeg")
    seconds = durations([s for _, s in scenes])
    if not _RENDER_LOCK.acquire(blocking=False):
        raise RenderError("renderer_busy")
    try:
        free = available_memory_mb()
        if free is not None and free < MIN_AVAILABLE_MB:
            raise RenderError("insufficient_memory")
        with tempfile.TemporaryDirectory() as directory:
            frames = []
            for i, (png, subtitle) in enumerate(scenes):
                path = Path(directory) / f"scene{i}.png"
                path.write_bytes(frame(brand, png, subtitle))
                frames.append(path)
            output = Path(directory) / "reel.mp4"
            try:
                done = subprocess.run(  # noqa: S603 - arguments built here, no shell, no user text
                    command(ffmpeg, frames, seconds, output),
                    capture_output=True, timeout=TIMEOUT_SECONDS, check=False,
                )  # fmt: skip
            except subprocess.TimeoutExpired:
                raise RenderError("render_timeout") from None
            if done.returncode != 0 or not output.exists():
                raise RenderError("render_failed")
            duration_ms = validate(output)
            return output.read_bytes(), duration_ms
    finally:
        _RENDER_LOCK.release()
