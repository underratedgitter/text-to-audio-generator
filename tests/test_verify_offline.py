import logging
import runpy
import sys
from pathlib import Path

import pytest

import utils
import voiceover

SCRIPT = Path(__file__).resolve().parent.parent / "verify_offline.py"


def test_verify_offline_uses_the_system_synthesizer_when_kokoro_is_installed(
    tmp_path, monkeypatch
):
    model_file = tmp_path / "model"
    model_file.write_bytes(b"model")
    engines = []

    def speak_with(engine):
        def speak(self, text, output_path):
            engines.append(engine)
            output_path.write_bytes(b"audio")

        return speak

    monkeypatch.setattr(utils.Logger, "setup", lambda name, config: logging.getLogger(name))
    monkeypatch.setattr(voiceover, "resolve_project_path", lambda path: model_file)
    monkeypatch.setattr(
        utils.FileManager, "create_video_directory", lambda self, output_id: tmp_path
    )
    monkeypatch.setattr(voiceover.VoiceoverGenerator, "_generate_kokoro_tts", speak_with("kokoro"))
    monkeypatch.setattr(voiceover.VoiceoverGenerator, "_generate_offline_tts", speak_with("offline"))
    # The script overwrites these; setting them here makes monkeypatch restore them.
    monkeypatch.setattr(voiceover, "edge_tts", None)
    monkeypatch.setattr(voiceover, "gTTS", None)
    monkeypatch.setattr(voiceover, "Kokoro", object())
    monkeypatch.setattr(voiceover, "pyttsx3", object())
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))

    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(SCRIPT))

    assert exit_info.value.code == 0
    assert engines == ["offline"]
