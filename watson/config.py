"""Runtime configuration: spec defaults, optionally overridden by a TOML file."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, replace


@dataclass(frozen=True)
class Config:
    input_device: str | None = None  # None = system default
    output_device: str | None = None
    echo_cancel: bool = True  # do not hear our own speaker: without it the assistant cannot be interrupted
    wake_word: str = "ватсон"  # also the assistant's name
    # which signals to play: wake (heard the name), accepted (got the phrase), tick (still working),
    # notify (an event from outside), error
    beeps: list[str] = field(default_factory=lambda: ["wake", "accepted", "tick", "notify", "error"])
    silence_end_s: float = 1.0
    max_utterance_s: float = 30.0
    no_speech_timeout_s: float = 5.0
    thinking_tick_after_s: float = 4.0
    follow_up_s: float = 8.0
    follow_up_always: bool = False
    confirm_timeout_s: float = 20.0
    stt_model: str = "large-v3-turbo"
    tts_engine: str = "silero"
    tts_model: str = "v5_6_ru"
    tts_voice: str = "aidar"
    tts_rate: str = "110%"  # x-slow | slow | medium | fast | x-fast | percent
    tts_preset: str = "warm"  # post-processing, see watson/voice_fx.py: plain | warm
    tts_accentor: bool = True  # run silero-stress (stress + homographs) before synthesis
    tts_pitch: str = "low"  # x-low | low | medium | high | x-high
    models_linger_s: float = 600.0  # how long the loaded models wait for the assistant to come back before leaving
    max_spoken_chars: int = 600
    brain_cwd: str = "~"  # where the brain (Claude Code) runs: its CLAUDE.md, memory and MCP come from here
    brain_model: str = ""  # "" = the default model of the user's Claude Code
    brain_effort: str = ""  # "" = default; "low" answers faster
    # The conversation is compacted by Claude Code itself; these keep it small enough for quick spoken answers.
    compact_window: int = 300_000  # compacted at the latest as it nears this many tokens (0: Claude Code's own)
    idle_compact_tokens: int = 120_000  # compacted during a pause from this size up (0: Claude Code's own, 200k)
    auto_reload: bool = True  # pick up edited code, prompt and page by itself (restarting itself when it is idle)
    ui: bool = True  # the screen: sessions, the conversation, confirm buttons
    ui_host: str = "127.0.0.1"  # whoever reaches this address can command the assistant: keep it local
    ui_port: int = 8765
    browser: bool = True  # the assistant's own browser: a separate profile the user signs in to, driven by Playwright
    browser_command: str = "chromium"  # any Chromium-family browser that is not sandboxed away (not a Flatpak)
    browser_profile: str = "~/.local/share/watson/browser"
    browser_port: int = 9333  # the debugging port, on 127.0.0.1 only
    browser_output: str = "~/.cache/watson/browser"  # where page snapshots and screenshots land
    telegram: bool = False  # the user's own Telegram, signed in as the user; sign-in: uv run python -m watson.telegram login
    telegram_home: str = "~/.local/share/watson/telegram"  # api.json and the session, 0600, never in git
    # names under which the screen is reached from outside; "auto" = this machine's name in Tailscale. To reach it
    # there, run once: tailscale serve --bg 8765
    ui_remote_hosts: list[str] = field(default_factory=lambda: ["auto"])
    projects_root: str = "~/developing"  # where the screen looks for projects to open a session in
    terminal: str = "gnome-terminal"
    log_dir: str = "logs"  # relative to the project folder
    # desk titles for project folders: {"folder name or prefix*": "Desk title"}; other folders under projects_root
    # get a desk named after the folder
    projects: dict[str, str] = field(default_factory=dict)
    # sites where clicks and typing in the assistant's browser are not asked (money, deleting, logging out still are)
    browser_trusted_hosts: list[str] = field(default_factory=list)
    # extra words Whisper should expect: your project names, product names, jargon
    stt_terms: list[str] = field(default_factory=list)


def load_config(path: str | None = None) -> Config:
    cfg = Config()
    if path is None:
        return cfg
    with open(path, "rb") as f:
        data = tomllib.load(f)
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"unknown config key(s): {', '.join(unknown)}")
    return replace(cfg, **data)
