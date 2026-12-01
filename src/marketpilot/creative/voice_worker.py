# mypy: ignore-errors
"""Runs INSIDE the separate voice interpreter (/opt/voice), never imported by the application.

Reads {"model": path, "length_scale": float, "lines": [text, ...], "out": dir} from stdin, writes one
WAV per line (000.wav, 001.wav, ...) and prints the sample rate. It is a different process on purpose:
the speech engine (Piper, GPL-3.0) stays at arm's length from MarketPilot's own code.
"""

import json
import sys
import wave
from pathlib import Path

from piper import PiperVoice, SynthesisConfig


def main() -> None:
    job = json.load(sys.stdin)
    voice = PiperVoice.load(job["model"])
    config = SynthesisConfig(length_scale=float(job["length_scale"]))
    out = Path(job["out"])
    for index, line in enumerate(job["lines"]):
        with wave.open(str(out / f"{index:03d}.wav"), "wb") as handle:
            voice.synthesize_wav(line, handle, syn_config=config)
    print(json.dumps({"rate": voice.config.sample_rate, "count": len(job["lines"])}))


if __name__ == "__main__":
    main()
