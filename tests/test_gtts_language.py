"""gTTS speaks the language of the configured voice."""

import pytest

import voiceover as voiceover_module
from utils import Config
from voiceover import VoiceoverGenerator


class FakeGTTS:
    def __init__(self, text, lang, slow):
        self.lang = lang

    def save(self, path):
        with open(path, "wb") as fh:
            fh.write(self.lang.encode())


@pytest.fixture
def spoken_language(tmp_path, monkeypatch):
    """Generate with gTTS as the only engine and return the language it was given."""
    monkeypatch.setattr(voiceover_module, "edge_tts", None)
    monkeypatch.setattr(voiceover_module, "pyttsx3", None)
    monkeypatch.setattr(voiceover_module, "gTTS", FakeGTTS)

    def generate(voice):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            f"""
tts:
  engine: gtts
  voice: "{voice}"
logging:
  log_file: {tmp_path / 'pipeline.log'}
""",
            encoding="utf-8",
        )
        generator = VoiceoverGenerator(Config(str(config_file)))
        generator.generate_voiceover({"full_script": "Hello."}, tmp_path)
        return (tmp_path / "voiceover.mp3").read_bytes().decode()

    return generate


@pytest.mark.parametrize(
    "voice,expected",
    [
        ("en-US-JennyNeural", "en"),
        ("en-GB-SoniaNeural", "en"),
        ("fr-FR-DeniseNeural", "fr"),
        ("fr-CA-SylvieNeural", "fr-CA"),
        ("pt-BR-FranciscaNeural", "pt"),
        ("pt-PT-RaquelNeural", "pt-PT"),
        ("zh-CN-XiaoxiaoNeural", "zh-CN"),
        ("zh-CN-liaoning-XiaobeiNeural", "zh-CN"),
        ("zh-TW-HsiaoChenNeural", "zh-TW"),
        ("zh-HK-HiuMaanNeural", "yue"),
        ("he-IL-HilaNeural", "iw"),
        ("nb-NO-PernilleNeural", "no"),
        ("fil-PH-BlessicaNeural", "tl"),
        ("jv-ID-SitiNeural", "jw"),
        ("Microsoft Server Speech Text to Speech Voice (de-DE, KatjaNeural)", "de"),
    ],
)
def test_gtts_uses_the_language_of_the_voice(spoken_language, voice, expected):
    assert spoken_language(voice) == expected


@pytest.mark.parametrize("voice", ["ga-IE-OrlaNeural", "iu-Latn-CA-SiqiniqNeural", "Jenny", ""])
def test_gtts_refuses_a_voice_whose_language_it_cannot_speak(spoken_language, tmp_path, voice):
    with pytest.raises(ValueError, match="gTTS"):
        spoken_language(voice)

    assert not (tmp_path / "voiceover.mp3").exists()
