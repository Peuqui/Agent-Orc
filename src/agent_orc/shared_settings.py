"""The settings that are the same on every device, kept on the server. Everything that depends on
the device itself (the sizes of the fonts, the scrolling, the dictation, the voices of the browser,
the columns of a workspace) stays in the browser, see frontend/src/composables/useSettings.ts. The
defaults of these settings are here and nowhere else: a page shows what the server sends."""

from typing import Any

from pydantic import BaseModel, Field, ValidationError


class SharedSettingsInvalidError(ValueError):
    """A change of the shared settings that cannot be kept (unknown, or out of range)."""


class SharedSettings(BaseModel):
    # Speed and pitch of what is read aloud, as overrides: with nothing set the TTS service's own
    # values apply (per engine and voice) and the browser's voices speak at 1 (unchanged).
    speech_rate: float | None = Field(default=None, gt=0, le=4)
    speech_pitch: float | None = Field(default=None, gt=0, le=4)
    # The agent's name is said before its answer.
    speech_announce_name: bool = True
    # The most characters of an answer that are read aloud without a "listening paragraph".
    speech_max_chars: int = Field(default=900, ge=100, le=100_000)
    # The voice chosen for an output (not the browser's: its voices are the device's own).
    speech_voices: dict[str, str] = Field(default_factory=dict)
    # Keep-warm prompts in a row while an agent rests (keepwarm.py), each worth another hour of its
    # cache; then it is left to go cold. The user's next input starts the count anew.
    keep_warm_max_pings: int = Field(default=4, ge=1, le=48)
    # How long a permission request waits for the user before its agent's switch says yes.
    auto_yes_seconds: int = Field(default=30, ge=0, le=3600)


def changed(current: dict[str, Any], change: dict[str, Any]) -> SharedSettings:
    """The settings after `change` (some of them, by name) is applied to `current` (as stored)."""
    unknown = sorted(set(change) - set(SharedSettings.model_fields))
    if unknown:
        raise SharedSettingsInvalidError(f"unknown settings: {', '.join(unknown)}")
    try:
        return SharedSettings.model_validate({**current, **change})
    except ValidationError as error:
        raise SharedSettingsInvalidError(str(error)) from error
