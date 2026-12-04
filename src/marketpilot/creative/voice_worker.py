# mypy: ignore-errors
"""Runs INSIDE the separate voice interpreter (/opt/voice), never imported by the application.

Reads {"engine", "model", "voice", "speed", "lines": [text, ...], "out": dir} from stdin, writes one
WAV per line (000.wav, 001.wav, ...). It is a different process on purpose:
the speech engines (GPL-3.0 parts) stay at arm's length from MarketPilot's own code.
"""

import json
import os
import sys
import wave
from pathlib import Path


def piper(job):
    from piper import PiperVoice, SynthesisConfig

    voice = PiperVoice.load(job["model"])
    config = SynthesisConfig(length_scale=float(job["length_scale"]))
    for index, line in enumerate(job["lines"]):
        with wave.open(str(Path(job["out"]) / f"{index:03d}.wav"), "wb") as handle:
            voice.synthesize_wav(line, handle, syn_config=config)


def kokoro(job):
    import numpy
    import phonemizer.backend.espeak.api as espeak
    from kokoro_onnx import Kokoro

    # The phonemizer copies the installed library to /tmp, which is mounted noexec on purpose: link
    # to the read-only installed file instead of loading code from a writable directory.
    espeak.shutil.copy = lambda source, target, **_: os.symlink(source, target)

    engine = Kokoro(job["model"], job["voices"])
    for index, line in enumerate(job["lines"]):
        audio, rate = engine.create(
            line, voice=job["voice"], speed=float(job["speed"]), lang="es-419"
        )
        pcm = (numpy.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
        with wave.open(str(Path(job["out"]) / f"{index:03d}.wav"), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(int(rate))
            handle.writeframes(pcm)


def main() -> None:
    job = json.load(sys.stdin)
    {"piper": piper, "kokoro": kokoro}[job["engine"]](job)


if __name__ == "__main__":
    main()
