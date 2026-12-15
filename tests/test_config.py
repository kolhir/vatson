import pytest

from watson.config import Config, load_config


def test_defaults_match_spec():
    cfg = load_config()
    assert cfg == Config(
        input_device=None,
        output_device=None,
        wake_word="ватсон",
        silence_end_s=1.0,
        max_utterance_s=30.0,
        no_speech_timeout_s=5.0,
        thinking_tick_after_s=4.0,
        follow_up_s=8.0,
        follow_up_always=False,
        confirm_timeout_s=20.0,
        stt_model="large-v3-turbo",
        tts_engine="silero",
        tts_model="v5_6_ru",
        tts_voice="aidar",
        tts_rate="110%",
        tts_pitch="low",
        tts_accentor=True,
        tts_preset="warm",
        max_spoken_chars=600,
        brain_cwd="~",
        brain_model="",
        brain_effort="",
        log_dir="logs",
    )


def test_file_overrides(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("follow_up_s = 5.5\nfollow_up_always = true\n", encoding="utf-8")
    cfg = load_config(str(p))
    assert cfg.follow_up_s == 5.5
    assert cfg.follow_up_always is True
    assert cfg.silence_end_s == 1.0
    assert cfg.stt_model == "large-v3-turbo"


def test_unknown_key_raises(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("folow_up_s = 5.5\n")
    with pytest.raises(ValueError, match="folow_up_s"):
        load_config(str(p))
