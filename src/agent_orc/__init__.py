"""Agent-Orc."""

from importlib.metadata import version

# The one source is [project].version in pyproject.toml; the installed package carries it.
__version__ = version("agent-orc")
