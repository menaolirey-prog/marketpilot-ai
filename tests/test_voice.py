"""Narration, synchronised captions and audio mixing. The speech engine is replaced by a fake that
produces timed tones, so these tests prove the timing, the layout and the FFmpeg graph, NOT how a
voice sounds: that is verified by listening (see the real-engine test, skipped when not installed)."""

import io
import itertools
import math
import os
import shutil
import struct
import subprocess
import wave
from collections.abc import Sequence
from pathlib import Path

import pytest
from PIL import Image

from marketpilot.creative import captions, motion, voice
from marketpilot.creative import html_render as H
from marketpilot.creative import render as R

RATE = 22050
BRAND = R.Brand("Marca Ficticia", "#ffffff", "#14213d", "#029fc0", "montserrat", None)
ROLES = ("gancho", "problema", "posibilidades", "evaluacion", "cta")


def _tone(seconds: float, hertz: int = 220) -> bytes:
    frames = b"".join(
        struct.pack("<h", int(9000 * math.sin(2 * math.pi * hertz * n / RATE)))
        for n in range(int(seconds * RATE))
    )
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(frames)
    return out.getvalue()


def fake_synth(per_word: float):  # type: ignore[no-untyped-def]
    def synth(voice_id: str, lines: Sequence[str], speed: float) -> list[bytes]:
        return [_tone(max(0.3, len(line.split()) * per_word / speed)) for line in lines]

    return synth


def _slides() -> list[R.Slide]:
    cta = "Conozca más en https://www.ciia-2.com/"
    return [
        R.Slide("Antes de elegir herramienta, elija la tarea", "Cinco pasos para identificar oportunidades.", "", "gancho"),
        R.Slide("Lo repetitivo se esconde en la rutina", "Mientras no esté identificado, cuesta decidir qué revisar primero.", "", "problema"),
        R.Slide("Posibilidades según el caso", "Usos ilustrativos, no proyectos ejecutados.", "", "posibilidades"),
        R.Slide("Tres preguntas antes de decidir", "", "", "evaluacion"),
        R.Slide("Explore con la empresa", "El alcance se define en cada proyecto.", cta, "cta"),
    ]  # fmt: skip


def test_speech_text_reads_an_address_as_its_domain_and_changes_nothing_else() -> None:
    assert (
        voice.speech_text("Conozca más en https://www.ciia-2.com/ hoy")
        == "Conozca más en ciia guion 2 punto com hoy"
    )
    assert voice.speech_text("Sin   enlaces,  tal cual.") == "Sin enlaces, tal cual."


def test_phrases_are_short_and_cover_the_text_exactly() -> None:
    text = "Mientras no esté identificado, cuesta decidir qué revisar primero en su organización."
    parts = voice.phrases(text)
    assert all(len(p.split()) <= voice.MAX_WORDS_PER_CAPTION for p in parts)
    assert " ".join(parts).replace(",", "").split() == text.replace(",", "").split()


def test_speed_is_clamped_to_the_supported_range() -> None:
    assert voice.length_scale(1.0) == 1.0
    assert voice.length_scale(5) == voice.length_scale(voice.MAX_SPEED) < 1
    assert voice.length_scale(0.1) == voice.length_scale(voice.MIN_SPEED) > 1


def test_scene_timing_follows_the_audio_and_the_reel_fits_its_limits() -> None:
    narration = voice.plan(
        _slides(), [True, True, True, False, True], voice.DEFAULT_VOICE, synth=fake_synth(0.32)
    )
    total = sum(s.seconds for s in narration.scenes) - 0.5 * (len(narration.scenes) - 1)
    assert 15.5 <= total <= 44.1 and not narration.trimmed
    for scene in narration.scenes:
        ends = [ln.start + ln.seconds for ln in scene.lines]
        assert all(
            a.start + a.seconds <= b.start + 1e-6 for a, b in itertools.pairwise(scene.lines)
        )
        assert scene.lines[0].start >= voice.LEAD and scene.seconds >= ends[-1]
    assert all(
        ln.caption is False for ln in narration.scenes[3].lines
    )  # cards on screen: no caption
    assert any(ln.caption for ln in narration.scenes[1].lines)
    assert not any(ln.caption for ln in narration.scenes[0].lines if ln.text.startswith("Antes"))


def test_the_voice_is_never_hurried_and_what_does_not_fit_stays_as_text() -> None:
    plan = voice.plan(_slides(), [True] * 5, voice.DEFAULT_VOICE, synth=fake_synth(0.9))
    assert plan.trimmed and plan.speed == 1.0
    assert sum(1 for s in plan.scenes for ln in s.lines if ln.caption) >= 1
    assert any(not any(ln.caption for ln in s.lines) for s in plan.scenes)
    assert sum(s.seconds for s in plan.scenes) - 0.5 * 4 <= 44.1


def test_whole_sentences_are_spoken_at_once() -> None:
    heard: list[str] = []

    def synth(voice_id: str, lines: Sequence[str], speed: float) -> list[bytes]:
        heard.extend(lines)
        return [_tone(1.5) for _ in lines]

    plan = voice.plan(_slides(), [True] * 5, voice.DEFAULT_VOICE, synth=synth)
    assert "Mientras no esté identificado, cuesta decidir qué revisar primero." in heard
    assert "Antes de elegir herramienta, elija la tarea." in heard
    assert sum(1 for s in plan.scenes for ln in s.lines if ln.wav) == len(heard)


def test_a_word_is_not_highlighted_in_a_colour_that_would_vanish() -> None:
    box = captions.Box(0, 0, 640, 120, 34.0, "left", (20, 33, 61))
    png = captions.caption_png("El alcance se define", box, BRAND, (2, 159, 192))
    with Image.open(io.BytesIO(png)) as image:
        raw = image.convert("RGBA").tobytes()
    assert not any(
        raw[k + 3] > 200 and tuple(raw[k : k + 3]) == (2, 159, 192) for k in range(0, len(raw), 4)
    )


def test_a_short_reel_gets_air_instead_of_failing_the_minimum() -> None:
    narration = voice.plan(_slides(), [True] * 5, voice.DEFAULT_VOICE, synth=fake_synth(0.05))
    assert sum(s.seconds for s in narration.scenes) - 2.0 >= 15.4


def test_scene_track_is_as_long_as_the_scene_with_digital_silence_around_the_voice() -> None:
    narration = voice.plan(_slides(), [True] * 5, voice.DEFAULT_VOICE, synth=fake_synth(0.3))
    scene = narration.scenes[1]
    wav = voice.track(scene)
    assert abs(voice.wav_seconds(wav) - scene.seconds) < 0.02
    with wave.open(io.BytesIO(wav)) as handle:
        lead = handle.readframes(int(RATE * (voice.LEAD - 0.05)))
    assert set(lead) == {0}


def test_caption_fills_the_paragraph_box_highlights_one_long_word_and_stays_inside() -> None:
    box = captions.Box(40, 600, 640, 260, 34.0, "center", (20, 33, 61))
    png = captions.caption_png("revisar primero la automatización", box, BRAND)
    with Image.open(io.BytesIO(png)) as image:
        rgba = image.convert("RGBA")
        assert rgba.size == (640, 260)
        box_of_ink = rgba.getchannel("A").getbbox()
        raw = rgba.tobytes()
        accent = sum(
            1
            for k in range(0, len(raw), 4)
            if raw[k + 3] > 200 and tuple(raw[k : k + 3]) == (2, 159, 192)
        )
    assert box_of_ink is not None and box_of_ink[2] <= 640 and box_of_ink[3] <= 260
    assert accent > 200  # the highlighted word is drawn in the brand accent
    assert captions.highlight_index(["sí", "no", "ya"]) is None


def test_caption_slot_is_the_hidden_paragraph_and_is_none_for_cards() -> None:
    cards = R.Slide(
        "Tres preguntas antes de decidir",
        "¿Qué pasos se repiten? ¿Qué información usan?",
        "",
        "evaluacion",
        "evaluacion",
        "car-evaluacion-pasos",
    )
    paragraph = R.Slide(
        "Lo repetitivo se esconde",
        "Mientras no esté identificado, cuesta decidir.",
        "",
        "problema",
        "evaluacion",
        "car-problema-collage",
    )
    with H.studio(BRAND, 2 / 3) as studio:
        studio.png("direccion", (1080, 1920), paragraph, (2, 5), None, "fg", captions=True)
        box = studio.caption_box
        hidden = studio.page.evaluate(
            "getComputedStyle(document.querySelector('.fg main p.body')).visibility"
        )
        studio.png("direccion", (1080, 1920), cards, (4, 5), None, "fg", captions=True)
        none = studio.caption_box
    assert hidden == "hidden" and box is not None and none is None
    assert 0 < box.x < 720 and 0 < box.y < 1280 and box.width > 300 and box.size > 15


@pytest.mark.parametrize("with_music", [False, True])
def test_mix_runs_with_and_without_music(tmp_path: Path, with_music: bool) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg not installed")
    path = tmp_path / "v.wav"
    path.write_bytes(_tone(2.0, 300))
    music = tmp_path / "m.wav"
    music.write_bytes(_tone(1.0, 110))
    out = tmp_path / "mix.m4a"
    done = subprocess.run(  # noqa: S603
        motion.mix_command(ffmpeg, [path], [0.0], 4.0, out, music if with_music else None),
        capture_output=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-300:]


def test_mix_has_voice_and_ducked_music_in_a_valid_audio_track(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg not installed")
    voices = []
    for i in range(2):
        path = tmp_path / f"v{i}.wav"
        path.write_bytes(_tone(2.0, 300))
        voices.append(path)
    music = tmp_path / "music.wav"
    music.write_bytes(_tone(1.0, 110))
    out = tmp_path / "mix.m4a"
    done = subprocess.run(  # noqa: S603
        motion.mix_command(ffmpeg, voices, [0.0, 3.0], 6.0, out, music, 0.12),
        capture_output=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-400:]
    probe = subprocess.run(  # noqa: S603
        [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels,sample_rate:format=duration", "-of", "compact", str(out)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert "codec_name=aac" in probe.stdout and "channels=2" in probe.stdout
    assert 5.8 <= float(probe.stdout.split("duration=")[1]) <= 6.3


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_narrated_reel_is_one_mp4_with_video_and_audio_and_captions() -> None:
    slides = R.directed(
        _slides(),
        ["car-portada-inmersiva", "car-problema-collage", "car-posibilidades-diagrama", "car-evaluacion-pasos", "car-cierre-tipografico"],
        "flujo_conectado",
    )  # fmt: skip
    layers: list[tuple[bytes, bytes]] = []
    boxes = []
    for scale in (4 / 3, 2 / 3):
        with H.studio(BRAND, scale) as studio:
            out = []
            for i, s in enumerate(slides, 1):
                out.append(
                    studio.png(
                        "direccion",
                        (1080, 1920),
                        s,
                        (i, 5),
                        None,
                        "bg" if scale > 1 else "fg",
                        captions=scale < 1,
                    )
                )
                if scale < 1:
                    boxes.append(studio.caption_box)
            layers.append(out)  # type: ignore[arg-type]
    scenes = list(zip(layers[0], layers[1], strict=True))
    narration = voice.plan(
        slides, [b is not None for b in boxes], voice.DEFAULT_VOICE, synth=fake_synth(0.32)
    )
    overlays = [
        [(captions.caption_png(ln.shown, box, BRAND), ln.start, ln.start + ln.seconds + 0.1) for ln in sc.lines if ln.caption and box]
        for sc, box in zip(narration.scenes, boxes, strict=True)
    ]  # fmt: skip
    sound = motion.Soundtrack(narration, overlays, boxes, music=_tone(2.0, 110))
    video, duration_ms = motion.render_motion_reel(scenes, ["x"] * 5, list(ROLES), sound)
    assert video[4:8] == b"ftyp" and 15_000 <= duration_ms <= 45_000


@pytest.mark.skipif(
    not voice.installed(voice.DEFAULT_VOICE), reason="speech engine not installed here"
)
def test_real_engine_speaks_spanish_with_a_plausible_duration() -> None:
    (wav,) = voice.synthesize(
        voice.DEFAULT_VOICE, ["Antes de elegir herramienta, elija la tarea."], 1.0
    )
    assert (
        1.5 <= voice.wav_seconds(wav) <= 6.0
        and os.path.getsize(voice.model_path(voice.DEFAULT_VOICE)) > 10_000_000
    )


def test_every_voice_has_a_commercial_licence_recorded_with_its_source() -> None:
    assert voice.DEFAULT_VOICE in voice.VOICES
    for item in voice.VOICES.values():
        assert item.licence in {"Apache-2.0", "CC0", "Unlicense"} and item.licence_url.startswith(
            "https://"
        )
        assert len(item.model_sha256) == 64
