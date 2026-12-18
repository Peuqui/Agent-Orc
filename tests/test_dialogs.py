"""Dialogs in an agent's terminal, told by the key hints at their foot."""

import pytest

from agent_orc.config import default_config_text, parse_config
from agent_orc.dialogs import dialog_on_screen

RULE = "─" * 53
FOOTER = parse_config(default_config_text()).agents["claude"].dialog_footer
assert FOOTER is not None
INPUT = f"{RULE}\n❯ \n{RULE}\n  ⏵⏵ auto mode on (shift+tab to cycle)"


@pytest.mark.parametrize(
    "dialog",
    [
        # A permission request (Claude Code 2.1.352).
        "Bash command\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n"
        " tab to amend · esc to cancel",
        # Narrow terminal: the hints wrap.
        "  ◐ Medium effort\n  s to use this session only · enter to save · esc\n  to cancel",
        "  Settings\n    Auto-scroll\n\n  ↓ to navigate · ↑ to switch tabs · esc to go back",
        "  Hooks\n  no hooks yet\n  enter to view · esc to close",
    ],
)
def test_a_dialog_is_told_by_its_key_hints(dialog: str) -> None:
    screen = f"● An answer.\n\n{RULE}\n{dialog}\n\n"
    assert FOOTER is not None
    assert dialog_on_screen(screen, FOOTER) == dialog.strip("\n")


def test_a_dialog_above_the_input_field_is_seen() -> None:
    offer = (
        "  Teach auto mode about your environment?\n"
        "  ❯ 1. Yes\n"
        "  enter to confirm · esc to cancel"
    )
    assert FOOTER is not None
    assert dialog_on_screen(f"✻ Done\n{RULE}\n{offer}\n{INPUT}", FOOTER) == offer.strip("\n")


@pytest.mark.parametrize(
    "screen",
    [
        f"● An answer.\n\n✻ Baked for 9s\n{INPUT}",
        # Working: the line below the input field names a key, too.
        f"✻ Reticulating… (27s · esc to interrupt)\n{INPUT} · esc to interrupt",
        # The hints quoted in an answer, which goes on.
        f"● Its foot says · esc to cancel\n  and more text.\n\n✻ Baked for 9s\n{INPUT}",
    ],
)
def test_no_dialog_without_key_hints_at_a_foot(screen: str) -> None:
    assert FOOTER is not None
    assert dialog_on_screen(screen, FOOTER) is None
