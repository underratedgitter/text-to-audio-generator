import array
import asyncio
import json
import shutil
import types

import aiohttp
from edge_tts import exceptions as edge_exceptions
import pytest

from main import AudioPipeline
from utils import Config
import voiceover as voiceover_module
from voiceover import VoiceoverGenerator


@pytest.fixture(autouse=True)
def no_tts_service(monkeypatch):
    """The fallback chain would otherwise reach a real service from a failing test."""

    def refuse(*args, **kwargs):
        raise RuntimeError("tests must not call a TTS service")

    monkeypatch.setattr(voiceover_module.edge_tts, "Communicate", refuse)
    monkeypatch.setattr(voiceover_module, "gTTS", refuse)


@pytest.fixture
def generator(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        f"""
tts:
  engine: edge-tts
  voice: en-US-JennyNeural
  speaking_rate: 1.0
  pitch: 0
logging:
  level: INFO
  log_file: {tmp_path / 'pipeline.log'}
output:
  base_directory: {tmp_path / 'output'}
""",
        encoding="utf-8",
    )
    return VoiceoverGenerator(Config(str(config_file)))


def test_clean_text_removes_scene_markers(generator):
    text = "[SCENE: Opening]\nHello there.\n\n\n\n[SCENE: End]\nGoodbye."
    cleaned = generator._clean_text_for_tts(text)

    assert "SCENE" not in cleaned
    assert "Hello there." in cleaned
    assert "Goodbye." in cleaned
    assert "\n\n\n" not in cleaned


def test_format_rate_default_is_zero_percent(generator):
    assert generator._format_rate(1.0) == "+0%"


@pytest.mark.parametrize(
    "rate,expected",
    [
        (1.5, "+50%"),
        (0.5, "-50%"),
        (0.9, "-10%"),
        (1.1, "+10%"),
    ],
)
def test_format_rate(generator, rate, expected):
    assert generator._format_rate(rate) == expected


def test_format_pitch_default_is_zero_hz(generator):
    assert generator._format_pitch(0) == "+0Hz"


@pytest.mark.parametrize(
    "pitch,expected",
    [
        (10, "+10Hz"),
        (-5, "-5Hz"),
    ],
)
def test_format_pitch(generator, pitch, expected):
    assert generator._format_pitch(pitch) == expected


def test_estimate_duration_scales_with_word_count(generator):
    ten_words = " ".join(["word"] * 10)
    twenty_words = " ".join(["word"] * 20)

    assert generator._estimate_duration(twenty_words) == pytest.approx(
        2 * generator._estimate_duration(ten_words)
    )


def test_estimate_duration_scales_inversely_with_speaking_rate(generator):
    text = " ".join(["word"] * 10)
    normal = generator._estimate_duration(text)

    generator.speaking_rate = 2.0
    faster = generator._estimate_duration(text)

    assert faster == pytest.approx(normal / 2)


def test_generate_voiceover_rejects_empty_script(generator, tmp_path):
    script_data = {"full_script": "[SCENE: Opening]\n\n"}

    with pytest.raises(ValueError):
        generator.generate_voiceover(script_data, tmp_path)


def test_generate_voiceover_removes_empty_file_after_failure(generator, tmp_path, monkeypatch):
    output_path = tmp_path / "voiceover.mp3"

    def fail_after_writing_empty_file(text, path):
        # TTS engines create the target file before streaming audio, so a
        # failure mid-stream can leave an empty file behind.
        path.write_bytes(b"")
        raise RuntimeError("TTS service unavailable")

    def fail_also(text, path):
        raise RuntimeError("gTTS unavailable")

    monkeypatch.setattr(generator, "_generate_edge_tts", fail_after_writing_empty_file)
    monkeypatch.setattr(generator, "_generate_gtts", fail_also)
    monkeypatch.setattr(
        generator, "_generate_offline_tts", fail_also
    )

    with pytest.raises(RuntimeError):
        generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert not output_path.exists()


def test_generate_voiceover_rejects_engine_producing_empty_file(generator, tmp_path, monkeypatch):
    output_path = tmp_path / "voiceover.mp3"

    def produce_empty_file(text, path):
        path.write_bytes(b"")

    def fallback_also_fails(text, path):
        raise RuntimeError("fallback also failed")

    monkeypatch.setattr(generator, "_generate_edge_tts", produce_empty_file)
    monkeypatch.setattr(generator, "_generate_gtts", fallback_also_fails)
    monkeypatch.setattr(generator, "_generate_offline_tts", fallback_also_fails)

    with pytest.raises(RuntimeError):
        generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert not output_path.exists()


def test_generate_voiceover_falls_back_to_gtts_when_edge_tts_fails(
    generator, tmp_path, monkeypatch
):
    output_path = tmp_path / "voiceover.mp3"

    def failing_edge_tts(text, path):
        path.write_bytes(b"")
        raise RuntimeError("edge-tts 403")

    def working_gtts(text, path):
        path.write_bytes(b"fake mp3 bytes")

    monkeypatch.setattr(generator, "_generate_edge_tts", failing_edge_tts)
    monkeypatch.setattr(generator, "_generate_gtts", working_gtts)

    result = generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert result["engine"] == "gtts"
    assert output_path.exists()
    assert output_path.read_bytes() == b"fake mp3 bytes"


def test_generate_voiceover_falls_back_offline_when_all_online_engines_fail(
    generator, tmp_path, monkeypatch
):
    output_path = tmp_path / "voiceover.mp3"

    def failing_writer(text, path):
        path.write_bytes(b"")
        raise RuntimeError("engine unreachable")

    def working_offline(text, path):
        path.write_bytes(b"offline mp3 bytes")

    monkeypatch.setattr(generator, "_generate_edge_tts", failing_writer)
    monkeypatch.setattr(generator, "_generate_gtts", failing_writer)
    monkeypatch.setattr(generator, "_generate_offline_tts", working_offline)

    result = generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert result["engine"] == "offline"
    assert output_path.exists()
    assert output_path.read_bytes() == b"offline mp3 bytes"


def test_generate_voiceover_all_engines_fail_raises_last_error(
    generator, tmp_path, monkeypatch
):
    output_path = tmp_path / "voiceover.mp3"

    def failing_writer(text, path):
        path.write_bytes(b"")
        raise RuntimeError("engine down")

    monkeypatch.setattr(generator, "_generate_edge_tts", failing_writer)
    monkeypatch.setattr(generator, "_generate_gtts", failing_writer)
    monkeypatch.setattr(generator, "_generate_offline_tts", failing_writer)

    with pytest.raises(RuntimeError):
        generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert not output_path.exists()


def test_generate_offline_tts_renders_and_converts(generator, tmp_path, monkeypatch):
    output_path = tmp_path / "voiceover.mp3"

    class FakePyttsxEngine:
        def setProperty(self, key, value):
            assert key == "rate"

        def runAndWait(self):
            pass

        def stop(self):
            pass

    # Simulate a macOS backend that appends .aiff to the requested name
    def fake_init():
        engine = FakePyttsxEngine()

        def save_to_file(text, path):
            with open(str(path) + ".aiff", "wb") as fh:
                fh.write(b"fake aiff bytes")

        engine.save_to_file = save_to_file
        return engine

    fake_pyttsx3 = types.SimpleNamespace(init=fake_init)

    def fake_run(command, check=None, capture_output=None, text=None):
        # ffmpeg invoked as: ffmpeg -y -i <render> -codec:a libmp3lame <out>
        out_path = command[-1]
        assert out_path.endswith("voiceover.mp3")
        with open(out_path, "wb") as fh:
            fh.write(b"fake mp3 bytes")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(voiceover_module.subprocess, "run", fake_run)
    monkeypatch.setattr(voiceover_module, "pyttsx3", fake_pyttsx3)
    monkeypatch.setattr(shutil, "which", lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None)

    generator._generate_offline_tts("Hello offline.", output_path)

    assert output_path.read_bytes() == b"fake mp3 bytes"


def test_generate_offline_tts_raises_when_backend_writes_nothing(
    generator, tmp_path, monkeypatch
):
    output_path = tmp_path / "voiceover.mp3"

    class FakePyttsxEngine:
        def setProperty(self, key, value):
            pass

        def save_to_file(self, text, path):
            pass  # write nothing — broken backend

        def runAndWait(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(
        voiceover_module, "pyttsx3", types.SimpleNamespace(init=lambda: FakePyttsxEngine())
    )

    with pytest.raises(RuntimeError):
        generator._generate_offline_tts("Hello offline.", output_path)


def test_failed_run_keeps_the_previous_voiceover(generator, tmp_path, monkeypatch):
    output_path = tmp_path / "voiceover.mp3"
    output_path.write_bytes(b"earlier good take")

    def fail_halfway(text, path):
        path.write_bytes(b"half an mp3")
        raise RuntimeError("connection lost")

    monkeypatch.setattr(generator, "_generate_edge_tts", fail_halfway)
    monkeypatch.setattr(generator, "_generate_gtts", fail_halfway)
    monkeypatch.setattr(generator, "_generate_offline_tts", fail_halfway)

    with pytest.raises(RuntimeError):
        generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert output_path.read_bytes() == b"earlier good take"
    assert [p.name for p in tmp_path.glob("voiceover.mp3*")] == ["voiceover.mp3"]


def test_voiceover_appears_only_once_complete(generator, tmp_path, monkeypatch):
    output_path = tmp_path / "voiceover.mp3"
    visible_while_writing = []

    def slow_engine(text, path):
        path.write_bytes(b"first half ")
        visible_while_writing.append(output_path.exists())
        with open(path, "ab") as fh:
            fh.write(b"second half")

    monkeypatch.setattr(generator, "_generate_edge_tts", slow_engine)

    generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert visible_while_writing == [False]
    assert output_path.read_bytes() == b"first half second half"
    assert not (tmp_path / "voiceover.mp3.part").exists()


def test_partial_file_from_a_killed_run_is_not_published(generator, tmp_path, monkeypatch):
    (tmp_path / "voiceover.mp3.part").write_bytes(b"left by a killed run")

    def write_nothing(text, path):
        pass

    monkeypatch.setattr(generator, "_generate_edge_tts", write_nothing)
    monkeypatch.setattr(generator, "_generate_gtts", write_nothing)
    monkeypatch.setattr(generator, "_generate_offline_tts", write_nothing)

    with pytest.raises(RuntimeError):
        generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert not (tmp_path / "voiceover.mp3").exists()


def test_offline_conversion_names_the_mp3_format(generator, tmp_path, monkeypatch):
    """ffmpeg cannot infer MP3 from the .part suffix, so it must be told."""

    def fake_ffmpeg(command, check=None, capture_output=None, text=None):
        assert command[command.index("-f") + 1] == "mp3"
        with open(command[-1], "wb") as fh:
            fh.write(b"fake mp3 bytes")

    def fake_render(text, render_path):
        render_path.write_bytes(b"fake render")

    generator.engine = "offline"
    monkeypatch.setattr(voiceover_module, "pyttsx3", types.SimpleNamespace())
    monkeypatch.setattr(generator, "_run_offline_engine", fake_render)
    monkeypatch.setattr(shutil, "which", lambda name: "/fake/ffmpeg")
    monkeypatch.setattr(voiceover_module.subprocess, "run", fake_ffmpeg)

    result = generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert result["engine"] == "offline"


class FakeEdgeService:
    """Stands in for edge_tts.Communicate: raises each queued error, then succeeds."""

    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = 0

    def __call__(self, text, voice, **options):
        # edge-tts has its own narrower retry; two nested loops would multiply.
        assert options["max_retries"] == 0
        assert options["boundary"] == "WordBoundary"
        self.calls += 1
        return self

    async def stream(self):
        # offset and duration are in the service's 100-nanosecond ticks.
        yield {"type": "WordBoundary", "offset": 1_000_000, "duration": 4_000_000, "text": "Hello"}
        yield {"type": "audio", "data": b"complete "}
        if self.errors:
            raise self.errors.pop(0)
        yield {"type": "WordBoundary", "offset": 6_000_000, "duration": 5_000_000, "text": "world"}
        yield {"type": "audio", "data": b"mp3"}


@pytest.fixture
def delays(monkeypatch):
    recorded = []
    monkeypatch.setattr(voiceover_module.time, "sleep", recorded.append)
    return recorded


@pytest.mark.parametrize(
    "error",
    [
        aiohttp.ClientConnectionError("network down"),
        asyncio.TimeoutError(),
        edge_exceptions.WebSocketError("socket error"),
        edge_exceptions.IncompleteAudio("closed early"),
        edge_exceptions.ConnectionClosedBeforeAudio("rate limited"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_edge_tts_retries_transient_errors_with_backoff(
    generator, tmp_path, monkeypatch, delays, error
):
    service = FakeEdgeService([error, error])
    monkeypatch.setattr(voiceover_module.edge_tts, "Communicate", service)

    result = generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert result["engine"] == "edge-tts"
    assert (tmp_path / "voiceover.mp3").read_bytes() == b"complete mp3"
    assert service.calls == 3
    assert delays == [1, 2]


def test_edge_tts_falls_back_after_the_last_attempt(generator, tmp_path, monkeypatch, delays):
    service = FakeEdgeService([aiohttp.ClientConnectionError("network down")] * 3)
    monkeypatch.setattr(voiceover_module.edge_tts, "Communicate", service)
    monkeypatch.setattr(
        generator, "_generate_gtts", lambda text, path: path.write_bytes(b"gtts mp3")
    )

    result = generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert service.calls == 3
    assert result["engine"] == "gtts"
    metadata = json.loads((tmp_path / "voiceover_metadata.json").read_text(encoding="utf-8"))
    assert metadata["engine"] == "gtts"


@pytest.mark.parametrize(
    "error",
    [ValueError("Invalid voice"), edge_exceptions.NoAudioReceived("unspeakable text")],
    ids=lambda error: type(error).__name__,
)
def test_edge_tts_does_not_retry_errors_a_retry_cannot_fix(
    generator, tmp_path, monkeypatch, delays, error
):
    service = FakeEdgeService([error])
    monkeypatch.setattr(voiceover_module.edge_tts, "Communicate", service)
    monkeypatch.setattr(
        generator, "_generate_gtts", lambda text, path: path.write_bytes(b"gtts mp3")
    )

    result = generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert service.calls == 1
    assert delays == []
    assert result["engine"] == "gtts"


HELLO_WORLD_SRT = """1
00:00:00,100 --> 00:00:00,500
Hello

2
00:00:00,600 --> 00:00:01,100
world

"""


def test_edge_tts_writes_word_timed_subtitles(generator, tmp_path, monkeypatch, delays):
    # The dropped first attempt must not leave its words in the subtitles.
    service = FakeEdgeService([aiohttp.ClientConnectionError("network down")])
    monkeypatch.setattr(voiceover_module.edge_tts, "Communicate", service)

    result = generator.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    subtitle_path = tmp_path / "voiceover.srt"
    assert result["subtitle_file"] == str(subtitle_path)
    assert subtitle_path.read_text(encoding="utf-8") == HELLO_WORLD_SRT


def test_other_engines_leave_no_subtitles_from_an_earlier_run(generator, tmp_path, monkeypatch):
    (tmp_path / "voiceover.srt").write_text(HELLO_WORLD_SRT, encoding="utf-8")
    generator.engine = "gtts"
    monkeypatch.setattr(
        generator, "_generate_gtts", lambda text, path: path.write_bytes(b"gtts mp3")
    )

    result = generator.generate_voiceover({"full_script": "Goodbye."}, tmp_path)

    assert result["subtitle_file"] is None
    assert not (tmp_path / "voiceover.srt").exists()


def test_pipeline_reports_the_subtitle_file(generator, tmp_path, monkeypatch):
    monkeypatch.setattr(voiceover_module.edge_tts, "Communicate", FakeEdgeService([]))
    pipeline = AudioPipeline(str(generator.config.config_path))

    result = pipeline.generate_audio("Hello world.", output_id="captions")

    assert result["subtitle_file"] == str(tmp_path / "output" / "captions" / "voiceover.srt")


class FakeKokoro:
    """Stands in for kokoro_onnx.Kokoro, returning two float samples."""

    requests = []

    def __init__(self, model_path, voices_path):
        pass

    def create(self, text, voice, speed, lang):
        self.requests.append((text, voice, speed, lang))
        return array.array("f", [0.0, 0.5]), 24000


@pytest.fixture
def kokoro(generator, tmp_path, monkeypatch):
    """A generator with Kokoro installed and set as the engine, and ffmpeg faked."""

    def fake_ffmpeg(command, check=None, capture_output=None, text=None):
        source = command.index("-i")
        assert command[2:source] == ["-f", "f32le", "-ar", "24000", "-ac", "1"]
        with open(command[source + 1], "rb") as render, open(command[-1], "wb") as out:
            out.write(b"mp3 of " + render.read())

    generator.engine = "kokoro"
    generator.kokoro_model_path = tmp_path / "kokoro.onnx"
    generator.kokoro_voices_path = tmp_path / "voices.bin"
    generator.kokoro_model_path.write_bytes(b"model")
    generator.kokoro_voices_path.write_bytes(b"voices")
    monkeypatch.setattr(FakeKokoro, "requests", [])
    monkeypatch.setattr(voiceover_module, "Kokoro", FakeKokoro)
    monkeypatch.setattr(voiceover_module, "pyttsx3", None)
    monkeypatch.setattr(voiceover_module.subprocess, "run", fake_ffmpeg)
    monkeypatch.setattr(shutil, "which", lambda name: "/fake/ffmpeg")
    return generator


def test_kokoro_generates_audio_offline(kokoro, tmp_path):
    kokoro.kokoro_voice = "bf_emma"
    kokoro.speaking_rate = 1.2

    result = kokoro.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert FakeKokoro.requests == [("Hello world.", "bf_emma", 1.2, "en-gb")]
    samples = array.array("f", [0.0, 0.5]).tobytes()
    assert (tmp_path / "voiceover.mp3").read_bytes() == b"mp3 of " + samples
    assert result["engine"] == "kokoro"
    assert result["voice"] == "bf_emma"


def test_kokoro_is_tried_after_the_online_engines(kokoro, tmp_path):
    # The no_tts_service fixture makes both online engines fail.
    kokoro.engine = "edge-tts"

    result = kokoro.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert result["engine"] == "kokoro"


@pytest.mark.parametrize("missing", ["kokoro_model_path", "kokoro_voices_path"])
def test_kokoro_without_its_model_files_falls_back(kokoro, tmp_path, monkeypatch, missing):
    getattr(kokoro, missing).unlink()
    monkeypatch.setattr(
        kokoro, "_generate_edge_tts", lambda text, path: path.write_bytes(b"edge") and ""
    )

    result = kokoro.generate_voiceover({"full_script": "Hello world."}, tmp_path)

    assert result["engine"] == "edge-tts"
    assert FakeKokoro.requests == []


@pytest.mark.parametrize("voice", ["jf_alpha", "zf_xiaobei", ""])
def test_kokoro_rejects_voices_it_cannot_pronounce(kokoro, tmp_path, monkeypatch, voice):
    kokoro.kokoro_voice = voice
    monkeypatch.setattr(voiceover_module, "edge_tts", None)
    monkeypatch.setattr(voiceover_module, "gTTS", None)

    with pytest.raises(ValueError, match="Unsupported Kokoro voice"):
        kokoro.generate_voiceover({"full_script": "Hello world."}, tmp_path)
