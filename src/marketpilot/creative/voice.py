"""Local narration for reels: the approved text is spoken, never rewritten.

The speech engine runs in its own interpreter (see voice_worker.py) with voices whose licences were
read from their official model cards. Nothing is sent to any service. Whether a voice SOUNDS natural
is a human judgement: the product offers a preview and says so.
"""

import io
import json
import os
import re
import subprocess
import tempfile
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from marketpilot.creative.render import RenderError, Slide

VOICE_DIR = Path(os.environ.get("MARKETPILOT_VOICE_DIR", "/opt/voice"))
ENGINES = {
    "piper": "Piper 1.8.0, GPL-3.0-or-later (proceso aparte); el audio generado no hereda la licencia del motor",
    "kokoro": "Kokoro-82M v1.0 (pesos Apache-2.0) con kokoro-onnx 0.6.1 (MIT) y eSpeak NG (GPL-3.0, proceso aparte)",
}
KOKORO_MODEL, KOKORO_VOICES = "kokoro-v1.0.int8.onnx", "kokoro-voices-v1.0.bin"
TIMEOUT_SECONDS = 240
MAX_WORDS_PER_CAPTION = 6
GAP = 0.28  # silence between sentences of one scene
LEAD = 0.35  # silence before the first phrase of a scene
TAIL = 0.55
MIN_SPEED, MAX_SPEED = 0.85, 1.15  # relative to normal speaking pace


@dataclass(frozen=True)
class Voice:
    id: str
    label: str
    locale: str
    quality: str
    licence: str
    licence_url: str
    dataset_url: str
    model_sha256: str
    engine: str = "piper"


VOICES: dict[str, Voice] = {
    v.id: v
    for v in (
        Voice("es_MX-claude-high", "Español de México · calidad alta", "es_MX", "alta", "Apache-2.0",
              "https://huggingface.co/rhasspy/piper-voices/blob/main/es/es_MX/claude/high/MODEL_CARD",
              "https://huggingface.co/spaces/HirCoir/Piper-TTS-Spanish",
              "3ef40a71ea63852cd8ab7e6fa7d2ecdcfa67a0b47c9c48e3f10e02ee02083ea0"),  # pragma: allowlist secret
        Voice("es_ES-davefx-medium", "Español de España · calidad media", "es_ES", "media", "CC0",
              "https://huggingface.co/rhasspy/piper-voices/blob/main/es/es_ES/davefx/medium/MODEL_CARD",
              "https://github.com/OHF-Voice/voice-datasets",
              "d2c9224e122321aac3c33343957fff4d0f465226cb74c66b0f520ca3f8c0dd07"),  # pragma: allowlist secret
        Voice("es_MX-ald-medium", "Español de México · calidad media", "es_MX", "media", "Unlicense",
              "https://huggingface.co/rhasspy/piper-voices/blob/main/es/es_MX/ald/medium/MODEL_CARD",
              "https://huggingface.co/datasets/rmcpantoja/Ald_Mexican_Spanish_speech_dataset",
              "6ca4b9bc22b3fa19792c212822186fa0f34cb73c1bdced6be83e4038aa946e10"),  # pragma: allowlist secret
        *(
            Voice(f"kokoro-{name}", label, "es", "neuronal", "Apache-2.0",
                  "https://huggingface.co/hexgrad/Kokoro-82M", "https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md",
                  "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb", "kokoro")  # pragma: allowlist secret
            for name, label in (("ef_dora", "Dora · español · Kokoro"), ("em_alex", "Alex · español · Kokoro"),
                                ("em_santa", "Santa · español · Kokoro"))
        ),
    )
}  # fmt: skip
DEFAULT_VOICE = "es_MX-claude-high"


class VoiceError(RenderError):
    pass


def model_path(voice_id: str) -> Path:
    known = VOICES.get(voice_id)
    if known and known.engine == "kokoro":
        return VOICE_DIR / "models" / KOKORO_MODEL
    return VOICE_DIR / "models" / f"{voice_id}.onnx"


def interpreter() -> Path:
    """The separate interpreter that has the speech engine (overridable only for development)."""
    return Path(os.environ.get("MARKETPILOT_VOICE_PYTHON") or VOICE_DIR / "bin" / "python")


def installed(voice_id: str) -> bool:
    return interpreter().is_file() and model_path(voice_id).is_file()


def length_scale(speed: float) -> float:
    """`speed` 1.0 is the voice's natural pace; above 1 is faster (shorter phonemes)."""
    return round(1.0 / min(MAX_SPEED, max(MIN_SPEED, speed)), 3)


# ------------------------------------------------------------------ text for speech
_URL = re.compile(r"https?://(?:www\.)?([^\s/]+)\S*")
_PAUSE = re.compile(r"(?<=[,;:])\s+|(?<=[.!?])\s+")


def speech_text(text: str) -> str:
    """How the approved text is PRONOUNCED: an address is spoken as its domain and nothing else
    changes. This text is never shown or published."""

    def domain(match: re.Match[str]) -> str:
        host = match.group(1).rstrip(".")
        return host.replace(".", " punto ").replace("-", " guion ")

    return " ".join(_URL.sub(domain, text).split())


def phrases(text: str, limit: int = MAX_WORDS_PER_CAPTION) -> list[str]:
    """Short phrases at natural pauses; none longer than `limit` words, so a caption stays brief."""
    out: list[str] = []
    for piece in _PAUSE.split(text):
        words = piece.split()
        if not words:
            continue
        size = -(-len(words) // -(-len(words) // limit))  # balanced chunks of at most `limit`
        out.extend(" ".join(words[i : i + size]) for i in range(0, len(words), size))
    return out


def sentences(text: str) -> list[str]:
    """Whole sentences, closed with punctuation: speaking them complete keeps natural intonation."""
    parts = [p for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p]
    return [p if p[-1] in ".!?:" else p + "." for p in parts]


def wav_seconds(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav)) as handle:
        return float(handle.getnframes() / handle.getframerate())


def _environment(home: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": home,
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
    }
    extra = os.environ.get("MARKETPILOT_VOICE_PYTHONPATH")  # development only
    return {**env, **({"PYTHONPATH": extra} if extra else {})}


def synthesize(voice_id: str, lines: Sequence[str], speed: float = 1.0) -> list[bytes]:
    """One WAV per line, from the isolated engine. Raises VoiceError if it is not installed."""
    if voice_id not in VOICES or not installed(voice_id):
        raise VoiceError("voice_not_installed")
    if not lines:
        return []
    with tempfile.TemporaryDirectory() as directory:
        job = {"model": str(model_path(voice_id)), "length_scale": length_scale(speed),
               "lines": list(lines), "out": directory, "engine": VOICES[voice_id].engine,
               "speed": min(MAX_SPEED, max(MIN_SPEED, speed)), "voice": voice_id.removeprefix("kokoro-"),
               "voices": str(VOICE_DIR / "models" / KOKORO_VOICES)}  # fmt: skip
        try:
            done = subprocess.run(  # noqa: S603 - fixed interpreter, no shell, text only on stdin
                [str(interpreter()), "-I", str(Path(__file__).with_name("voice_worker.py"))],
                input=json.dumps(job), capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                check=False, env=_environment(directory),
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise VoiceError("voice_timeout") from None
        if done.returncode != 0:
            raise VoiceError("voice_failed")
        return [(Path(directory) / f"{i:03d}.wav").read_bytes() for i in range(len(lines))]


# ------------------------------------------------------------------ narration plan
@dataclass(frozen=True)
class Line:
    text: str  # what is spoken (pronunciation form)
    shown: str  # the approved words it corresponds to
    caption: bool
    start: float  # seconds from the start of the scene
    seconds: float
    wav: bytes  # the whole sentence, on its first phrase; empty on the following phrases


@dataclass(frozen=True)
class SceneAudio:
    lines: tuple[Line, ...]
    seconds: float  # duration of the scene


@dataclass(frozen=True)
class Narration:
    voice: str
    speed: float
    scenes: tuple[SceneAudio, ...]
    trimmed: bool  # True when some paragraphs stay as text because the reel would not fit


def _scene_parts(slide: Slide, captionable: bool) -> list[tuple[str, bool, str]]:
    """(approved words, shown as caption?, kind). The headline is already large on screen: spoken,
    not captioned. The body paragraph is the caption; a call to action is spoken and shown as it is."""
    parts: list[tuple[str, bool, str]] = []
    if slide.headline:
        parts.append((slide.headline, False, "head"))
    if slide.body:
        parts.append((slide.body, captionable, "body"))
    if slide.cta:
        parts.append((slide.cta, False, "cta"))
    return parts


def plan(
    slides: Sequence[Slide],
    captionable: Sequence[bool],
    voice_id: str,
    speed: float = 1.0,
    min_total: float = 15.5,
    max_total: float = 44.0,
    overlap: float = 0.5,
    synth: Callable[[str, Sequence[str], float], list[bytes]] = synthesize,
    script: Sequence[str] | None = None,
) -> Narration:
    """Speaks whole sentences at the chosen pace and times every scene from the real audio; the voice
    is never sped up to fit. If the reel is too long, the paragraphs that do not fit stay on screen
    as text, unspoken (the shortest are spoken first). A short reel gets longer pauses.

    Sentence starts and ends are exact. Inside a sentence the caption changes are estimated from the
    length of each phrase."""

    def parts(index: int, slide: Slide) -> list[tuple[str, bool, str]]:
        cap = captionable[index]
        if script is None:
            return _scene_parts(slide, cap)
        # A paragraph may only leave the screen if the script really says it.
        says_it = bool(slide.body) and slide.body.rstrip(".") in script[index]
        # What is already large on screen, or an address, is spoken but not repeated as a caption.
        return [
            (
                said,
                cap and says_it and "http" not in said and said.rstrip(".") not in slide.headline,
                "script",
            )
            for said in sentences(script[index])
        ]

    shape = [
        [(said, cap, kind) for shown, cap, kind in parts(i, s) for said in sentences(speech_text(shown))]
        for i, s in enumerate(slides)
    ]  # fmt: skip
    wavs = iter(synth(voice_id, [said for scene in shape for said, _c, _k in scene], speed))
    spoken = [[(said, cap, kind, next(wavs)) for said, cap, kind in scene] for scene in shape]

    def assemble(bodies: set[int]) -> tuple[list[SceneAudio], float]:
        scenes = []
        for index, scene in enumerate(spoken):
            at, built = LEAD, []
            for said, cap, kind, wav in scene:
                if kind == "body" and index not in bodies:
                    continue
                seconds, parts = wav_seconds(wav), phrases(said)
                weight, start = sum(len(p) for p in parts), at
                for i, part in enumerate(parts):
                    took = seconds * len(part) / weight
                    built.append(Line(part, part, cap, start, took, wav if i == 0 else b""))
                    start += took
                at += seconds + GAP
            scenes.append(SceneAudio(tuple(built), max(2.4, at - GAP + TAIL)))
        return scenes, sum(sc.seconds for sc in scenes) - overlap * (len(scenes) - 1)

    def body_seconds(scene: list[tuple[str, bool, str, bytes]]) -> float:
        return sum(wav_seconds(w) + GAP for _p, _c, k, w in scene if k == "body")

    trimmed = False
    scenes, total = assemble(set(range(len(slides))))
    if total > max_total:
        trimmed = True
        kept: set[int] = set()
        for index in sorted(range(len(slides)), key=lambda i: body_seconds(spoken[i])):
            if body_seconds(spoken[index]) and assemble(kept | {index})[1] <= max_total:
                kept.add(index)
        scenes, total = assemble(kept)
    if total < min_total:  # breathe: spread the missing time over the scenes
        extra = (min_total - total) / len(scenes)
        scenes = [SceneAudio(s.lines, s.seconds + extra) for s in scenes]
    return Narration(voice_id, round(speed, 3), tuple(scenes), trimmed)


def track(scene: SceneAudio) -> bytes:
    """One WAV for the scene: silence for the lead, each phrase, short gaps and the tail."""
    if not scene.lines:
        raise VoiceError("voice_failed")
    first = scene.lines[0].wav
    with wave.open(io.BytesIO(first)) as handle:
        params = handle.getparams()
    frame = params.sampwidth * params.nchannels

    def silence(seconds: float) -> bytes:
        return bytes(round(seconds * params.framerate) * int(frame))  # zero bytes: digital silence

    pieces, at = [silence(scene.lines[0].start)], scene.lines[0].start
    for line in (ln for ln in scene.lines if ln.wav):
        pieces.append(silence(max(0.0, line.start - at)))
        with wave.open(io.BytesIO(line.wav)) as handle:
            pieces.append(handle.readframes(handle.getnframes()))
        at = line.start + wav_seconds(line.wav)
    pieces.append(silence(max(0.0, scene.seconds - at)))
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setparams(params)
        handle.writeframes(b"".join(pieces))
    return bytes(out.getvalue())
