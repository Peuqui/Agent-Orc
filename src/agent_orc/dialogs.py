"""Dialogs in an agent's terminal that wait for a key: a question, a menu, an offer.

Claude Code tells of only some of them through hooks, and every version brings new ones. All of
them name their keys in a line at their foot ("enter to confirm · esc to cancel", "· esc to
close"), so that line tells them apart from the input field, whatever they ask (seen with Claude
Code 2.1.352).
"""

import re

# A line across the screen: the top of a dialog, or the frame of the input field below it.
RULE_LINE = re.compile(r"^\s*─{10,}\s*$")
# How much of a dialog the web app shows at most.
MAX_DIALOG_LINES = 30


def _ends_block(lines: list[str], index: int) -> bool:
    """Whether nothing but blank lines follows up to a rule or the end of the screen."""
    for line in lines[index + 1 :]:
        if line.strip():
            return RULE_LINE.match(line) is not None
    return True


def _is_text(line: str) -> bool:
    return bool(line.strip()) and RULE_LINE.match(line) is None


def dialog_on_screen(screen: str, footer: re.Pattern[str]) -> str | None:
    """The dialog the screen shows, or None. `footer` matches the key hints of a dialog; on a
    narrow terminal they wrap, so the whole paragraph they end is matched."""
    lines = [line.rstrip() for line in screen.splitlines()]
    for end in range(len(lines) - 1, -1, -1):
        if not _is_text(lines[end]) or not _ends_block(lines, end):
            continue
        start = end
        while start > 0 and _is_text(lines[start - 1]):
            start -= 1
        if footer.search(" ".join(line.strip() for line in lines[start : end + 1])) is None:
            continue
        while start > 0 and RULE_LINE.match(lines[start - 1]) is None:
            start -= 1
        return "\n".join(lines[start : end + 1][-MAX_DIALOG_LINES:]).strip("\n")
    return None
