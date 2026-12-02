"""Motion reels for the HTML templates: each 9:16 scene is an image layer and a text layer.

A storyboard chosen by narrative role moves the camera over the image layer (push, pull, pan),
brings the text in from a different side and picks the transition. Nothing is subtitled: the approved text is already on screen, so it is never shown twice.
Scenes are encoded one at a time (low memory) and then joined.
"""

import logging
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from marketpilot.creative import captions as captions_module
from marketpilot.creative import voice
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
# Raise it when the engine changes what a reel looks like: an approved carousel can then get a new draft.
logger = logging.getLogger(__name__)
ENGINE_VERSION = 3


@dataclass(frozen=True)
class Direction:
    """How one scene moves: camera over the image layer, entrance of the text layer and the
    transition INTO the scene."""

    camera: str  # push_in | pull_out | pan_left | pan_up
    text_in: str  # rise | from_left | from_right | fade
    transition: str  # an ffmpeg xfade name


# Chosen by the narrative role, so each scene moves for a reason and neighbours differ.
BY_ROLE: dict[str, Direction] = {
    "gancho": Direction("push_in", "rise", "fade"),
    "problema": Direction("pan_left", "from_left", "smoothleft"),
    "posibilidades": Direction("pull_out", "fade", "smoothup"),
    "evaluacion": Direction("pan_up", "from_right", "wipeleft"),
    "cta": Direction("push_in", "rise", "smoothup"),
}
_CYCLE = tuple(BY_ROLE[r] for r in ("gancho", "problema", "posibilidades", "evaluacion", "cta"))
ZOOM = 0.06  # small enough to stay inside the safe margin around each drawing (see tests)
PAN_ZOOM = 1.05
RISE = 70  # pixels the text travels while it appears
SLIDE = 110


def storyboard(roles: Sequence[str]) -> list[Direction]:
    """One direction per scene; content without roles follows the same sequence by position."""
    return [BY_ROLE.get(role, _CYCLE[i % len(_CYCLE)]) for i, role in enumerate(roles)]


_BASE = ["-hide_banner", "-loglevel", "error", "-nostdin", "-y",
         "-filter_threads", "1", "-filter_complex_threads", "1"]  # fmt: skip
_ENCODE = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           "-threads", str(THREADS), "-r", str(FPS)]  # fmt: skip


@dataclass(frozen=True)
class Caption:
    png: Path
    start: float  # seconds from the start of the scene
    end: float
    x: int
    y: int


def scene_command(
    ffmpeg: str, background: Path, text: Path, seconds: float, index: int, last: bool, output: Path,
    direction: Direction, captions: Sequence[Caption] = (),
) -> list[str]:  # fmt: skip
    """`background` should be twice the video size so the camera move stays smooth."""
    frames = round(seconds * FPS)
    progress = f"on/{max(1, frames - 1)}"
    centre_x, centre_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    x, y = centre_x, centre_y
    if direction.camera == "push_in":
        zoom = f"1+{ZOOM}*{progress}"
    elif direction.camera == "pull_out":
        zoom = f"{1 + ZOOM}-{ZOOM}*{progress}"
    else:
        zoom = f"{PAN_ZOOM}"
        if direction.camera == "pan_left":
            x = f"(iw-iw/zoom)*(1-{progress})"
        else:
            y = f"(ih-ih/zoom)*(1-{progress})"
    delay = 0.15 if index == 0 else TRANSITION
    # Ease out: 1 while the text has not entered, 0 once it rests in place.
    pending = f"pow(1-clip((t-{delay:.2f})/0.7\\,0\\,1)\\,3)"
    dx = {"from_left": f"-{SLIDE}*{pending}", "from_right": f"{SLIDE}*{pending}"}.get(
        direction.text_in, "0"
    )
    dy = f"{RISE}*{pending}" if direction.text_in == "rise" else "0"
    # The text leaves before the cut, so two texts are never blended on screen.
    leave = "" if last else f",fade=t=out:st={seconds - TRANSITION - 0.3:.2f}:d=0.3:alpha=1"
    graph = (
        f"[0:v]zoompan=z='{zoom}':x='{x}':y='{y}':d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS}[bg];"
        f"[1:v]scale={WIDTH}:{HEIGHT},format=rgba,fade=t=in:st={delay:.2f}:d=0.55:alpha=1{leave}[fg];"
        f"[bg][fg]overlay=x='{dx}':y='{dy}':shortest=0[base]"
    )
    inputs = [
        "-i",
        str(background),
        "-loop",
        "1",
        "-framerate",
        str(FPS),
        "-t",
        f"{seconds}",
        "-i",
        str(text),
    ]
    last_label = "base"
    for k, caption in enumerate(captions):
        # Each caption appears with a short fade and leaves with the phrase; it sits in the paragraph's place.
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{seconds}", "-i", str(caption.png)]
        graph += (
            f";[{k + 2}:v]format=rgba,fade=t=in:st={caption.start:.2f}:d=0.12:alpha=1,"
            f"fade=t=out:st={max(caption.start, caption.end - 0.1):.2f}:d=0.1:alpha=1[c{k}]"
            f";[{last_label}][c{k}]overlay=x={caption.x}:y={caption.y}:"
            f"enable='between(t,{caption.start:.2f},{caption.end:.2f})':shortest=0[o{k}]"
        )
        last_label = f"o{k}"
    graph += f";[{last_label}]trim=duration={seconds},format=yuv420p[out]"
    return [ffmpeg, *_BASE, *inputs,
            "-filter_complex", graph, "-map", "[out]", "-t", f"{seconds}",
            *_ENCODE, "-crf", "16", str(output)]  # fmt: skip


def join_command(
    ffmpeg: str,
    clips: list[Path],
    seconds: list[float],
    output: Path,
    directions: Sequence[Direction],
) -> list[str]:
    cmd = [ffmpeg, *_BASE]
    for clip in clips:
        cmd += ["-threads", "1", "-i", str(clip)]
    graph, last, offset = [], "0:v", 0.0
    for i in range(1, len(clips)):
        offset += seconds[i - 1] - TRANSITION
        graph.append(
            f"[{last}][{i}:v]xfade=transition={directions[i].transition}:"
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
        logger.error(
            "ffmpeg falló (%s): %s", done.returncode, done.stderr.decode("utf-8", "replace")[-600:]
        )
        raise RenderError("render_failed")


def mix_command(
    ffmpeg: str, voices: Sequence[Path], starts: Sequence[float], total: float, output: Path,
    music: Path | None = None, music_gain: float = 0.12,
) -> list[str]:  # fmt: skip
    """Voice per scene placed on the reel's timeline, levelled, with optional music well below it
    that dips further while someone speaks."""
    cmd = [ffmpeg, *_BASE]
    for path in voices:
        cmd += ["-i", str(path)]
    graph = [
        f"[{i}:a]aresample=44100,pan=stereo|c0=c0|c1=c0,adelay={round(start * 1000)}|{round(start * 1000)}[a{i}]"
        for i, start in enumerate(starts)
    ]
    labels = "".join(f"[a{i}]" for i in range(len(voices)))
    graph.append(f"{labels}amix=inputs={len(voices)}:normalize=0:duration=longest,"
                 f"loudnorm=I=-16:TP=-1.5:LRA=9,apad=whole_dur={total:.2f}"
                 + (",asplit=2[voice][key]" if music is not None else "[voice]"))  # fmt: skip
    final = "voice"
    if music is not None:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        n = len(voices)
        graph.append(
            f"[{n}:a]aresample=44100,pan=stereo|c0=c0|c1=c1,volume={music_gain},"
            f"afade=t=in:d=1.2,afade=t=out:st={max(0.0, total - 1.5):.2f}:d=1.5[bed]"
        )
        graph.append(
            "[bed][key]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=500[ducked]"
        )
        graph.append("[voice][ducked]amix=inputs=2:normalize=0:duration=first[mix]")
        final = "mix"
    graph.append(
        f"[{final}]atrim=duration={total:.2f},aformat=sample_rates=44100:channel_layouts=stereo[out]"
    )
    return [
        *cmd,
        "-filter_complex",
        ";".join(graph),
        "-map",
        "[out]",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        str(output),
    ]


def mux_command(ffmpeg: str, video: Path, audio: Path, output: Path) -> list[str]:
    return [ffmpeg, *_BASE, "-i", str(video), "-i", str(audio), "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "copy", "-movflags", "+faststart", "-shortest", str(output)]  # fmt: skip


@dataclass(frozen=True)
class Soundtrack:
    """What the reel hears: narration per scene and, optionally, a music bed (audio bytes + level)."""

    narration: voice.Narration
    captions: Sequence[Sequence[tuple[bytes, float, float]]] = ()  # per scene: (png, start, end)
    boxes: Sequence[captions_module.Box | None] = ()
    music: bytes | None = None
    music_gain: float = 0.12


def render_motion_reel(
    scenes: list[tuple[bytes, bytes]], texts: list[str], roles: Sequence[str] = (),
    sound: Soundtrack | None = None,
) -> tuple[bytes, int]:  # fmt: skip
    """(background PNG, transparent text PNG) per scene -> (MP4 bytes, duration in ms)."""
    ffmpeg = _tool("ffmpeg")
    seconds = [s.seconds for s in sound.narration.scenes] if sound else durations(texts)
    directions = storyboard(list(roles) or [""] * len(scenes))
    if not _RENDER_LOCK.acquire(blocking=False):
        raise RenderError("renderer_busy")
    try:
        free = available_memory_mb()
        if free is not None and free < MIN_AVAILABLE_MB:
            raise RenderError("insufficient_memory")
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            clips = []
            for i, (background, text) in enumerate(scenes):
                bg, fg, clip = work / f"bg{i}.png", work / f"fg{i}.png", work / f"clip{i}.mp4"
                bg.write_bytes(background)
                fg.write_bytes(text)
                overlays: list[Caption] = []
                if sound and i < len(sound.captions) and sound.boxes[i] is not None:
                    box = sound.boxes[i]
                    for k, (png, start, end) in enumerate(sound.captions[i]):
                        path = work / f"cap{i}_{k}.png"
                        path.write_bytes(png)
                        overlays.append(Caption(path, start, end, box.x, box.y))  # type: ignore[union-attr]
                _run(
                    scene_command(
                        ffmpeg,
                        bg,
                        fg,
                        seconds[i],
                        i,
                        i == len(scenes) - 1,
                        clip,
                        directions[i],
                        overlays,
                    ),
                    clip,
                )
                clips.append(clip)
            silent = work / "silent.mp4"
            _run(join_command(ffmpeg, clips, seconds, silent, directions), silent)
            output = silent
            if sound:
                starts, at = [], 0.0
                for scene_seconds in seconds:
                    starts.append(at)
                    at += scene_seconds - TRANSITION
                tracks = []
                for i, scene in enumerate(sound.narration.scenes):
                    path = work / f"voice{i}.wav"
                    path.write_bytes(voice.track(scene))
                    tracks.append(path)
                music = None
                if sound.music:
                    music = work / "music.bin"
                    music.write_bytes(sound.music)
                total = sum(seconds) - TRANSITION * (len(seconds) - 1)
                audio = work / "mix.m4a"
                _run(
                    mix_command(ffmpeg, tracks, starts, total, audio, music, sound.music_gain),
                    audio,
                )
                output = work / "reel.mp4"
                _run(mux_command(ffmpeg, silent, audio, output), output)
            duration_ms = validate(output, audio=sound is not None)
            return output.read_bytes(), duration_ms
    finally:
        _RENDER_LOCK.release()
