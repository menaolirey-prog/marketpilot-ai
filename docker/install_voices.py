"""Downloads the narration voices and verifies each file against its pinned SHA-256."""

import hashlib
import urllib.request
from pathlib import Path

BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/"
VOICES = {
    "es_MX-claude-high": (
        "es_MX/claude/high",
        "3ef40a71ea63852cd8ab7e6fa7d2ecdcfa67a0b47c9c48e3f10e02ee02083ea0",  # pragma: allowlist secret
        "1afc81f703c0e4cb3b4d7c0dca096b8b54a98806807f0170cf5eb5557723c12d",  # pragma: allowlist secret
    ),
    "es_ES-davefx-medium": (
        "es_ES/davefx/medium",
        "d2c9224e122321aac3c33343957fff4d0f465226cb74c66b0f520ca3f8c0dd07",  # pragma: allowlist secret
        "7d82d069eccca0f87963bd23c33166fe1ef6d24a6b231543931bfe692397f256",  # pragma: allowlist secret
    ),
    "es_MX-ald-medium": (
        "es_MX/ald/medium",
        "6ca4b9bc22b3fa19792c212822186fa0f34cb73c1bdced6be83e4038aa946e10",  # pragma: allowlist secret
        "94bd0137c7736b2b13ec5c04943e4a0a121b2793ad4bf20c64d625365839edc9",  # pragma: allowlist secret
    ),
}
for name, (path, model, config) in VOICES.items():
    for suffix, digest in ((".onnx", model), (".onnx.json", config)):
        data = urllib.request.urlopen(f"{BASE}{path}/{name}{suffix}", timeout=300).read()  # noqa: S310
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit("checksum mismatch: " + name + suffix)
        Path(f"/opt/voice/models/{name}{suffix}").write_bytes(data)

KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
for source, target, digest in (
    (
        "kokoro-v1.0.int8.onnx",
        "kokoro-v1.0.int8.onnx",
        "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",  # pragma: allowlist secret
    ),
    (
        "voices-v1.0.bin",
        "kokoro-voices-v1.0.bin",
        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",  # pragma: allowlist secret
    ),
):
    data = urllib.request.urlopen(KOKORO + source, timeout=600).read()  # noqa: S310
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("checksum mismatch: " + source)
    Path(f"/opt/voice/models/{target}").write_bytes(data)
