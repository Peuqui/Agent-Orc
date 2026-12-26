"""Loading and validating the Agent-Orc configuration file."""

import ipaddress
import os
import re
import string
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, Self, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NAME_PLACEHOLDER = "{name}"
CONVERSATION_PLACEHOLDER = "{conversation}"
# The model chosen at start, for profiles that offer a choice (AgentProfile.models).
MODEL_PLACEHOLDER = "{model}"
# The folder's reasoning effort, in a profile's environment (AgentProfile.env).
EFFORT_PLACEHOLDER = "{effort}"
# The suffix of a further agent in a folder, in a profile's environment (AgentProfile.env).
SUFFIX_PLACEHOLDER = "{suffix}"
# The agent's own settings file (AgentProfile.settings), in its command.
SETTINGS_PLACEHOLDER = "{settings}"
# In the handover prompts: the file the handover goes to, in the agent's folder.
HANDOVER_FILE_PLACEHOLDER = "{file}"
PERCENT = 100
CONFIG_FILE_NAME = "config.yaml"
CREDENTIALS_FILE_NAME = "credentials.json"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ServerConfig(StrictModel):
    """Where the server listens: on a port behind a login (host, port, cookie_secure), or on a
    Unix socket without one (socket). The socket is for a machine that another Agent-Orc
    controls through an SSH tunnel: it is reachable by whoever may enter the socket's folder (the
    folder is the user's alone, see `agent-orc serve`), and SSH is the login."""

    host: str | None = None
    port: int | None = None
    cookie_secure: bool | None = None
    socket: Path | None = None

    @field_validator("socket")
    @classmethod
    def expand_home(cls, value: Path | None) -> Path | None:
        return value.expanduser() if value is not None else None

    @model_validator(mode="after")
    def one_way_to_listen(self) -> Self:
        port_keys = (self.host, self.port, self.cookie_secure)
        if self.socket is not None:
            if any(key is not None for key in port_keys):
                raise ValueError("server: socket excludes host, port and cookie_secure")
        elif any(key is None for key in port_keys):
            raise ValueError("server: give host, port and cookie_secure, or a socket")
        return self


class AuthConfig(StrictModel):
    session_days: int
    max_failed_logins: int
    lockout_minutes: int


class FilesConfig(StrictModel):
    base_dir: Path
    unlock_minutes: int
    max_edit_bytes: int

    @field_validator("base_dir")
    @classmethod
    def expand_home(cls, value: Path) -> Path:
        return value.expanduser()


class TerminalKey(StrictModel):
    label: str
    send: str | None = None
    modifier: Literal["ctrl", "alt"] | None = None
    # A text key (macro): Enter follows the text after the submit delay, as for the input field.
    submit: bool = False
    # What the key does, shown as its tooltip; none: no tooltip.
    title: str | None = None

    @model_validator(mode="after")
    def send_xor_modifier(self) -> Self:
        if (self.send is None) == (self.modifier is None):
            raise ValueError(f"key {self.label!r} needs exactly one of send or modifier")
        if self.submit and self.send is None:
            raise ValueError(f"key {self.label!r} submits, so it needs a text to send")
        return self


class TerminalConfig(StrictModel):
    keys: list[list[TerminalKey]]
    submit_delay_ms: int
    # This long after the Enter the server looks whether the text left the agent's input field; if
    # not, it logs the screen and presses Enter once more, and looks again after the same time.
    submit_check_ms: int = 1000
    # A line typed into an agent that keeps its conversation is looked for in that conversation
    # (every delivery_poll_ms); not there after delivery_check_seconds, the page says the text
    # did not arrive and the server logs what the screen showed. The wait is long because the
    # agent writes the text only after its UserPromptSubmit hooks ran: measured over 690
    # messages the entry stood there after 0.03 s (median) and 1.4 s (99 %), a few only after
    # up to 43 s (hooks such as freeing the graphics cards run first).
    delivery_check_seconds: int = 30
    delivery_poll_ms: int = 1000
    text_history_lines: int
    # A long text goes into the agent in pieces of this many characters, a pause apart: Claude
    # Code takes one big chunk (about 800 characters on) for a paste and wraps it as pasted
    # content, which the agent then may refuse to follow.
    type_chunk_chars: int = 200
    type_chunk_delay_ms: int = 30
    # An agent with an exit command is asked to end by itself first and given this long for it
    # (seconds); what still runs after that is killed.
    exit_wait_seconds: int = 5


class HandoverConfig(StrictModel):
    """When an agent's context is full enough for a handover to a fresh session: just below the
    point where Claude Code compacts it by itself (see handover.py)."""

    # From here on the card advises the handover, and a push message says so once while
    # automatic handovers are off: early enough for the user to ask for it.
    advice_percent: int
    # Where Claude Code compacts the context by itself, in the fill Claude reports (measured on
    # 100 compactions: about 367,000 tokens, 92 % of the 400,000 it works with).
    compact_percent: int
    # The handover is due once less than this share is left before that point (typed into the
    # agent while automatic handovers are on): room for the request, the document and what the
    # agent still does meanwhile.
    reserve_percent: int
    # How long after /clear the new conversation may take to start before the handover to a
    # fresh session is given up (the /clear did not get through).
    resume_wait_seconds: int
    # Typed into the agent to ask for its handover once its context is nearly full.
    prompt: str
    # Typed into the agent when the user asks for a handover before that (the agent's menu).
    early_prompt: str
    # Instead of `prompt`, when handing over to a fresh session (a switch in the settings): the
    # handover goes to {file} (in the agent's folder), then it ends its turn.
    fresh_prompt: str
    # Typed into the new conversation after /clear: read {file} and go on.
    resume_prompt: str

    @model_validator(mode="after")
    def shares_and_reserve_fit(self) -> Self:
        if not 0 < self.compact_percent <= PERCENT or not 0 < self.advice_percent <= PERCENT:
            raise ValueError("handover: advice_percent and compact_percent are shares, 1 to 100")
        if not 0 < self.reserve_percent < self.compact_percent:
            raise ValueError("handover: reserve_percent must be above 0 and below compact_percent")
        if self.resume_wait_seconds <= 0:
            raise ValueError("handover: resume_wait_seconds must be above 0")
        return self


class CacheConfig(StrictModel):
    """How an agent's prompt cache is shown on its card."""

    # This long before the cache expires, its age turns amber: the next message soon reads the
    # whole context in again.
    warning_minutes: int


class KeepWarmConfig(StrictModel):
    """Keeps a resting agent's prompt cache warm by typing a tiny prompt shortly before the cache
    expires (see keepwarm.py). Each answer that reads the cache starts its window anew. How many
    in a row is a setting of the menu (shared_settings.py)."""

    # Typed into the agent; it should answer with next to nothing.
    prompt: str
    # This long before the cache expires, the prompt is typed. It must be shorter than the
    # cache's window, or the agent would be asked again and again.
    lead_minutes: int
    # For a window no longer than lead_minutes: the prompt comes this long before its end instead.
    # Without it such a window gets no prompt (Claude's five-minute cache once the account is over
    # its quota, where prompts every few minutes would only cost); a local model with a short ttl
    # is better asked a little early than unloaded.
    short_lead_minutes: int | None = None


class ApprovalsConfig(StrictModel):
    """Answers to an agent's permission requests from its card (approvals.py)."""

    # Sent to the agent with a denial that says what to do instead; {message}: the user's words.
    instead_prompt: str
    # Shell commands that wait for the user although the agent's switch answers with yes.
    always_ask_commands: list[str]


class LimitResumeConfig(StrictModel):
    """Resuming an agent stopped by its usage limit once the limit is reset (schedule.py)."""

    # Typed into the agent after the reset.
    prompt: str
    # Waited after the announced reset, in case the limit lifts a little later.
    delay_seconds: int


class PushConfig(StrictModel):
    """Notifications on the user's devices when an agent finished or waits (see push.py)."""

    # Contact the push services may write to (VAPID "sub"): a mailto: or https: URL.
    contact: str
    # The push service keeps a message this long for a device it cannot reach, only the newest of
    # each agent (see push.py); most services keep none for longer than four weeks.
    time_to_live_seconds: int
    # A hook waits this long at most for each device, so a slow push service cannot hold up
    # the agent.
    timeout_seconds: float


class DictationConfig(StrictModel):
    """Speech input, transcribed by an STT-Suite service (see dictation.py)."""

    # Without an STT-Suite service the browser's own speech recognition is used, where it has one.
    stt_url: str | None
    language: str
    timeout_seconds: int


class AnnounceConfig(StrictModel):
    """Answers read aloud on an Echo Dot, through AIfred's announce endpoint (see announce.py)."""

    # AIfred's API, e.g. http://127.0.0.1:8002/api
    url: str
    # A file in the config directory holding the bearer token; readable by the user only, so the
    # token is not in this file (it may be shared) and a new one needs no restart.
    token_file: str
    # AIfred refuses a longer text; the answer is cut at a sentence beforehand.
    max_chars: int
    timeout_seconds: int
    # What the speech settings call this output (the device or devices behind it).
    label: str


class TtsSuiteConfig(StrictModel):
    """Answers read aloud by a TTS-Suite service (see speech_service.py)."""

    # The service's address, e.g. http://127.0.0.1:5090
    url: str
    # A file in the config directory holding the bearer token; only needed when the service wants
    # one for speaking (it does when it listens on a network). Readable by the user only.
    token_file: str | None = None
    timeout_seconds: int
    # What the speech settings call this output.
    label: str


# The placeholders each spoken line of VoiceConfig may hold, and the only ones its callers fill:
# {agent} the agent's name, {wake} the wake phrase that came with the request (it is set on the Echo
# only). no_summary_line is spoken after the request, outside it, so it has no {wake}; typed_prefix
# is typed, not spoken, and names the Echo's {room}.
VOICE_LINE_PLACEHOLDERS: dict[str, frozenset[str]] = {
    "ask_line": frozenset({"agent", "wake"}),
    "sent_line": frozenset({"agent", "wake"}),
    "sent_busy_line": frozenset({"agent", "wake"}),
    "discarded_line": frozenset({"agent", "wake"}),
    "which_agent_line": frozenset({"agent", "wake"}),
    "no_agent_line": frozenset({"agent", "wake"}),
    "no_summary_line": frozenset({"agent"}),
    "typed_prefix": frozenset({"room"}),
}


def _placeholders(text: str) -> set[str]:
    return {field for _, field, _, _ in string.Formatter().parse(text) if field is not None}


class VoiceConfig(StrictModel):
    """Speaking to an agent on the Echo Dot: what AIfred hands over after the wake word (see
    voice.py). The spoken lines are here, not in the code."""

    # A file in the config directory holding the bearer token AIfred sends; readable by the user
    # only.
    token_file: str
    # With no agent named, the text goes to the one that answered last, if within this.
    window_minutes: int
    # A question nobody answers is forgotten after this.
    confirm_minutes: int
    # The answer to a spoken request is waited for this long; a request the agent has not taken in
    # by then is forgotten (e.g. typed into a dialog, or the conversation was cleared), so it is
    # neither kept for good nor answered when the same words come again much later.
    reply_wait_minutes: int = 24 * 60
    # Of what was said, this many of the newest requests stay (with their recordings). A stopped
    # agent's recordings go with it; the lines stay, to measure the recognition by.
    keep_entries: int
    # Recordings older than this many days go; the lines stay.
    recording_days: int
    # How well a spoken name must match an agent's folder name (0 to 1).
    name_similarity: float
    # From this match on (0 to 1) a named agent gets the text without the question back: asking only
    # checks whom it is for, and a name heard this well needs no check. None: always ask.
    send_without_asking_from: float | None = None
    yes_words: list[str]
    no_words: list[str]
    # Drops what was said instead of asking for another agent.
    cancel_words: list[str]
    # Spoken to the room; their placeholders are in VOICE_LINE_PLACEHOLDERS.
    ask_line: str
    sent_line: str
    # Said instead when the agent is still at work: what was said waits in its input.
    sent_busy_line: str
    discarded_line: str
    which_agent_line: str
    # Nobody was named and no agent answered within the window.
    no_agent_line: str
    # Spoken when an agent that was spoken to has finished without a paragraph for listening.
    no_summary_line: str
    # Put in front of what is typed into the agent, so it knows the text was spoken on an Echo and
    # comes through the speech recognition (misheard words; the answer is listened to).
    typed_prefix: str

    @model_validator(mode="after")
    def known_placeholders(self) -> Self:
        """A placeholder no caller fills would fail only once the line is spoken."""
        for line, allowed in VOICE_LINE_PLACEHOLDERS.items():
            try:
                used = _placeholders(getattr(self, line))
            except ValueError as error:
                raise ValueError(f"voice.{line}: {error}") from error
            unknown = sorted(used - allowed)
            if unknown:
                raise ValueError(
                    f"voice.{line}: unknown placeholder {{{unknown[0]}}}"
                    f" (allowed: {', '.join(sorted(allowed))})"
                )
        return self


class PeersConfig(StrictModel):
    """Reading along in AI-Connect and writing to its agents as the user, through its program for
    JSON lines (see peers.py)."""

    # Starts that program; "observe" or "send" and their arguments follow.
    command: list[str]
    # Where the command runs (AI-Connect's folder).
    directory: Path
    # Messages of this many past hours are shown when the page opens, at most `limit` of them.
    hours: float
    limit: int
    # The agents see what is written here as coming from User:<user_name>.
    user_name: str

    @field_validator("directory")
    @classmethod
    def expand_home(cls, value: Path) -> Path:
        return value.expanduser()


HOST_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


MAC_PATTERN = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")


class WakeConfig(StrictModel):
    """Where the Wake-on-LAN packet that switches a machine on goes (see wake.py)."""

    # The network card's address, six hex pairs separated by colons.
    mac: str
    # The broadcast address of the machine's network, an IPv4 address (e.g. 192.168.0.255).
    broadcast: str
    port: int = Field(default=9, ge=1, le=65535)

    @field_validator("mac")
    @classmethod
    def mac_is_well_formed(cls, value: str) -> str:
        if not MAC_PATTERN.fullmatch(value):
            raise ValueError(f"{value!r} is not a MAC address like aa:bb:cc:dd:ee:ff")
        return value

    @field_validator("broadcast")
    @classmethod
    def broadcast_is_ipv4(cls, value: str) -> str:
        try:
            ipaddress.IPv4Address(value)
        except ValueError as error:
            raise ValueError(f"{value!r} is not an IPv4 address: {error}") from error
        return value


class HostConfig(StrictModel):
    """Another machine whose Agent-Orc this one reaches through an SSH tunnel (see hosts.py)."""

    # The ways to the machine, each the arguments of ssh (its options and the destination), e.g.
    # [["-p", "2222", "mp@10.0.0.2"], ["-p", "2222", "mp@192.168.0.20"]]: the tunnel takes the
    # first that answers (a direct cable before the home network). ssh must log in without
    # asking (a key).
    ssh: list[list[str]] = Field(min_length=1)
    # That Agent-Orc's socket on the machine (its server.socket), spelled out: ssh does not
    # expand "~".
    socket: str
    # Without it the machine cannot be woken from here.
    wake: WakeConfig | None = None


class PowerConfig(StrictModel):
    """What this machine lets another Agent-Orc do to it: put it to sleep, switch it off."""

    suspend: bool = False
    poweroff: bool = False


class TmuxConfig(StrictModel):
    socket_name: str


class LiveEffortConfig(StrictModel):
    """How a running agent switches its reasoning in place, without a restart."""

    # Typed into the agent; {level} becomes the effort level.
    command: str
    # Typed when ultracode changes; {state} becomes "on" or "off".
    ultracode_command: str
    # A file the agent rewrites when its effort is set this way (Claude: the user's own
    # settings); Agent-Orc puts it back as it was, so nothing changes outside the session.
    protected_file: str


class LiveModelConfig(StrictModel):
    """How a running agent switches its model in place, without a restart."""

    # Typed into the agent; {model} becomes the chosen model.
    command: str
    # Text on the agent's screen that asks to confirm the switch (Claude: a warning that the
    # conversation is cached for the current model, once it has some content); Enter answers
    # it with its default, the switch. Without it nothing is confirmed.
    confirm: str | None = None
    # A file the agent rewrites when its model is set this way (Claude: the user's own settings,
    # which then name the model as default for new sessions); Agent-Orc puts it back as it was.
    protected_file: str


class EffortConfig(StrictModel):
    """Reasoning effort the user may pick, and the one an agent has until the user picks."""

    levels: list[str]
    # The level of an agent without one of its own.
    default: str
    # The agent also offers ultracode (workflow orchestration), switched on next to the effort.
    ultracode: bool = False
    # Without it, a running agent is restarted (resumed) to take a new reasoning.
    live: LiveEffortConfig | None = None
    # For profiles with a choice of models: prints the levels the chosen model ({model}) takes,
    # space-separated; nothing means the model gets no level at all (no slider).
    levels_command: list[str] | None = None

    @model_validator(mode="after")
    def default_is_offered(self) -> "EffortConfig":
        if self.default not in self.levels:
            raise ValueError(f"effort default {self.default!r} is not one of {self.levels}")
        return self


class PermissionConfig(StrictModel):
    """Permission modes a session may start in, and the one it starts in until the user picks."""

    modes: list[str]
    default: str

    @model_validator(mode="after")
    def default_is_offered(self) -> "PermissionConfig":
        if self.default not in self.modes:
            raise ValueError(f"permission default {self.default!r} is not one of {self.modes}")
        return self


class ConversationsConfig(StrictModel):
    """Earlier conversations in a folder that can be resumed one by one."""

    # Where they are listed from (see history.py).
    source: Literal["claude"]
    # Command resuming one of them; contains the placeholder {conversation}.
    resume: list[str]


class AgentProfile(StrictModel):
    label: str
    start: list[str]
    resume: list[str]
    conversations: ConversationsConfig | None = None
    effort: EffortConfig | None = None
    permission: PermissionConfig | None = None
    # Mark the folder as trusted before starting, so the agent does not stop at a prompt.
    trust: Literal["claude"] | None = None
    # Where the account's usage limits come from (see context.QUOTA_SOURCES).
    quota: Literal["claude"] | None = None
    # Keeping the prompt cache warm of agents that rest; without it the profile has no such thing
    # (the cache of other services than Anthropic's lives by other rules).
    keep_warm: KeepWarmConfig | None = None
    # For profiles with a choice of models: prints how many seconds the model server keeps the
    # chosen model ({model}) loaded without a request; nothing means for good. That is the window
    # of keep_warm where the transcript tells of no prompt cache (a local model).
    model_ttl_command: list[str] | None = None
    # A plain terminal, no agent: it may run in a folder next to that folder's agent.
    terminal: bool = False
    # What the agent shows in the line above its input field while it works (Claude Code: its
    # spinner, "* Marinating… (27s"). An agent counted as working that shows it no more rests
    # again: an answer stopped before it began runs no hook and leaves nothing in the transcript.
    working_line: re.Pattern[str] | None = None
    # What the agent shows below its input field while it works on its answer (Claude Code: "esc to
    # interrupt" in its mode line). Claude shows no spinner while it writes a long text, so this
    # tells then; a subagent in the background does not make it appear.
    working_footer: re.Pattern[str] | None = None
    # What the agent shows instead of its spinner while its screen is scrolled back (Claude: "1 new
    # message (ctrl+End) ↓"): such a screen says nothing about its work.
    scrolled_line: re.Pattern[str] | None = None
    # What the agent shows below its input field for each subagent or workflow still running (Claude
    # Code: "◯ general-purpose  Agent 1  13s · ↓ 11.5k tokens", the selected one led by "❯ "). Such
    # work goes on after the agent's answer ended and runs no hook of the agent's when it is
    # stopped, so the screen is what tells; the card then shows the agent as working on.
    subagents_line: re.Pattern[str] | None = None
    # The key hints at the foot of a dialog that waits in the terminal (see dialogs.py): nothing
    # is typed into one, and the web app shows it with keys to answer it.
    dialog_footer: re.Pattern[str] | None = None
    # Prints the models to choose from at start, one per line; the choice fills {model}. A tab
    # may follow the name, then a note shown beside it; the note `free_until=<YYYY-MM-DD>` is the
    # last day the model is free, which the interface words in its own language.
    models: list[str] | None = None
    # Without it, a running agent is restarted (resumed) to take another model.
    model_live: LiveModelConfig | None = None
    # Typed into an idle agent to empty its context, without a restart (Claude: /clear).
    clear_command: str | None = None
    # Typed into an idle agent to shrink its context to a summary (Claude: /compact).
    compact_command: str | None = None
    # Typed into a running agent to end it by itself before it is stopped or restarted (Claude:
    # /exit): only then does Claude Code close its Remote Control session in the Claude app, a
    # killed one stays there as an offline entry until it is archived by hand.
    exit_command: str | None = None
    # Keys (tmux names) that empty the input field (Claude: Esc twice). A request stopped before
    # its answer began is put back into that field by Claude, where the next text typed would be
    # appended to it: with these keys set, it is moved to Agent-Orc's message field.
    clear_input_keys: list[str] | None = None
    # Environment of the agent; {effort} is its level, {suffix} that of a further agent in the
    # folder (an entry is left out when its placeholder has no value).
    env: dict[str, str] = {}
    # Claude's settings (status line, hooks) for the agent's own settings file, which also carries
    # its effort, ultracode and permission mode (see effort.py); its path fills {settings}.
    settings: dict[str, Any] | None = None
    # Shown in the start dialog when this profile is chosen (e.g. what to stop first).
    hint: str | None = None

    @model_validator(mode="after")
    def choices_reach_the_agent(self) -> Self:
        if (self.effort is not None or self.permission is not None) and self.settings is None:
            raise ValueError("effort and permission reach the agent only through its settings")
        return self


# Claude Code's levels of effort, from the lowest; a model takes only some of them.
Level = Literal["low", "medium", "high", "xhigh", "max"]
LEVELS: tuple[str, ...] = get_args(Level)
# The two variables Claude Code reads a key from.
KeyVariable = Literal["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"]
KEY_VARIABLES: tuple[str, ...] = get_args(KeyVariable)


class BackendModelConfig(StrictModel):
    """What is known about a model that a backend offers."""

    # The levels the model takes, from the lowest up; without them no level is passed on and the
    # model's own default holds.
    levels: list[Level] | None = None
    # The last day its quota is free. Afterwards it is not offered, as it would be billed.
    free_until: date | None = None

    @field_validator("levels")
    @classmethod
    def levels_rise(cls, levels: list[Level] | None) -> list[Level] | None:
        if levels is not None and levels != sorted(set(levels), key=LEVELS.index):
            raise ValueError(f"levels go from the lowest up, each once ({', '.join(LEVELS)})")
        return levels


class GpuOrcConfig(StrictModel):
    """GPU-Orc (github.com/Peuqui/GPU-Orc) on the machine of a backend's models. It runs beside the
    model server, so its address is the backend's own with this port."""

    port: int
    # Which of its model servers serves the backend; needed only when it knows more than one.
    model_server: str | None = None
    # From another machine GPU-Orc takes requests only with its token (a file readable for you
    # alone); on the same machine it needs none.
    token_file: Path | None = None


class CatalogSource(StrictModel):
    """Where a backend's models and levels come from when its llama-swap is on another machine:
    that machine's name (its host name) and its backend of these models."""

    machine: str
    backend: str


class BackendConfig(StrictModel):
    """A service that Claude Code can run on instead of Anthropic's: models on a local server
    (llama-swap, vLLM) or in a cloud (Qwen on DashScope). Used by `agent-orc backend`."""

    label: str
    # Where the models are served; the first address that answers is used.
    base_urls: list[str]
    # What follows the address for Claude's own API (Anthropic's Messages API).
    anthropic_path: str = ""
    # Where the server lists its models (OpenAI style).
    models_path: str = "/v1/models"
    # The variable Claude Code reads the key from, and where the key comes from: a value (local
    # servers take any), a file (kept readable for you alone) or an environment variable.
    key_variable: KeyVariable = "ANTHROPIC_AUTH_TOKEN"
    key: str | None = None
    key_file: Path | None = None
    key_env: str | None = None
    # The models on offer, name (a shell pattern is allowed) to what is known about them. Only
    # these are listed and chosen from. Without it, every model the server lists is offered.
    models: dict[str, BackendModelConfig] | None = None
    # llama-swap's configuration on this machine, for a backend that is this llama-swap: the
    # levels of each model then come from its chat template (see llama_swap.py), not from
    # `models`.
    llama_swap_config: Path | None = None
    # For a backend whose llama-swap is on another machine: the models and their levels come from
    # the catalog its Agent-Orc reads there (catalog.py).
    catalog_from: CatalogSource | None = None
    # The model for Claude Code's background requests (titles, summaries); without it the chosen
    # model does them. On a server that swaps models in and out, never name another one here.
    background_model: str | None = None
    # Where the server tells the context length of a model (max_model_len); {model} is the model.
    # Claude Code does not know the models and assumes 200k.
    context_path: str | None = None
    # GPU-Orc beside the model server, asked to free the graphics cards for the model before it
    # loads (see gpuorc.py); without it nothing is freed.
    gpu_orc: GpuOrcConfig | None = None
    # How long Claude Code waits for an answer of the server.
    api_timeout_ms: int | None = None

    @field_validator("llama_swap_config")
    @classmethod
    def expand_home(cls, value: Path | None) -> Path | None:
        return value.expanduser() if value is not None else None

    @model_validator(mode="after")
    def one_place_for_the_key(self) -> Self:
        given = [source for source in (self.key, self.key_file, self.key_env) if source is not None]
        if len(given) != 1:
            raise ValueError("give the key as exactly one of key, key_file and key_env")
        return self

    @model_validator(mode="after")
    def one_place_for_the_levels(self) -> Self:
        if self.llama_swap_config is not None and self.catalog_from is not None:
            raise ValueError("give llama_swap_config (this machine) or catalog_from, not both")
        if (self.llama_swap_config is not None or self.catalog_from is not None) and any(
            entry.levels is not None for entry in (self.models or {}).values()
        ):
            raise ValueError(
                "with llama_swap_config or catalog_from the levels come from the chat templates: "
                "give no levels in models"
            )
        return self


class CardGateConfig(StrictModel):
    """The gate in front of llama-swap for local sessions: it turns a request away while GPU-Orc's
    hold keeps the cards, instead of letting llama-swap load a model onto them."""

    # Listens on 127.0.0.1 only; nginx does not forward it, Claude Code talks to it directly.
    port: int
    # The answer to a turned-away request; {reason}, {since} and {state} ("requested" or "active")
    # are the hold's (from GPU-Orc).
    refusal: str
    # Typed into a turned-away session once the cards are free again.
    resume_prompt: str
    # While a session waits, Agent-Orc asks GPU-Orc this often whether the hold has ended.
    check_seconds: int


class HoldEndNoticeConfig(StrictModel):
    """The watcher that tells the owner of a GPU-Orc hold, in its session, that a person asked for
    the end of the hold (see hold_end_notice.py)."""

    # Typed into the owner's session once; {owner} is the hold's owner, {machine} the label of the
    # backend that names its GPU-Orc, {by} the person who asked for the end.
    text: str
    # GPU-Orc is asked this often (seconds) whether an end was requested.
    check_seconds: float

    @field_validator("text")
    @classmethod
    def known_placeholders(cls, value: str) -> str:
        # A wrong placeholder shows when the config is loaded, not first when a hold's end is asked.
        try:
            value.format(owner="", machine="", by="")
        except (KeyError, IndexError, ValueError) as error:
            raise ValueError(
                f"text: only {{owner}}, {{machine}} and {{by}} are known ({error!r})"
            ) from error
        return value


class UsageConfig(StrictModel):
    """The Claude account's usage limits in a file for the agents, and the notices about them (see
    usage_limits.py)."""

    # Claude Code, answering a control request on its input (no tokens).
    command: list[str]
    timeout_seconds: float
    poll_minutes: float
    # How long the measurements are kept, and over how many hours the rate is taken.
    history_days: float
    rate_hours: float
    # What the limits for all models are called, by Claude's kind.
    labels: dict[str, str]
    # Typed into a working session once when a limit reaches one of the thresholds (percent), with
    # {label} and {percent}; the line with all figures follows.
    thresholds: list[float]
    threshold_text: str
    # Once to a session that was told of a threshold, when the limit was reset since; {label}.
    refilled_text: str
    # The same this many hours before a reset of the user lapses, with {label}, {count}, {expires}.
    reset_notice_hours: float
    reset_text: str
    # The user's devices get a push message at each of these percentages of a limit ...
    push_thresholds: list[float]
    # ... and at each of these hours before a reset lapses.
    reset_push_hours: list[float]

    @model_validator(mode="after")
    def known_placeholders(self) -> Self:
        # A wrong placeholder shows when the config is loaded, not first when a notice is due.
        try:
            self.threshold_text.format(label="", percent=0)
            self.refilled_text.format(label="")
            self.reset_text.format(label="", count=1, expires="")
        except (KeyError, IndexError) as error:
            raise ValueError(f"usage: unknown placeholder {error} in a text") from error
        return self


class Config(StrictModel):
    server: ServerConfig
    auth: AuthConfig
    files: FilesConfig
    terminal: TerminalConfig
    push: PushConfig
    handover: HandoverConfig
    cache: CacheConfig
    limit_resume: LimitResumeConfig
    approvals: ApprovalsConfig
    dictation: DictationConfig
    # Without it there is no Echo Dot to read answers on.
    announce: AnnounceConfig | None = None
    # Without it no TTS-Suite service reads answers aloud (the browser's voices remain).
    tts_suite: TtsSuiteConfig | None = None
    # Without it nobody can speak to an agent through the Echo; needs "announce" for its answers.
    voice: VoiceConfig | None = None
    # Without it there is no AI-Connect to read along in.
    peers: PeersConfig | None = None
    # Without it there are no other machines. A name is part of the address: /hosts/<name>/.
    hosts: dict[str, HostConfig] | None = None
    # Without it nobody can put this machine to sleep or switch it off through Agent-Orc.
    power: PowerConfig | None = None
    # Without it Claude Code runs on Anthropic's service only; see `agent-orc backend`.
    backends: dict[str, BackendConfig] | None = None
    # Without it local sessions talk to llama-swap directly and nothing guards the cards.
    card_gate: CardGateConfig | None = None
    # Without it nobody tells the owner of a hold in its session that a person asked for the end.
    hold_end_notice: HoldEndNoticeConfig | None = None
    # Without it no agent learns of the Claude account's usage limits.
    usage: UsageConfig | None = None
    # The name GPU-Orc is told for the person who handed a requested hold the cards or asked for the
    # end of a hold (the page's buttons); the login knows no user name.
    gpu_orc_person: str = "agent-orc"
    # Agent-Orc tells the GPU-Orc of its backends while a session on them works (POST /work), so
    # that a hold handed over by a click waits for the answer. The lease is renewed every
    # poll_seconds and ends by itself after ttl_seconds without renewal (a crash holds nothing
    # back).
    gpu_orc_work_poll_seconds: float = 15
    gpu_orc_work_ttl_seconds: float = 60
    tmux: TmuxConfig
    agents: dict[str, AgentProfile]

    @field_validator("hosts")
    @classmethod
    def host_names_fit_an_address(
        cls, hosts: dict[str, HostConfig] | None
    ) -> dict[str, HostConfig] | None:
        for name in hosts or {}:
            if not HOST_NAME_PATTERN.fullmatch(name):
                raise ValueError(f"host name {name!r}: letters, digits, - and _ only")
        return hosts

    @model_validator(mode="after")
    def voice_needs_announce(self) -> Self:
        if self.voice is not None and self.announce is None:
            raise ValueError("voice speaks its answers through announce, which is not configured")
        return self


def default_config_text() -> str:
    """Return the shipped default configuration, the template `agent-orc setup` fills in."""
    return files("agent_orc").joinpath("default_config.yaml").read_text(encoding="utf-8")


def config_dir() -> Path:
    """Agent-Orc's config directory, following the XDG base directory spec."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config_home) / "agent-orc"


def parse_config(text: str) -> Config:
    return Config.model_validate(yaml.safe_load(text))


def load_config(path: Path) -> Config:
    return parse_config(path.read_text(encoding="utf-8"))
