"""HTTP API of Agent-Orc."""

import asyncio
import contextlib
import functools
import hmac
import logging
import mimetypes
import os
import re
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime
from os import PathLike
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Literal, NamedTuple
from urllib.parse import urlsplit

from fastapi import (
    Depends,
    FastAPI,
    Form,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
    WebSocket,
    status,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_orc import __version__, files, keepwarm, peers, speech_service
from agent_orc import announce as announcing
from agent_orc.answers import (
    UNRECORDED_PREFIXES,
    Interjection,
    Turn,
    add_auto_yes,
    read_image,
    read_turns,
    unanswered_request,
    waiting_messages,
)
from agent_orc.approvals import (
    MAX_AUTO_YES_KEPT,
    PLAN_MODE,
    ApprovalNotFoundError,
    ApprovalRequest,
    InvalidAnswerError,
    auto_yes_refusal,
    auto_yes_to,
    decide,
    hold,
    open_requests,
    read_auto_yes_given,
    write_auto_yes_given,
)
from agent_orc.attachments import (
    NOTE_FILES_URL,
    UPLOADS_DIR,
    bring_note_files,
    open_attachment,
    uploaded_image,
)
from agent_orc.auth import Clock, Credentials, LoginGuard, TokenSigner, verify_password
from agent_orc.backends import (
    BackendError,
    fetch_json,
    reachable_base_url,
    resolve_key,
    served_catalog,
)
from agent_orc.cache import CacheState, cache_state, compacted_since_answer, last_answer
from agent_orc.card_gate import TurnedAway, create_gate_server
from agent_orc.catalog import (
    CatalogBackend,
    UnknownMachineError,
    machine_name,
    store_catalog,
)
from agent_orc.changes import (
    ChangeNotFoundError,
    NotAGitRepositoryError,
    file_changes,
    file_diff,
)
from agent_orc.config import (
    EFFORT_PLACEHOLDER,
    MODEL_PLACEHOLDER,
    SUFFIX_PLACEHOLDER,
    AgentProfile,
    Config,
    LiveEffortConfig,
    TerminalKey,
    TtsSuiteConfig,
    config_dir,
)
from agent_orc.consumption import claude_consumption
from agent_orc.context import (
    QUOTA_SOURCES,
    end_interrupted_answer,
    session_activity,
    session_busy,
    session_compacting,
    session_status,
    session_transcript,
    shows_no_work,
    shows_subagents,
    shows_work,
    shows_work_again,
    store_activity,
    subagents_after_look,
    transcript_version,
)
from agent_orc.delivery import DeliveryWatch
from agent_orc.dialogs import dialog_on_screen
from agent_orc.dictation import (
    Device,
    DictationServiceError,
    GpuUnavailableError,
    UnsupportedAudioError,
    service_status,
    transcribe,
)
from agent_orc.effort import (
    InvalidEffortError,
    InvalidPermissionModeError,
    Reasoning,
    claude_settings,
    confirm_when_asked,
    keep_file_while,
    read_agent_permission_mode,
    read_agent_reasoning,
    set_reasoning_live,
    store_agent_permission_mode,
    store_agent_reasoning,
    write_agent_settings,
)
from agent_orc.events import KEEP_ALIVE_SECONDS, ChangeNotifier, until_stopped
from agent_orc.gpu_orc_client import GpuOrcError
from agent_orc.gpuorc import held
from agent_orc.handover import ADVISED as HANDOVER_ADVISED
from agent_orc.handover import ASKED as HANDOVER_ASKED
from agent_orc.handover import (
    CLEAR_COMMAND,
    HandoverSwitches,
    advise,
    context_percent,
    drop_resume_request,
    follow_course,
    handover_prompt,
    handover_written,
    has_session_start_hook,
    leave_resume_request,
    read_handover_switches,
    read_interrupts,
    read_state,
    resume_request_overdue,
    resume_request_taken,
    stopped_by_handover,
    write_handover_switches,
    write_interrupts,
    write_state,
)
from agent_orc.handover import CLEARED as HANDOVER_CLEARED
from agent_orc.handover import DONE as HANDOVER_DONE
from agent_orc.handover import INTERRUPTING as HANDOVER_INTERRUPTING
from agent_orc.handover import RESUMED as HANDOVER_RESUMED
from agent_orc.handover import WORKING as HANDOVER_WORKING
from agent_orc.history import (
    CLAUDE_PROJECTS,
    CONVERSATION_SEARCHES,
    CONVERSATION_SOURCES,
    ConversationInUseError,
    ConversationNotFoundError,
    delete_claude_conversation,
    list_all_claude_conversations,
)
from agent_orc.hold_end_notice import HoldEndNotice
from agent_orc.holds import (
    grant_hold,
    hold_json,
    holds_of_backends,
    release_hold_now,
    request_hold_end,
)
from agent_orc.hosts import (
    CloseBrokenOffAnswers,
    HostLink,
    HostState,
    HostUnreachableError,
    UnknownHostError,
    forward,
    forward_websocket,
    keep_tunnel_open,
)
from agent_orc.notebooks import (
    NotebookExistsError,
    TrashKind,
    UnknownNotebookError,
    UnknownNoteError,
    UnknownNotesTrashEntryError,
    delete_trashed,
    restore_trashed,
    trash_folder,
    trash_note,
    trash_notebook,
)
from agent_orc.power import PowerAction, PowerCommandError, PowerNotAllowedError, power
from agent_orc.push import (
    add_subscription,
    agent_message,
    application_server_key,
    deliver,
    outbox_since,
    remove_subscription,
    send_to_all,
)
from agent_orc.schedule import (
    Reason,
    ScheduledPrompt,
    ScheduledPromptNotFoundError,
    add_scheduled,
    next_reset,
    read_scheduled,
    remove_scheduled,
    remove_scheduled_of,
    take_limited,
)
from agent_orc.scope import AccessScope, InvalidBaseDirError, OutsideScopeError
from agent_orc.sessions import (
    AgentSession,
    InvalidSuffixError,
    MissingModelError,
    SessionAlreadyRunningError,
    SessionManager,
    SessionNotFoundError,
    UnknownProfileError,
    check_suffix,
    input_holds,
    session_id_for,
)
from agent_orc.shared_settings import SharedSettings, SharedSettingsInvalidError, changed
from agent_orc.state import (
    UNNAMED_WORKSPACE,
    add_unassigned_agents,
    assign_agent,
    changing_notes,
    changing_settings,
    changing_workspaces,
    empty_workspace,
    keep_living_agents,
    mark_answers_seen,
    notes_dir,
    place_workspace,
    read_answers_seen,
    read_base_dir,
    read_card_order,
    read_extra_keys,
    read_notebooks,
    read_notes_trash,
    read_prompt_templates,
    read_settings,
    read_tts_choices,
    read_workspaces,
    remove_workspace,
    rename_notebook,
    reset_extra_keys,
    state_dir,
    write_base_dir,
    write_card_order,
    write_extra_keys,
    write_prompt_templates,
    write_tts_choices,
)
from agent_orc.switches import read_switches, write_switches
from agent_orc.terminal import bridge
from agent_orc.trash import RestoreConflictError, Trash, TrashEntryNotFoundError, home_trash_dir
from agent_orc.trust import FOLDER_TRUST
from agent_orc.usage_limits import RESETS_FILE, UsageWatcher, model_windows
from agent_orc.voice import Action, VoiceAgent, VoiceRouter, expect_reply, forget_replies
from agent_orc.voicelog import (
    append_entry,
    drop_old_recordings,
    forget_agent,
    new_entry,
    recording_file,
    requests_to_agent,
    store_recording,
)
from agent_orc.wake import WakeNotConfiguredError, send_magic_packet
from agent_orc.work_report import WorkReporter
from agent_orc.worktrees import (
    InvalidBranchError,
    WorktreeError,
    create_worktree,
    is_worktree,
    remove_worktree,
    worktree_path,
)

SESSION_COOKIE = "agent_orc_session"
# Written by the frontend build next to index.html (frontend/vite.config.ts); sent with every
# response, so an open app notices that a newer build has been installed.
BUILD_ID_FILE = "build-id.txt"
BUILD_ID_HEADER = "X-Build-Id"
# The start page asks for a new try this often while a version is being installed.
INSTALLING_RETRY_SECONDS = 2
# What the start page loads at once (its scripts and styles): all of it must be installed.
START_PAGE_PARTS = re.compile(r'(?:src|href)="\./(assets/[^"]+)"')
# The paths of the start page below the mount ("/" is "."; the other machines' pages come through
# the same way).
START_PAGE_PATHS = (".", "index.html")
INSTALLING_PAGE = f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent-Ørc</title>
<style>
body {{ margin: 0; min-height: 100vh; display: grid; place-items: center;
  background: #0a0a0a; color: #9ca3af; font: 16px system-ui, sans-serif }}
</style></head><body>
<p>Agent-Ørc wird aktualisiert … / is being updated …</p>
<script>setTimeout(() => location.reload(), {INSTALLING_RETRY_SECONDS * 1000})</script>
</body></html>"""


class PwaFiles(StaticFiles):
    """The built PWA. Its pages are asked for anew each time (a 304 when unchanged): with no
    caching header, a browser keeps a page for a while by its age, and an old tablet then started
    the workspace's columns (iframes of the start page) from the page of the version before an
    update, whose scripts the update had removed, so the columns stayed empty.

    While a version is being installed its files come and go: the start page then asks the
    browser to try again soon, instead of showing a page without its scripts, which stays blank."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, html=True)
        self.build_id_file = directory / BUILD_ID_FILE
        self._directory = directory

    def _start_page_installed(self) -> bool:
        try:
            page = (self._directory / "index.html").read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        return all((self._directory / part).is_file() for part in START_PAGE_PARTS.findall(page))

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path in START_PAGE_PATHS and not await asyncio.to_thread(self._start_page_installed):
            return HTMLResponse(
                INSTALLING_PAGE,
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                headers={"Retry-After": str(INSTALLING_RETRY_SECONDS), "Cache-Control": "no-store"},
            )
        return await super().get_response(path, scope)

    def file_response(
        self,
        full_path: PathLike[str] | str,
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        if Path(full_path).suffix == ".html":
            response.headers["Cache-Control"] = "no-cache"
        return response


class BuildIdHeader:
    """Middleware that names the build in every response (see BUILD_ID_FILE). Not one of
    `app.middleware("http")`: that sends the end of an answer even when it broke off below it,
    which then arrives as a complete, shorter one."""

    def __init__(self, app: ASGIApp, build_id_file: Path) -> None:
        self.app = app
        self.build_id_file = build_id_file

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_build_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                # Read every time: an update may replace the files while this server runs, and the
                # header must name the build a reload would actually get. Gone for a moment while a
                # version is being installed: there is none to tell.
                with contextlib.suppress(FileNotFoundError):
                    MutableHeaders(scope=message)[BUILD_ID_HEADER] = self.build_id_file.read_text(
                        encoding="utf-8"
                    )
            await send(message)

        await self.app(scope, receive, send_with_build_id)


# Custom WebSocket close codes (4000-4999 are free for applications).
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN_ORIGIN = 4403
WS_CLOSE_SESSION_NOT_FOUND = 4404
SECONDS_PER_DAY = 86400
SECONDS_PER_MINUTE = 60
# A profile's command (models, levels) may ask a server, e.g. llama-swap.
PROFILE_COMMAND_TIMEOUT_SECONDS = 15
# The levels of a model are asked again after this long (the session list is polled often).
LEVELS_CACHE_SECONDS = 30

# How often the server looks after the agents: effort changes waiting for a busy agent,
# handover advice, scheduled prompts.
AGENT_CHECK_SECONDS = 2
# Looks in a row (AGENT_CHECK_SECONDS apart) at which the screen contradicts the recorded
# activity (no work on a busy agent's, work on a resting one's), before the record is changed
# (see context.shows_no_work, shows_work_again); also the looks that find no subagents listed
# before they count as gone (see context.subagents_after_look).
WORK_CHANGE_LOOKS = 3
# How long a dialog waits in a terminal before the user's devices hear of it: one the user opened
# there is closed by then.
DIALOG_NOTIFY_SECONDS = 30
# The terminal shows a permission dialog until the hook has taken the answer given in the web app;
# for so long it is no dialog of its own. Still there after that, Claude did not take the answer.
DIALOG_ANSWERED_SECONDS = 10
# How much of the screen above the input field goes to the log when an agent is let rest so.
SCREEN_LOG_CHARS = 1500
# How often the server looks at the permission requests the hooks write.
APPROVAL_CHECK_SECONDS = 0.5
# How often the other machines are looked at (hosts.HostLink.state).
HOST_CHECK_SECONDS = 3
# How often the model catalogs go both ways between this machine and each one it reaches
# (catalog.py); also as soon as one is reached.
CATALOG_SECONDS = 60
# History lines to read with the screen: none, only what is visible (a question being asked).
SCREEN_ONLY = 0

logger = logging.getLogger(__name__)


class ProfileCommandError(RuntimeError):
    """A profile's command (its models, a model's levels) failed; its message says why."""


class UnknownModelError(ValueError):
    """Not one of the models the profile offers."""


class InvalidProfileChangeError(ValueError):
    """The agent is already that profile, or the profile is a terminal where an agent is (or the
    other way round)."""


class AgentBusyError(RuntimeError):
    """The agent is working on an answer; typing into it now would mix with its work."""


class DialogClosedError(RuntimeError):
    """A key for a dialog the terminal no longer shows."""


@dataclass
class OpenDialog:
    """A dialog seen waiting in an agent's terminal, from when it showed until it is gone."""

    id: str
    text: str
    since: float
    told: bool = False
    # When its permission request was answered; None for a dialog nothing has answered.
    answered: float | None = None


class AwaitingAnswerError(RuntimeError):
    """The agent waits for the answer to a permission request: what is typed would answer it."""


class TakenBackError(RuntimeError):
    """The agent had given the request before this one back into its input field: it went to
    Agent-Orc's message field, and this text is not sent on top of it unseen."""


class ContextCommandNotConfiguredError(ValueError):
    """The agent's profile has no such command for its context (clear, compact)."""


class UnknownWorkspaceError(LookupError):
    """No workspace of this name."""


class NotConfiguredError(LookupError):
    """The config has no section for this (e.g. the Echo Dot, AI-Connect)."""


class TtsChoiceInvalidError(ValueError):
    """The user's choice of TTS engines cannot be kept."""


class FolderBusyError(RuntimeError):
    """An agent session runs in this folder or below it."""


# Before the TTS-Suite's error code in an error answer (the page's errors.tts.<code>).
SPEECH_SERVICE_ERROR_PREFIX = "tts."

# Single place mapping domain errors to HTTP status codes (the TTS-Suite's errors keep their own
# code: _speech_service_error).
ERROR_STATUS: dict[type[Exception], int] = {
    OutsideScopeError: status.HTTP_403_FORBIDDEN,
    FileNotFoundError: status.HTTP_404_NOT_FOUND,
    ScheduledPromptNotFoundError: status.HTTP_404_NOT_FOUND,
    NotADirectoryError: status.HTTP_400_BAD_REQUEST,
    IsADirectoryError: status.HTTP_400_BAD_REQUEST,
    FileExistsError: status.HTTP_409_CONFLICT,
    RestoreConflictError: status.HTTP_409_CONFLICT,
    files.FileConflictError: status.HTTP_409_CONFLICT,
    FolderBusyError: status.HTTP_409_CONFLICT,
    AgentBusyError: status.HTTP_409_CONFLICT,
    AwaitingAnswerError: status.HTTP_409_CONFLICT,
    DialogClosedError: status.HTTP_409_CONFLICT,
    TakenBackError: status.HTTP_409_CONFLICT,
    ContextCommandNotConfiguredError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ProfileCommandError: status.HTTP_503_SERVICE_UNAVAILABLE,
    UnknownModelError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    UnknownWorkspaceError: status.HTTP_404_NOT_FOUND,
    UnknownNotebookError: status.HTTP_404_NOT_FOUND,
    UnknownNoteError: status.HTTP_404_NOT_FOUND,
    UnknownNotesTrashEntryError: status.HTTP_404_NOT_FOUND,
    NotConfiguredError: status.HTTP_404_NOT_FOUND,
    UnknownHostError: status.HTTP_404_NOT_FOUND,
    WakeNotConfiguredError: status.HTTP_409_CONFLICT,
    PowerNotAllowedError: status.HTTP_409_CONFLICT,
    PowerCommandError: status.HTTP_500_INTERNAL_SERVER_ERROR,
    UnknownMachineError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    InvalidBaseDirError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    HostUnreachableError: status.HTTP_502_BAD_GATEWAY,
    NotebookExistsError: status.HTTP_409_CONFLICT,
    SessionAlreadyRunningError: status.HTTP_409_CONFLICT,
    files.InvalidNameError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    files.InvalidTransferError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    InvalidEffortError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    InvalidProfileChangeError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    InvalidPermissionModeError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ApprovalNotFoundError: status.HTTP_404_NOT_FOUND,
    InvalidAnswerError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ChangeNotFoundError: status.HTTP_404_NOT_FOUND,
    NotAGitRepositoryError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    InvalidBranchError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    WorktreeError: status.HTTP_409_CONFLICT,
    files.FileTooLargeError: status.HTTP_413_CONTENT_TOO_LARGE,
    files.NotTextError: status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    SessionNotFoundError: status.HTTP_404_NOT_FOUND,
    MissingModelError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    InvalidSuffixError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    UnknownProfileError: status.HTTP_404_NOT_FOUND,
    TrashEntryNotFoundError: status.HTTP_404_NOT_FOUND,
    ConversationNotFoundError: status.HTTP_404_NOT_FOUND,
    ConversationInUseError: status.HTTP_409_CONFLICT,
    UnsupportedAudioError: status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    GpuUnavailableError: status.HTTP_503_SERVICE_UNAVAILABLE,
    DictationServiceError: status.HTTP_502_BAD_GATEWAY,
    announcing.UnknownRoomError: status.HTTP_404_NOT_FOUND,
    announcing.TextTooLongError: status.HTTP_413_CONTENT_TOO_LARGE,
    announcing.AnnounceError: status.HTTP_502_BAD_GATEWAY,
    speech_service.NothingSwitchedOnError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    TtsChoiceInvalidError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    SharedSettingsInvalidError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    # Not 401: that would send the page to the login.
    peers.UserTokenRefusedError: status.HTTP_403_FORBIDDEN,
    peers.UserTokenMissingError: status.HTTP_503_SERVICE_UNAVAILABLE,
    peers.PeerSendError: status.HTTP_502_BAD_GATEWAY,
    # GPU-Orc's own words (no hold, a hold of another owner, not reachable) are the detail.
    GpuOrcError: status.HTTP_502_BAD_GATEWAY,
    BackendError: status.HTTP_502_BAD_GATEWAY,
}


class CatalogRequest(BaseModel):
    backends: dict[str, CatalogBackend]


class HoldRequest(BaseModel):
    """A hold as the page shows it: the backend that names its GPU-Orc, and its owner."""

    backend: str
    owner: str


class PasswordRequest(BaseModel):
    password: str


class BaseDirRequest(BaseModel):
    path: str
    password: str


class PathRequest(BaseModel):
    path: str


class CreateFolderRequest(BaseModel):
    parent: str
    name: str


class DirectoryRequest(BaseModel):
    folder: str
    subfolder: str


class TransferRequest(BaseModel):
    paths: list[str]
    folder: str
    as_copy: bool = False


class RenameRequest(BaseModel):
    path: str
    new_name: str


class WriteFileRequest(BaseModel):
    path: str
    content: str
    # None creates a new file; otherwise the version the editor loaded.
    expected_version: str | None


class ModelChoice(BaseModel):
    name: str
    # Shown beside the name, e.g. until when the model is free to use.
    note: str | None


class StartSessionRequest(BaseModel):
    profile: str
    path: str
    # For profiles with a choice of models (AgentProfile.models).
    model: str | None = None
    resume: bool
    # Stored as the folder's reasoning; effort None: the agent's own default.
    effort: str | None
    ultracode: bool
    # Resume this earlier conversation (from GET /api/conversations) instead.
    conversation: str | None
    # Start in a new git worktree on this new branch instead of the folder itself.
    worktree: str | None = None
    # The workspace the agent joins ("" the unnamed one); None: it keeps the one it is in.
    workspace: str | None = None
    # Sets a further agent in the folder apart from the first (required once one runs there).
    suffix: str | None = None


class Note(BaseModel):
    title: str
    # Markdown.
    text: str


class NoteFolder(BaseModel):
    name: str
    notes: list[Note]


class Notebook(BaseModel):
    """Notes, loose and in folders; one tab of the notes page."""

    notes: list[Note]
    folders: list[NoteFolder]


class NotebookNameRequest(BaseModel):
    name: str


class NotesTrashEntry(BaseModel):
    """Something deleted from the notebooks (see notebooks.py)."""

    id: str
    kind: TrashKind
    deleted_at: str
    notebook: str
    folder: str | None
    content: dict[str, Any]


class NotesRestoreRequest(BaseModel):
    # A notebook's name when its own is taken by now; None: its own.
    name: str | None = None


class AssignWorkspaceRequest(BaseModel):
    # "" is the unnamed workspace.
    workspace: str


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscription(BaseModel):
    """As the browser's PushSubscription.toJSON() gives it."""

    endpoint: str
    keys: PushKeys


class PromptTemplate(BaseModel):
    label: str
    text: str


class HandoverSwitchesRequest(BaseModel):
    auto: bool
    fresh: bool


class KeepWarmRequest(BaseModel):
    enabled: bool


class AutoYesRequest(BaseModel):
    enabled: bool


class AnswersModeRequest(BaseModel):
    all_texts: bool


# The keys a dialog is answered with, by their tmux names.
DIALOG_KEYS = {"up": "Up", "down": "Down", "enter": "Enter", "escape": "Escape"}


class DialogKeyRequest(BaseModel):
    key: Literal["up", "down", "enter", "escape"]


class ApprovalDecision(BaseModel):
    request: str
    allow: bool
    # Index of the request's suggestion to apply ("Yes, and don't ask again"); only with allow.
    suggestion: int | None = None
    # The mode an approved plan lets the agent work on in; only for a plan approval.
    mode: str | None = None
    # With a denial: what the agent should do instead; without it, the agent stops (as on Esc).
    message: str | None = None


class PermissionModeRequest(BaseModel):
    mode: str


class EffortRequest(BaseModel):
    effort: str | None
    ultracode: bool
    # False: wait until the agent has finished its current answer (no tokens wasted).
    immediately: bool


class CardOrderRequest(BaseModel):
    # Folders of the agent cards, in the order the user arranged them.
    folders: list[str]


class Workspace(BaseModel):
    """Several agents side by side, as the workspace page arranges them."""

    # Open agents (session ids), in column order. How many columns fill the screen and how wide
    # they are is kept by each browser, not here: screens differ (useWorkspaceTab.ts).
    tabs: list[str]
    # The agent whose column is the active one.
    active: str | None


class WorkspaceSet(BaseModel):
    """Every workspace: the unnamed one, and the named ones by name."""

    unnamed: Workspace
    named: dict[str, Workspace]


class ScheduledPromptRequest(BaseModel):
    text: str
    # When to type it, in seconds since the epoch.
    at: float


class TtsSpeakRequest(BaseModel):
    text: str
    # The language of the text, as the interface language ("de", "en").
    language: str
    # Overrides of the service's own speed and pitch (1 = unchanged); none: the service's
    # values apply.
    speed: float | None = Field(default=None, gt=0)
    pitch: float | None = Field(default=None, gt=0)


class TtsEntry(BaseModel):
    """One engine on one machine as the user set it; the list is the order of speaking."""

    engine: str
    # The machine the service runs it on, by the name in the service's configuration; none: its own.
    host: str | None
    # How much text the engine is given at once.
    unit: Literal["sentence", "paragraph", "whole"]
    enabled: bool
    # Whether the service still offers it; one it does not stays in the list but is never sent.
    # Worked out on every read, never stored.
    offered: bool = True


class TtsTuning(BaseModel):
    """What the user sets for an engine in place of the service's own values: speed and pitch
    (1 = normal); a field left out is the service's to decide."""

    speed: float | None = Field(default=None, gt=0)
    pitch: float | None = Field(default=None, gt=0)


class TtsChoices(BaseModel):
    """Which engines of the TTS service speak, in which order, and with which voice."""

    entries: list[TtsEntry]
    # The silence the service puts between paragraphs of a reading (0: none).
    paragraph_pause_ms: int = Field(ge=0)
    # Put a GPU engine that is running already first when reading, instead of loading another.
    prefer_loaded: bool
    # The service's own list (set on its page) speaks instead of `entries`; voice, speed and pitch
    # per engine still go along.
    auto: bool
    # The voice of an engine (the same on every machine); an engine without one is not listed.
    voices: dict[str, str]
    # Speed and pitch of an engine, sent with every reading (the service's values for the voice
    # apply where nothing is set here).
    tuning: dict[str, TtsTuning] = Field(default_factory=dict)


class PeerMessageRequest(BaseModel):
    # Peers ("Host:Project"), or "*" for every peer online.
    to: list[str]
    content: str


class AnnounceRequest(BaseModel):
    # "*": every room with an Echo connected.
    room: str
    # One announcement: what an agent answered, paragraph for paragraph.
    texts: list[str]
    # The agent the answers are from, as AIfred records the announcement.
    speaker: str


class MessageRequest(BaseModel):
    text: str


class AnswersSeenRequest(BaseModel):
    # ISO time of the newest answer looked at.
    time: str


class BroadcastRequest(BaseModel):
    sessions: list[str]
    text: str


ContextAction = Literal["clear", "compact"]


def context_commands(profile: AgentProfile) -> dict[ContextAction, str | None]:
    """What the profile types into an idle agent for each action on its context."""
    return {"clear": profile.clear_command, "compact": profile.compact_command}


class ModelRequest(BaseModel):
    model: str
    # The level the agent runs with from now on, for one that takes levels; none: it keeps its
    # own (which a restart needs to be one the new model takes). With the model it already has,
    # this is a change of the level alone.
    effort: str | None = None


class TakenBack(NamedTuple):
    """A request moved out of an agent's input field, waiting for a page to take it."""

    id: str
    text: str


class ModelChange(NamedTuple):
    """A model change waiting for the agent to finish its answer."""

    model: str
    effort: str | None


class ProfileChangeRequest(BaseModel):
    profile: str
    # For a profile with a choice of models (AgentProfile.models).
    model: str | None = None
    # For a profile or model that takes levels.
    effort: str | None = None


class RestartRequest(BaseModel):
    # The model for an agent that has none stored (started before the choice existed), or the
    # one it changes to.
    model: str | None = None
    # The level for that model, if it takes levels.
    effort: str | None = None


class ExistingPathsRequest(BaseModel):
    # The folder relative paths start from, e.g. the agent's.
    base: str
    candidates: list[str]


class TrashEntryRequest(BaseModel):
    id: str


class ConversationRef(BaseModel):
    # The transcript directory name from GET /api/conversations/all, and the conversation's id.
    directory: str
    id: str


class DeleteConversationsRequest(BaseModel):
    conversations: list[ConversationRef]


async def write_body(request: Request, target: Path, handle: BinaryIO) -> None:
    """Writes the request body into the open file as it arrives, so that a large one does not fill
    the memory. A body that breaks off leaves no half file behind."""
    try:
        with handle:
            async for chunk in request.stream():
                handle.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def create_app(
    config: Config,
    credentials: Credentials | None,
    *,
    static_dir: Path | None,
    clock: Clock = time.time,
) -> FastAPI:
    """Build the app; static_dir holds the built PWA (None serves the API only, for tests).

    `credentials` is the login's password and key; None (exactly when the config has a socket to
    listen on) means everyone who reaches the socket is the user: nothing asks for a login."""
    if (credentials is None) != (config.server.socket is not None):
        raise ValueError("credentials are needed exactly when the server listens on a port")
    home = Path.home()
    sessions = SessionManager(config.tmux.socket_name, config.agents, config.terminal, home, clock)

    def transcript_of(session_id: str) -> Path | None:
        session = sessions.by_id(session_id)
        return None if session is None else session_transcript(session)

    delivery = DeliveryWatch(config.terminal, config.agents, sessions, transcript_of, clock)

    # Requests Claude took back into an agent's input field, moved out of it and waiting for a page
    # to put them into its message field: per session the newest, with an id of its own.
    taken_back: dict[str, TakenBack] = {}

    def take_back(session: AgentSession) -> bool:
        """A request stopped before its answer began stands in the agent's input field again,
        where the next text typed would be appended to it: empty the field and keep the text for
        the message field. Only a field holding exactly that request, and only of an agent showing
        no work (while it takes a request in, its field is empty and its spinner runs, so the keys
        stop nothing); True if it was so."""
        profile = config.agents.get(session.profile)
        if not session.running or profile is None or profile.clear_input_keys is None:
            return False
        screen = sessions.text(session.id, SCREEN_ONLY)
        if profile.working_line is not None and shows_work(
            lambda: screen, profile.working_line, profile.working_footer, profile.scrolled_line
        ):
            return False
        transcript = session_transcript(session)
        sent = [delivery.last_typed(session.id)]
        sent.append(None if transcript is None else unanswered_request(transcript))
        text = next((t for t in sent if t and input_holds(screen, t)), None)
        if text is None:
            return False
        sessions.press_keys(session.id, profile.clear_input_keys)
        delivery.withdraw(session.id, text)
        taken_back[session.id] = TakenBack(uuid.uuid4().hex, text)
        logger.info("%s: took the request back out of the input field: %r", session.id, text[:200])
        return True

    def blocking_requests(
        session: AgentSession, requests: list[ApprovalRequest]
    ) -> list[ApprovalRequest]:
        """The agent's permission requests that hold up its terminal: a line typed there answers
        the dialog (a "1" says yes). A subagent's shows no dialog while its hook waits (see
        approvals.py). None while the agent shows its spinner: after a yes given in
        the terminal the hook waits on while the approved tool runs."""
        own = [r for r in requests if r.session == session.id and r.agent is None]
        profile = config.agents.get(session.profile)
        if not own or profile is None or profile.working_line is None:
            return own
        screen = functools.partial(sessions.text, session.id, SCREEN_ONLY)
        working = shows_work(
            screen, profile.working_line, profile.working_footer, profile.scrolled_line
        )
        return [] if working else own

    def dialog_text(session: AgentSession) -> str | None:
        """The dialog the agent's terminal shows right now."""
        profile = config.agents.get(session.profile)
        if not session.running or profile is None or profile.dialog_footer is None:
            return None
        return dialog_on_screen(sessions.text(session.id, SCREEN_ONLY), profile.dialog_footer)

    def awaits_answer(session_id: str) -> bool:
        """Whether a line typed into the agent would answer something."""
        session = sessions.by_id(session_id)
        if session is None:
            return False
        requests = [r for r in open_requests() if r.session == session_id]
        return bool(blocking_requests(session, requests)) or dialog_text(session) is not None

    def has_open_request(session_id: str) -> bool:
        """Any question of the agent or of one of its subagents is open: nothing that would
        start a turn or end the conversation on its own goes in."""
        return any(request.session == session_id for request in open_requests())

    def must_wait(session: AgentSession) -> bool:
        """Whether a text for later has to wait: the agent works (also while one of its subagents
        does), or a question of it or of a subagent is open."""
        return session_busy(session) or asks(session)

    def asks(session: AgentSession) -> bool:
        return has_open_request(session.id) or dialog_text(session) is not None

    def type_line(session_id: str, line: str) -> None:
        """Every line the server types into an agent goes through here: never into a
        dialog, and none escapes the check whether it arrived."""
        if awaits_answer(session_id):
            raise AwaitingAnswerError(session_id)
        session = sessions.by_id(session_id)
        if session is not None:
            take_back(session)
        delivery.type_line(session_id, line)

    def type_or_queue(session_id: str, line: str) -> None:
        """For a text that is no answer to a request (a broadcast, the Echo): typed at once, or
        kept as a scheduled prompt, which the agent's card shows, while the agent waits for one."""
        if awaits_answer(session_id):
            add_scheduled(session_id, line, clock(), Reason.USER)
        else:
            type_line(session_id, line)

    def instead_message(words: str) -> str:
        """A no to a permission request with what Claude should do instead."""
        return config.approvals.instead_prompt.format(message=words)

    # The folder set in the app wins over the config's (which is where a new installation starts).
    scope = AccessScope(
        read_base_dir() or config.files.base_dir,
        home,
        config.files.unlock_minutes * SECONDS_PER_MINUTE,
        clock,
    )
    trash = Trash(home_trash_dir())
    signer = (
        TokenSigner(credentials.secret_key, config.auth.session_days * SECONDS_PER_DAY, clock)
        if credentials is not None
        else None
    )
    guard = (
        LoginGuard(
            config.auth.max_failed_logins, config.auth.lockout_minutes * SECONDS_PER_MINUTE, clock
        )
        if credentials is not None
        else None
    )
    max_edit_bytes = config.files.max_edit_bytes

    # Reasoning changes waiting until their (busy) agent has finished its answer.
    pending_effort: dict[str, Reasoning] = {}
    # A model change of a busy agent that switches in place, typed in once it is idle.
    pending_model: dict[str, ModelChange] = {}
    # What waits for a spoken yes, per room; gone when the server restarts, which is fine: the
    # user just says it again.
    voice_router = VoiceRouter(config.voice) if config.voice is not None else None
    # Per room: the log entry of the sentence the open question is about.
    voice_asked: dict[str, str | None] = {}

    def run_profile_command(command: list[str]) -> str:
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=PROFILE_COMMAND_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired as error:
            raise ProfileCommandError(
                f"{' '.join(command)}: no answer within {PROFILE_COMMAND_TIMEOUT_SECONDS} s"
            ) from error
        if result.returncode != 0:
            raise ProfileCommandError(result.stderr.strip() or " ".join(command))
        return result.stdout

    def profile_models(profile_name: str) -> list[ModelChoice]:
        """One model per line, optionally followed by a tab and a note on it."""
        profile = config.agents.get(profile_name)
        if profile is None or profile.models is None:
            return []
        choices = []
        for line in run_profile_command(profile.models).splitlines():
            name, _, note = line.partition("\t")
            choices.append(ModelChoice(name=name.strip(), note=note.strip() or None))
        return choices

    def check_model(profile_name: str, model: str | None) -> None:
        """A profile with a choice of models needs one of them; any other takes none."""
        profile = config.agents.get(profile_name)
        if (profile is not None and profile.models is not None) != (model is not None):
            raise UnknownModelError(str(model))
        offered = {choice.name for choice in profile_models(profile_name)}
        if model is not None and model not in offered:
            raise UnknownModelError(model)

    def store_start_reasoning(
        profile_name: str, session_id: str, model: str | None, effort: str | None, ultracode: bool
    ) -> None:
        """Fixes the agent's reasoning for the model it starts with."""
        if effort is None and effort_levels(profile_name, model):
            # Started without a choice: the agent's level, or else the configured one.
            effort = agent_reasoning(profile_name, session_id).effort
        store_effort(profile_name, session_id, Reasoning(effort, ultracode), model)

    def store_model_reasoning(session: AgentSession, model: str, effort: str | None) -> None:
        """A newly chosen model: it runs with the chosen level, or, without one, with the
        agent's, which must then be one the model takes."""
        kept = agent_reasoning(session.profile, session.id)
        store_start_reasoning(session.profile, session.id, model, effort, kept.ultracode)

    # Per command: when it was asked, and its output or why it failed (a failed command is not run
    # again at every refresh of the list either). The reason is kept as text and raised anew: a
    # kept exception raised again and again would gather a traceback with each raise.
    command_cache: dict[tuple[str, ...], tuple[float, str, bool]] = {}

    def cached_profile_command(command: list[str]) -> str:
        """The command's output, asked again once LEVELS_CACHE_SECONDS have passed."""
        cached = command_cache.get(tuple(command))
        if cached is not None and clock() - cached[0] < LEVELS_CACHE_SECONDS:
            _, text, failed = cached
            if failed:
                raise ProfileCommandError(text)
            return text
        try:
            output = run_profile_command(command)
        except ProfileCommandError as error:
            logger.warning("profile command failed: %s", error)
            command_cache[tuple(command)] = (clock(), str(error), True)
            raise
        command_cache[tuple(command)] = (clock(), output, False)
        return output

    def model_command(template: list[str], model: str) -> list[str]:
        return [argument.replace(MODEL_PLACEHOLDER, model) for argument in template]

    def effort_levels(profile_name: str, model: str | None) -> list[str]:
        """The levels the agent takes: the profile's, or those its chosen model takes."""
        profile = config.agents.get(profile_name)
        effort = profile.effort if profile else None
        if effort is None:
            return []
        if effort.levels_command is None or model is None:
            return effort.levels
        return cached_profile_command(model_command(effort.levels_command, model)).split()

    def card_levels(session: AgentSession) -> tuple[list[str], str | None]:
        """The slider's levels and why they could not be told: a failed lookup shows on the
        agent's own card, the list of the others stays."""
        try:
            return effort_levels(session.profile, session.chosen_model), None
        except ProfileCommandError as error:
            return [], str(error)

    def prepare_start(
        profile_name: str,
        path: Path,
        suffix: str | None,
        model: str | None,
        effort: str | None,
        ultracode: bool,
    ) -> dict[str, str]:
        """What an agent needs before its process starts in the folder (new, or another profile
        taking over): the folder trusted, the model checked, its reasoning stored; returns its
        environment (see launch_env)."""
        profile = config.agents.get(profile_name)
        if profile and profile.trust:
            FOLDER_TRUST[profile.trust](home, path)
        check_model(profile_name, model)
        session_id = session_id_for(path, profile is not None and profile.terminal, suffix)
        store_start_reasoning(profile_name, session_id, model, effort, ultracode)
        return launch_env(profile_name, session_id, suffix, model)

    def launch_env(
        profile_name: str, session_id: str, suffix: str | None, model: str | None
    ) -> dict[str, str]:
        """Before every start of the agent's process: its settings file written with its own
        reasoning and permission mode; returns its environment, {effort} only for a model that
        takes levels, {suffix} only for a further agent in the folder."""
        profile = config.agents.get(profile_name)
        if profile is None:
            return {}
        reasoning = (
            agent_reasoning(profile_name, session_id)
            if effort_levels(profile_name, model)
            else None
        )
        if profile.settings is not None:
            mode = agent_permission_mode(profile_name, session_id)
            write_agent_settings(session_id, claude_settings(profile.settings, reasoning, mode))
        effort = reasoning.effort if reasoning else None
        values = {EFFORT_PLACEHOLDER: effort, SUFFIX_PLACEHOLDER: suffix}
        unfilled = [placeholder for placeholder, filled in values.items() if filled is None]
        env = {}
        for name, value in profile.env.items():
            if any(placeholder in value for placeholder in unfilled):
                continue
            for placeholder, filled in values.items():
                value = value.replace(placeholder, filled or "")
            env[name] = value
        return env

    def live_effort(profile_name: str) -> LiveEffortConfig | None:
        profile = config.agents.get(profile_name)
        return profile.effort.live if profile and profile.effort else None

    def resume_agent(
        session: AgentSession, env: dict[str, str], model: str | None = None
    ) -> AgentSession:
        # The exit command would be appended to a request standing in the field, and send it.
        take_back(session)
        restarted = sessions.restart(session, env, own_conversation(session), model)
        # The ended agent cannot report that it stopped working.
        store_activity(session.id, busy=False)
        return restarted

    def apply_effort(session: AgentSession, reasoning: Reasoning) -> AgentSession:
        """Store the agent's reasoning (handed over at every start) and hand it to the agent:
        typed into a running agent that can switch in place, otherwise by resuming it."""
        pending_effort.pop(session.id, None)
        previous = agent_reasoning(session.profile, session.id)
        store_effort(session.profile, session.id, reasoning, session.chosen_model)
        live = live_effort(session.profile)
        if session.running and live is not None:
            set_reasoning_live(
                lambda line: type_line(session.id, line),
                live,
                previous,
                reasoning,
            )
            return session
        env = launch_env(session.profile, session.id, session.suffix, session.chosen_model)
        return resume_agent(session, env)

    def apply_pending_efforts() -> None:
        for session_id, reasoning in list(pending_effort.items()):
            session = sessions.by_id(session_id)
            if session is None:
                pending_effort.pop(session_id, None)
            elif not session.running or not must_wait(session):
                apply_effort(session, reasoning)

    # Where each agent's handover stands (see handover.py), so it comes once per filling; the
    # agents whose handover was asked for by hand before their context was nearly full; those
    # handed over to a fresh session, and their conversations before. Kept across restarts.
    handovers = read_state()
    handover_progress, early_handovers = handovers.progress, handovers.early
    saved_handovers = handovers.as_json()
    handover_interrupts = read_interrupts()
    auto_yes_given = read_auto_yes_given()

    def save_handovers() -> None:
        """Written only when something changed."""
        nonlocal saved_handovers
        current = handovers.as_json()
        if current != saved_handovers:
            write_state(handovers)
            saved_handovers = current

    def ask_for_handover(session: AgentSession) -> None:
        """Nearly full, the request says so (and, to a fresh session, to write the handover to its
        file and stop); earlier (asked for by hand) it is a plain one."""
        settings = config.handover
        nearly_full = advise(session, settings).recommended
        fresh = nearly_full and read_handover_switches().fresh
        if fresh:
            prompt = handover_prompt(settings.fresh_prompt)
        else:
            prompt = settings.prompt if nearly_full else settings.early_prompt
        type_line(session.id, prompt)
        logger.info("%s: handover asked for (fresh session: %s)", session.id, fresh)
        handover_progress[session.id] = HANDOVER_ASKED
        if nearly_full:
            early_handovers.discard(session.id)
        else:
            early_handovers.add(session.id)
        if fresh:
            handovers.fresh.add(session.id)
            # Wall-clock time, as the handover file's own.
            handovers.asked_at[session.id] = time.time()
        else:
            handovers.fresh.discard(session.id)
            handovers.asked_at.pop(session.id, None)
        save_handovers()

    def hand_over_to_fresh_session(session: AgentSession, progress: str) -> None:
        """The handover is written and the agent's turn is over: a new conversation, whose
        SessionStart hook takes the request to read the handover into its context before any turn
        runs. Once it has, the request is typed as well, at once: it starts the agent when nothing
        else woke it, and it comes as the user's own word, as a model may not follow an
        instruction from a hook (seen with Haiku). One step per check. The conversation before
        stays listed for the answers view. An agent started without the hook gets the request
        typed at the check after /clear."""
        prompt = handover_prompt(config.handover.resume_prompt)
        hooked = has_session_start_hook(session.id)
        if progress == HANDOVER_DONE:
            if session_busy(session):
                return
            transcript = session_transcript(session)
            if transcript is not None:
                handovers.previous.setdefault(session.id, []).append(str(transcript))
            if hooked:
                leave_resume_request(session.id, prompt)
            type_line(session.id, CLEAR_COMMAND)
            logger.info("%s: the agent rests, /clear typed for a fresh session", session.id)
            handover_progress[session.id] = HANDOVER_CLEARED
            return
        if hooked and not resume_request_taken(session.id):
            # The new conversation has not started yet.
            return
        type_line(session.id, prompt)
        drop_resume_request(session.id)
        logger.info("%s: fresh session asked to read the handover", session.id)
        handover_progress[session.id] = HANDOVER_RESUMED
        handovers.fresh.discard(session.id)
        handovers.asked_at.pop(session.id, None)

    def interrupt_after_handover(session: AgentSession) -> None:
        """The handover file is written while the agent works on: it went back to its task after
        writing, as an agent asked in the middle of its work tends to. Interrupted as the user
        would, so the fresh session can start before Claude Code compacts. The key may not take,
        so the agent still counts as working until Claude says it rests (see handover.py); Esc
        is pressed once, as a second one would open Claude's rewind."""
        # Noted before the key: Claude's stop mark is never older than it.
        handover_interrupts.setdefault(session.id, []).append(time.time())
        write_interrupts(handover_interrupts)
        sessions.press_escape(session.id)
        logger.info("%s: handover written, Esc pressed by Agent-Orc", session.id)
        handover_progress[session.id] = HANDOVER_INTERRUPTING

    def fresh_handover_ready(session: AgentSession) -> None:
        """Interrupted or ended by itself: the agent rests with its handover written."""
        handover_progress[session.id] = HANDOVER_DONE
        deliver(agent_message("handover_done", session.id, session.name, ""), config.push)

    def give_up_overdue_handover(session: AgentSession) -> bool:
        """/clear did not start a new conversation: without this, the wait would never end and
        the agent never be asked again. True if given up."""
        wait = config.handover.resume_wait_seconds
        if resume_request_taken(session.id) or not has_session_start_hook(session.id):
            return False
        if not resume_request_overdue(session.id, wait, time.time()):
            return False
        logger.warning(
            "%s: no new conversation %s s after /clear, handover given up", session.id, wait
        )
        drop_resume_request(session.id)
        # The conversation goes on, so it is not one before the present one.
        before = handovers.previous.get(session.id)
        if before and before[-1] == str(session_transcript(session)):
            before.pop()
        handover_progress[session.id] = HANDOVER_DONE
        handovers.fresh.discard(session.id)
        handovers.asked_at.pop(session.id, None)
        deliver(agent_message("handover_failed", session.id, session.name, ""), config.push)
        return True

    def cache_entry(cache: CacheState | None) -> dict[str, float | str] | None:
        """When the cache expires (the page counts down itself) and how long before that its age
        turns amber."""
        if cache is None:
            return None
        warning = config.cache.warning_minutes * SECONDS_PER_MINUTE
        return {**asdict(cache), "warning_seconds": warning}

    # The agents' switches, shared by every device and kept across restarts (see switches.py).
    switches = read_switches()
    saved_switches = switches.copy()

    def save_switches() -> None:
        """Written only when something changed."""
        nonlocal saved_switches
        if switches != saved_switches:
            write_switches(switches)
            saved_switches = switches.copy()

    def reset_switches(session_id: str) -> None:
        """Back to the defaults, for a new agent (one that starts, not one that is restarted)."""
        switches.drop(session_id)
        save_switches()

    def keep_warm_max_pings() -> int:
        return SharedSettings.model_validate(read_settings()).keep_warm_max_pings

    def keep_warm_entry(session: AgentSession) -> dict[str, Any]:
        profile = config.agents.get(session.profile)
        progress = keep_warm_progress.get(session.id)
        return {
            "available": profile is not None and profile.keep_warm is not None,
            "enabled": session.id in switches.keep_warm,
            "pings": progress.pings if progress else 0,
            "max_pings": keep_warm_max_pings(),
        }

    def auto_yes_entry(session: AgentSession) -> dict[str, Any]:
        profile = config.agents.get(session.profile)
        return {
            "available": profile is not None and profile.permission is not None,
            "enabled": session.id in switches.auto_yes,
            "always_ask": config.approvals.always_ask_commands,
            # How the answers view learns of a new one: the transcript grows only once the tool ran.
            "last_given": given[-1].time if (given := auto_yes_given.get(session.id)) else None,
        }

    def model_ttl_seconds(command: list[str]) -> int | None:
        """How long the server keeps the model loaded; None for good (prints nothing)."""
        printed = cached_profile_command(command).strip()
        if not printed:
            return None
        if not printed.isdecimal():
            raise ProfileCommandError(f"{' '.join(command)}: no number of seconds: {printed}")
        return int(printed)

    def model_cache(command: list[str], transcript: Path) -> CacheState | None:
        """A local model is warm for the server's ttl after its last answer: the transcript
        tells of no prompt cache there. A failing ttl command leaves this agent without a window,
        the list of the others stays (as with card_levels)."""
        try:
            ttl = model_ttl_seconds(command)
        except ProfileCommandError:
            return None
        answered = last_answer(transcript)
        if ttl is None or answered is None:
            return None
        return CacheState(last_request=answered, window_seconds=ttl, kind="model")

    def queued_messages(session: AgentSession) -> list[Interjection]:
        transcript = session_transcript(session)
        return [] if transcript is None else waiting_messages(transcript)

    def local_model_command(session: AgentSession) -> list[str] | None:
        """The command that tells how long the server keeps the agent's local model loaded; None
        where the agent has a prompt cache instead."""
        profile = config.agents.get(session.profile)
        if profile is not None and profile.model_ttl_command and session.chosen_model:
            return model_command(profile.model_ttl_command, session.chosen_model)
        return None

    def agent_cache(session: AgentSession) -> CacheState | None:
        transcript = session_transcript(session)
        if transcript is None:
            return None
        command = local_model_command(session)
        if command is not None:
            return model_cache(command, transcript)
        return cache_state(transcript)

    def context_uncached(session: AgentSession) -> bool:
        """The context was compacted since the agent's last answer, so its prompt cache holds
        nothing of it. A local model stays loaded through a compaction: nothing to write."""
        transcript = session_transcript(session)
        if transcript is None or local_model_command(session) is not None:
            return False
        return compacted_since_answer(transcript)

    def can_take_handover(session: AgentSession) -> bool:
        """Typing reaches the agent's input, not a prompt that waits for an answer (the text
        and its Enter would answer it), nor a compaction. Claude's questions to the user and its
        plan approval come as permission requests too (AskUserQuestion, ExitPlanMode; seen with
        Claude Code 2.1.308)."""
        running = session.running and not session_compacting(session)
        return running and not asks(session)

    def check_handovers() -> None:
        auto = read_handover_switches().auto
        listed = sessions.list()
        for session_id in handover_progress.keys() - {s.id for s in listed}:
            del handover_progress[session_id]
            drop_resume_request(session_id)
        early_handovers.intersection_update(handover_progress)
        handovers.fresh.intersection_update(handover_progress)
        for session_id in handovers.previous.keys() - {s.id for s in listed if s.running}:
            del handovers.previous[session_id]
        for session_id in handovers.asked_at.keys() - handovers.fresh:
            del handovers.asked_at[session_id]
        for session in listed:
            # Handed over to a fresh session: on until the new conversation has its request,
            # whatever its context reports meanwhile.
            progress = handover_progress.get(session.id)
            if session.id in handovers.fresh and progress == HANDOVER_INTERRUPTING:
                if session.running and not session_busy(session):
                    fresh_handover_ready(session)
                continue
            if session.id in handovers.fresh and progress in (HANDOVER_DONE, HANDOVER_CLEARED):
                if progress == HANDOVER_CLEARED and give_up_overdue_handover(session):
                    continue
                if session.running and can_take_handover(session):
                    hand_over_to_fresh_session(session, progress)
                continue
            asked_at = handovers.asked_at.get(session.id)
            writing = progress in (HANDOVER_ASKED, HANDOVER_WORKING)
            if (
                writing
                and asked_at is not None
                and handover_written(session.path, asked_at, time.time())
            ):
                if session.running and can_take_handover(session):
                    interrupt_after_handover(session)
                continue
            # Claude Code reports no usage at times (a new turn before its first answer): not known
            # is not "small again", so the course stays as it is instead of starting anew and asking
            # the same filling a second time.
            if session.running and context_percent(session) is None:
                continue
            advice = advise(session, config.handover)
            if not advice.recommended:
                # Below the advice share only a handover asked for by hand runs; done, it stays
                # until the user's next input. Anything else ended with a compaction, a new start
                # or the session: the next filling is asked for again.
                if not runs_below_advice(session):
                    handover_progress.pop(session.id, None)
                    early_handovers.discard(session.id)
                continue
            progress = handover_progress.get(session.id)
            if progress in (HANDOVER_ASKED, HANDOVER_WORKING):
                follow_handover(session, progress)
            elif progress in (HANDOVER_DONE, HANDOVER_RESUMED):
                continue
            elif auto:
                if advice.due and can_take_handover(session):
                    ask_for_handover(session)
            elif progress is None:
                handover_progress[session.id] = HANDOVER_ADVISED
                deliver(agent_message("handover", session.id, session.name, ""), config.push)
        save_handovers()

    def runs_below_advice(session: AgentSession) -> bool:
        """Follows a handover asked for by hand below the advice share; False once it is over."""
        progress = handover_progress.get(session.id)
        if not session.running or session.id not in early_handovers:
            return False
        if progress in (HANDOVER_ASKED, HANDOVER_WORKING):
            follow_handover(session, progress)
            return True
        return progress == HANDOVER_DONE and not session_busy(session)

    def follow_handover(session: AgentSession, progress: str) -> None:
        followed = follow_course(progress, session_busy(session))
        handover_progress[session.id] = followed
        if followed == HANDOVER_DONE and progress != HANDOVER_DONE:
            message = agent_message("handover_done", session.id, session.name, "")
            deliver(message, config.push)

    # The local sessions the card gate turned away (see card_gate.py); its listener runs in this
    # process.
    turned_away = TurnedAway()
    # When GPU-Orc was last asked for a waiting session (by clock()).
    cards_asked: dict[str, float] = {}

    def cards_are_free(backend_name: str) -> bool:
        """Whether GPU-Orc answers without a hold; raises when it cannot be asked."""
        backend = (config.backends or {})[backend_name]
        assert backend.gpu_orc is not None
        base_url = reachable_base_url(backend, resolve_key(backend), fetch_json)
        return held(backend.gpu_orc, base_url) is None

    def wake_waiting_sessions() -> None:
        """Type the resume prompt into each session the gate turned away once the hold has ended."""
        assert config.card_gate is not None
        for session_id, turned in turned_away.waiting().items():
            session = sessions.by_id(session_id)
            if session is None or not session.running:
                turned_away.clear(session_id)
                cards_asked.pop(session_id, None)
                continue
            # Typing into a working session would queue the text behind its failing request.
            if must_wait(session):
                continue
            now = clock()
            if now - cards_asked.get(session_id, 0.0) < config.card_gate.check_seconds:
                continue
            cards_asked[session_id] = now
            try:
                free = cards_are_free(turned.backend)
            except (BackendError, GpuOrcError, OSError, ValueError, KeyError, TypeError) as error:
                # Not knowing is no reason to wake it: it stays waiting and is asked again.
                logger.warning("card gate: GPU-Orc of %s not asked: %s", turned.backend, error)
                continue
            if not free:
                continue
            logger.info("card gate: the cards are free, waking %s", session_id)
            type_line(session_id, config.card_gate.resume_prompt)
            turned_away.clear(session_id)
            cards_asked.pop(session_id, None)

    def waiting_for_cards(session_id: str) -> dict[str, str] | None:
        turned = turned_away.waiting().get(session_id)
        return {"reason": turned.reason, "since": turned.at.isoformat()} if turned else None

    # Where each agent's keep-warm prompts of the current rest stand (see keepwarm.py).
    keep_warm_progress: dict[str, keepwarm.KeepWarmProgress] = {}

    def check_keep_warm() -> None:
        listed = sessions.list()
        # An agent whose session has ended takes its switches with it.
        running = {s.id for s in listed if s.running}
        switches.keep_only(running)
        save_switches()
        for session_id in keep_warm_progress.keys() - {s.id for s in listed}:
            del keep_warm_progress[session_id]
        max_pings = keep_warm_max_pings()
        for session in listed:
            profile = config.agents.get(session.profile)
            keep_warm = profile.keep_warm if profile else None
            if keep_warm is None or not session.running:
                keep_warm_progress.pop(session.id, None)
                continue
            busy = session_busy(session)
            progress = keep_warm_progress.get(session.id)
            if progress is not None:
                # A resting agent shrinking its context by itself is no input of the user: the
                # count goes on.
                progress = progress.follow(busy and not session_compacting(session))
                if progress is None:
                    del keep_warm_progress[session.id]
                else:
                    keep_warm_progress[session.id] = progress
            # Our own prompt still being answered, the agent working, or a handover just asked
            # for (it warms the cache itself): wait.
            if (
                busy
                or awaits_answer(session.id)
                or (progress is not None and not progress.answered)
            ):
                continue
            if handover_progress.get(session.id) == HANDOVER_ASKED:
                continue
            pings = progress.pings if progress else 0
            if session.id in switches.keep_warm and keepwarm.due(
                keep_warm,
                agent_cache(session),
                clock(),
                pings,
                max_pings,
                uncached=context_uncached(session),
            ):
                type_line(session.id, keep_warm.prompt)
                keep_warm_progress[session.id] = keepwarm.KeepWarmProgress.typed(pings + 1)

    def plan_limit_resumes() -> None:
        """Resume agents stopped by their usage limit once it is reset, as far as their quota
        source knows the reset yet."""
        for session_id in take_limited():
            session = sessions.by_id(session_id)
            profile = config.agents.get(session.profile) if session else None
            if session is None or profile is None or profile.quota is None:
                continue
            now = clock()
            reset = next_reset(QUOTA_SOURCES[profile.quota](now), now)
            if reset is None:
                continue
            resume = config.limit_resume
            add_scheduled(session.id, resume.prompt, reset + resume.delay_seconds, Reason.LIMIT)

    def deliver_scheduled() -> None:
        """Type due prompts into their agents, each as soon as its agent is idle."""
        now = clock()
        for prompt in read_scheduled():
            if prompt.at > now:
                break
            session = sessions.by_id(prompt.session)
            if session is not None and session.running and must_wait(session):
                continue
            remove_scheduled(prompt.id)
            if session is None:
                continue
            if session.running:
                type_line(session.id, prompt.text)
            else:
                message = agent_message("unsent", session.id, session.name, prompt.text)
                deliver(message, config.push)

    # How many looks in a row found the screen to contradict the agent's recorded activity (see
    # shows_no_work, shows_work_again).
    contradicting_looks: dict[str, int] = {}
    # Each running agent's activity as last seen here: every change goes to the log, with what
    # made it, so a spinner that went missing can be traced.
    activity_seen: dict[str, str | None] = {}
    # When an agent was last found resting without its answer having begun (see shows_no_work):
    # Claude leaves no trace of such a stop in the conversation, so the answers view goes by this.
    stopped_early: dict[str, float] = {}

    def note_activity(session: AgentSession, cause: str) -> None:
        now = session_activity(session)
        if session.id in activity_seen and activity_seen[session.id] != now:
            logger.info("%s: %s -> %s (%s)", session.id, activity_seen[session.id], now, cause)
        activity_seen[session.id] = now

    def end_interrupted_answers() -> None:
        waiting = {request.session for request in open_requests()}
        listed = sessions.list()
        for session_id in activity_seen.keys() - {s.id for s in listed if s.running}:
            del activity_seen[session_id]
            stopped_early.pop(session_id, None)
            taken_back.pop(session_id, None)
        for session in listed:
            if not session.running:
                continue
            # Changed since the last look by the agent's hooks (or another part of this server).
            note_activity(session, "reported")
            if end_interrupted_answer(session):
                note_activity(session, "stop mark in the transcript")
            # The request back in the field says it too, sooner and surer than the looks below.
            if session_busy(session) and session.id not in waiting and take_back(session):
                store_activity(session.id, busy=False)
                stopped_early[session.id] = clock()
                note_activity(session, "request back in the input field")
                contradicting_looks.pop(session.id, None)
                continue
            profile = config.agents.get(session.profile)
            if profile is None or profile.working_line is None or session.id in waiting:
                contradicting_looks.pop(session.id, None)
                continue
            screen = functools.partial(sessions.text, session.id, 0)
            now = clock()
            signs = profile.working_line, profile.working_footer, profile.scrolled_line
            seen = shows_no_work(session, screen, *signs, now)
            work_again = seen is None and shows_work_again(session, screen, *signs, now)
            if seen is None and not work_again:
                contradicting_looks.pop(session.id, None)
                continue
            # One look may catch the agent while it draws its screen anew: only several in a
            # row count.
            contradicting_looks[session.id] = contradicting_looks.get(session.id, 0) + 1
            if contradicting_looks[session.id] < WORK_CHANGE_LOOKS:
                continue
            del contradicting_looks[session.id]
            if seen is None:
                store_activity(session.id, busy=True)
                note_activity(session, "work on the screen")
                continue
            store_activity(session.id, busy=False)
            stopped_early[session.id] = now
            note_activity(session, "no work on the screen")
            # What it showed, to tell a stop before the answer from a screen misread.
            shown = "\n".join(line for line in seen if line.strip())
            logger.info(
                "%s: no work on the screen, resting again; above the input:\n%s",
                session.id,
                shown[-SCREEN_LOG_CHARS:],
            )

    # Whether each running agent lists subagents or workflows below its input field, as last seen
    # (see context.shows_subagents), and the looks in a row that found none while it was thought to.
    subagents_working: dict[str, bool] = {}
    subagents_missed_looks: dict[str, int] = {}

    def look_for_subagents() -> None:
        listed = sessions.list()
        running = {s.id for s in listed if s.running}
        for known in (subagents_working, subagents_missed_looks):
            for session_id in known.keys() - running:
                del known[session_id]
        for session in listed:
            profile = config.agents.get(session.profile)
            if not session.running or profile is None or profile.subagents_line is None:
                continue
            screen = functools.partial(sessions.text, session.id, 0)
            subagents_working[session.id], subagents_missed_looks[session.id] = (
                subagents_after_look(
                    shows_subagents(screen, profile.subagents_line),
                    subagents_working.get(session.id, False),
                    subagents_missed_looks.get(session.id, 0),
                    WORK_CHANGE_LOOKS,
                )
            )

    dialogs: dict[str, OpenDialog] = {}

    def look_for_dialog(session: AgentSession) -> bool:
        """Note the dialog the agent shows; whether that changed."""
        text = dialog_text(session)
        known = dialogs.get(session.id)
        if text is None:
            return dialogs.pop(session.id, None) is not None
        if known is None:
            dialogs[session.id] = OpenDialog(uuid.uuid4().hex, text, clock())
            return True
        changed, known.text = known.text != text, text
        if changed:
            # Another dialog than the answered one.
            known.answered = None
        return changed

    def dialog_answered(session: AgentSession) -> None:
        """The dialog on the screen has its answer: the card of its request was enough."""
        look_for_dialog(session)
        if dialog := dialogs.get(session.id):
            dialog.answered = clock()

    def dialog_entry(
        session: AgentSession, requests: list[ApprovalRequest]
    ) -> dict[str, Any] | None:
        """The dialog to show for the agent: none a permission request stands or stood for."""
        dialog = dialogs.get(session.id)
        if dialog is None or blocking_requests(session, requests):
            return None
        if dialog.answered is not None and clock() - dialog.answered < DIALOG_ANSWERED_SECONDS:
            return None
        return {"id": dialog.id, "text": dialog.text, "since": dialog.since}

    def look_for_dialogs() -> bool:
        listed = sessions.list()
        changed = False
        for session_id in dialogs.keys() - {s.id for s in listed if s.running}:
            del dialogs[session_id]
            changed = True
        for session in listed:
            changed = look_for_dialog(session) or changed
            dialog = dialogs.get(session.id)
            if dialog is None or dialog.told or clock() - dialog.since < DIALOG_NOTIFY_SECONDS:
                continue
            # A permission request has notified on its own.
            if not has_open_request(session.id):
                message = agent_message("waiting", session.id, session.name, dialog.text)
                deliver(message, config.push)
            dialog.told = True
        return changed

    # When the requests of agents that answer themselves get their yes, by request.
    auto_yes_due: dict[str, float] = {}

    def answer_by_switch(requests: list[ApprovalRequest]) -> None:
        """Counts down the requests of agents whose switch says yes, and says it when it is time."""
        counting = {
            request.id: request
            for request in requests
            if request.session in switches.auto_yes
            and auto_yes_refusal(request, config.approvals.always_ask_commands) is None
        }
        for request_id in auto_yes_due.keys() - counting.keys():
            auto_yes_due.pop(request_id, None)
        seconds = SharedSettings.model_validate(read_settings()).auto_yes_seconds
        for request in counting.values():
            if clock() < auto_yes_due.setdefault(request.id, clock() + seconds):
                continue
            session = sessions.by_id(request.session)
            if session is None:
                continue
            if request.agent is None:
                dialog_answered(session)
            # Answered in the terminal at this very moment: nothing is left to decide.
            with contextlib.suppress(ApprovalNotFoundError):
                decide(request, allow=True)
                logger.info(
                    "%s: automatic yes to %s: %s", session.id, request.tool, request.subject
                )
                given = [*auto_yes_given.get(session.id, []), auto_yes_to(request)]
                auto_yes_given[session.id] = given[-MAX_AUTO_YES_KEPT:]
                write_auto_yes_given(auto_yes_given)

    approval_changes = ChangeNotifier()
    host_changes = ChangeNotifier()
    host_states: dict[str, HostState] = {}
    host_states_known = asyncio.Event()
    # Set when a tunnel ended: the machine may be gone, so the next look need not wait its turn.
    look_at_hosts = asyncio.Event()

    async def watch_hosts() -> None:
        """Looks at the other machines once for all pages and tells them when one changed. They are
        asked at the same time, so a machine that is off costs the short time-out only once."""
        links = list(host_links.values())
        while True:
            states = await asyncio.gather(*(link.state() for link in links))
            current = {link.name: state for link, state in zip(links, states, strict=True)}
            changed = current != host_states
            host_states.clear()
            host_states.update(current)
            host_states_known.set()
            if changed:
                host_changes.notify()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(look_at_hosts.wait(), HOST_CHECK_SECONDS)
            look_at_hosts.clear()

    async def relay_host_messages() -> None:
        """The devices subscribe here, so the messages of the other machines' agents are sent
        from here (push.py): fetched from each machine that answers, from when it was reached."""
        after: dict[str, int | None] = dict.fromkeys(host_links)
        while True:
            for link in host_links.values():
                if host_states.get(link.name) != "online":
                    continue
                try:
                    after[link.name], messages = await link.outbox(after[link.name])
                except HostUnreachableError:
                    # Gone since it was last looked at: asked again from the same time.
                    continue
                for message in messages:
                    with_host = {**message, "host": link.name}
                    await asyncio.to_thread(send_to_all, with_host, config.push)
            await asyncio.sleep(HOST_CHECK_SECONDS)

    # Told when a setting changed here that the other machines apply to their agents themselves.
    machine_settings_changes = ChangeNotifier()

    async def mirror_settings() -> None:
        """The user's settings are kept here, but each machine applies some of them to its own
        agents (keep-warm, handovers) as stored on it: they go to every machine whenever they
        change and whenever it is reached again."""
        listener = machine_settings_changes.subscribe()
        mirrored: set[str] = set()
        try:
            while True:
                for link in host_links.values():
                    if host_states.get(link.name) != "online":
                        mirrored.discard(link.name)
                    elif link.name not in mirrored:
                        with contextlib.suppress(HostUnreachableError):
                            await mirror_to(link)
                            mirrored.add(link.name)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(listener[1].get(), HOST_CHECK_SECONDS)
                    mirrored.clear()
        finally:
            machine_settings_changes.unsubscribe(listener)

    async def exchange_catalogs() -> None:
        """The model catalogs go both ways over the tunnels (catalog.py): this machine's to each
        machine it reaches, each one's to here, as soon as it is reached and then every
        CATALOG_SECONDS. An empty catalog (a machine reads no backend itself) is not passed on."""
        exchanged: dict[str, float] = {}
        while True:
            now = time.monotonic()
            due = []
            for link in host_links.values():
                if host_states.get(link.name) != "online":
                    exchanged.pop(link.name, None)
                elif link.name not in exchanged or now - exchanged[link.name] >= CATALOG_SECONDS:
                    # Not "now - CATALOG_SECONDS" as a default: in floating point the difference can
                    # come out a hair short, and a machine never exchanged with would never be due.
                    due.append(link)
            if due:
                own = await asyncio.to_thread(served_catalog, config, date.today())
                for link in due:
                    with contextlib.suppress(HostUnreachableError):
                        await exchange_catalog(link, own)
                        exchanged[link.name] = now
            await asyncio.sleep(HOST_CHECK_SECONDS)

    async def exchange_catalog(link: HostLink, own: dict[str, CatalogBackend]) -> None:
        if own:
            body = {name: backend.model_dump(exclude_none=True) for name, backend in own.items()}
            await link.send("PUT", f"api/catalogs/{machine_name()}", {"backends": body})
        theirs = await link.get_json("api/catalog")
        try:
            received = CatalogRequest.model_validate(theirs)
            if received.backends:
                await asyncio.to_thread(store_catalog, theirs["machine"], received.backends)
        except (KeyError, TypeError, ValidationError, UnknownMachineError) as error:
            # Another version or a broken answer: the others still get theirs, and it is told.
            logger.warning("host %s: its catalog cannot be taken: %s", link.name, error)

    async def mirror_to(link: HostLink) -> None:
        settings = SharedSettings.model_validate(read_settings()).model_dump()
        await link.send("PATCH", "api/settings", settings)
        handover = read_handover_switches()
        await link.send("PUT", "api/handover", {"auto": handover.auto, "fresh": handover.fresh})

    async def watch_approvals() -> None:
        """The hooks are processes of their own and write the requests as files: the server looks
        at them and tells the pages when the open ones changed."""

        def look() -> tuple[set[str], set[str]]:
            requests = open_requests()
            answer_by_switch(requests)
            return {request.id for request in requests}, set(auto_yes_due)

        known: tuple[set[str], set[str]] = (set(), set())
        while True:
            await asyncio.sleep(APPROVAL_CHECK_SECONDS)
            try:
                current = await asyncio.to_thread(look)
            except Exception:
                # An agent may end at this moment; the next look is half a second away.
                logger.exception("looking for permission requests failed")
                continue
            if current != known:
                known = current
                approval_changes.notify()

    async def watch_agents() -> None:
        while True:
            await asyncio.sleep(AGENT_CHECK_SECONDS)
            try:
                # Off the event loop: switching in place waits a few seconds (effort.py).
                await asyncio.to_thread(apply_pending_efforts)
            except Exception:
                # Keep watching the other sessions; this one is dropped and logged.
                logger.exception("applying a pending effort change failed")
                pending_effort.clear()
            try:
                await asyncio.to_thread(apply_pending_models)
            except Exception:
                logger.exception("applying a pending model change failed")
                pending_model.clear()
            try:
                await asyncio.to_thread(end_interrupted_answers)
            except Exception:
                logger.exception("looking for stopped answers failed")
            try:
                await asyncio.to_thread(look_for_subagents)
            except Exception:
                logger.exception("looking for subagents failed")
            try:
                if await asyncio.to_thread(look_for_dialogs):
                    approval_changes.notify()
            except Exception:
                logger.exception("looking for dialogs failed")
            try:
                await asyncio.to_thread(check_handovers)
            except Exception:
                logger.exception("checking for handovers failed")
            try:
                await asyncio.to_thread(check_keep_warm)
            except Exception:
                logger.exception("keeping the caches warm failed")
            try:
                await asyncio.to_thread(plan_limit_resumes)
                await asyncio.to_thread(deliver_scheduled)
            except Exception:
                logger.exception("handling scheduled prompts failed")
            if config.card_gate is not None:
                try:
                    await asyncio.to_thread(wake_waiting_sessions)
                except Exception:
                    logger.exception("waking the sessions waiting for the cards failed")

    # The other machines: a tunnel to each (run in the background) and the socket it ends in.
    host_links = {
        name: HostLink(name, state_dir() / "run" / f"host-{name}.sock", host)
        for name, host in (config.hosts or {}).items()
    }

    gate_server = create_gate_server(config, turned_away) if config.card_gate else None
    # Only for a machine whose backends name a GPU-Orc: there is nobody to report to otherwise.
    has_gpu_orc = any(b.gpu_orc is not None for b in (config.backends or {}).values())
    work_reporter = (
        WorkReporter(config, fetch_json, sessions.list, lambda: turned_away.waiting().keys())
        if has_gpu_orc
        else None
    )
    # Needs the block that holds the text as well.
    hold_end_notice = (
        HoldEndNotice(
            config,
            config.hold_end_notice,
            fetch_json,
            # An agent that waits for an answer is told at a later beat.
            lambda: [s for s in sessions.list() if not awaits_answer(s.id)],
            type_line,
        )
        if has_gpu_orc and config.hold_end_notice
        else None
    )

    def takes_usage_notice(session: AgentSession) -> bool:
        """Only an agent on the Claude account that works right now: a notice must not wake a
        resting one, which would read its whole context anew."""
        profile = config.agents.get(session.profile)
        if not session.running or profile is None or profile.quota is None:
            return False
        return session_busy(session) and not awaits_answer(session.id)

    def push_usage(kind: str, labels: str, text: str) -> None:
        deliver(agent_message(kind, "", labels, text), config.push)

    usage_watcher = (
        UsageWatcher(
            config.usage,
            config_dir() / RESETS_FILE,
            sessions.list,
            takes_usage_notice,
            type_line,
            push_usage,
        )
        if config.usage
        else None
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        gate = asyncio.create_task(gate_server.serve()) if gate_server else None
        watcher = asyncio.create_task(watch_agents())
        approvals = asyncio.create_task(watch_approvals())
        hosts = asyncio.create_task(watch_hosts())
        relay = asyncio.create_task(relay_host_messages())
        mirror = asyncio.create_task(mirror_settings())
        catalogs = asyncio.create_task(exchange_catalogs())
        work = asyncio.create_task(work_reporter.run()) if work_reporter else None
        end_notice = asyncio.create_task(hold_end_notice.run()) if hold_end_notice else None
        usage = asyncio.create_task(usage_watcher.run()) if usage_watcher else None
        tunnels = [
            asyncio.create_task(keep_tunnel_open(host_links[name], look_at_hosts.set))
            for name in host_links
        ]
        yield
        watcher.cancel()
        approvals.cancel()
        hosts.cancel()
        relay.cancel()
        mirror.cancel()
        catalogs.cancel()
        if end_notice is not None:
            end_notice.cancel()
        if usage is not None:
            usage.cancel()
        for tunnel in tunnels:
            tunnel.cancel()
        if work is not None:
            # Awaited: it ends the leases at GPU-Orc on its way out.
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
        await asyncio.gather(*tunnels, return_exceptions=True)
        for link in host_links.values():
            await link.close()
        if gate_server is not None and gate is not None:
            gate_server.should_exit = True
            await gate

    app = FastAPI(
        title="Agent-Orc", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    # Set as the server stops (cli.Server): the live streams end, instead of being waited for.
    stopping = asyncio.Event()
    app.state.stopping = stopping
    app.state.turned_away = turned_away

    for error_type, status_code in ERROR_STATUS.items():
        app.add_exception_handler(error_type, _error_handler(status_code))
    app.add_exception_handler(speech_service.SpeechServiceError, _speech_service_error)

    def require_login(request: Request) -> None:
        if not is_logged_in(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED)

    def is_logged_in(token: str | None) -> bool:
        if signer is None:
            return True
        return token is not None and signer.is_valid(token)

    def check_password(password: str) -> None:
        if credentials is None or guard is None:
            return
        locked = guard.seconds_locked()
        if locked > 0:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, headers={"Retry-After": str(int(locked) + 1)}
            )
        if not verify_password(password, credentials.password_hash):
            guard.record_failure()
            raise HTTPException(status.HTTP_401_UNAUTHORIZED)
        guard.record_success()

    def ensure_no_session_inside(path: Path) -> None:
        for session in sessions.list():
            if session.path.is_relative_to(path):
                raise FolderBusyError(str(session.path))

    def validate_effort(profile_name: str, reasoning: Reasoning, model: str | None) -> None:
        """An agent accepts only the levels (and ultracode) its profile, or its model, offers."""
        profile = config.agents.get(profile_name)
        effort = profile.effort if profile else None
        levels = effort_levels(profile_name, model)
        # An agent with levels always gets one of them; one without gets none.
        valid = reasoning.effort is None if not levels else reasoning.effort in levels
        if not valid:
            raise InvalidEffortError(str(reasoning.effort))
        if reasoning.ultracode and not (effort and effort.ultracode):
            raise InvalidEffortError("ultracode")

    def store_effort(
        profile_name: str, session_id: str, reasoning: Reasoning, model: str | None
    ) -> None:
        validate_effort(profile_name, reasoning, model)
        profile = config.agents.get(profile_name)
        if profile and profile.effort:
            store_agent_reasoning(session_id, reasoning)

    def agent_reasoning(profile_name: str, session_id: str) -> Reasoning:
        profile = config.agents.get(profile_name)
        if profile is None or profile.effort is None:
            return Reasoning(effort=None, ultracode=False)
        stored = read_agent_reasoning(session_id)
        if stored is None:
            return Reasoning(effort=profile.effort.default, ultracode=False)
        # An agent without a level of its own (a model that takes none) has the configured one.
        effort = stored.effort if stored.effort is not None else profile.effort.default
        return Reasoning(effort=effort, ultracode=stored.ultracode)

    def scope_state() -> dict[str, Any]:
        return {
            "root": str(scope.root),
            "base_dir": str(scope.base_dir),
            "seconds_unlocked": scope.seconds_unlocked(),
            "unlock_minutes": config.files.unlock_minutes,
            # A machine controlled over SSH has no login to confirm with.
            "password_required": credentials is not None,
        }

    if signer is not None:
        cookie_secure = config.server.cookie_secure
        assert cookie_secure is not None

        @app.post("/api/login", status_code=status.HTTP_204_NO_CONTENT)
        def login(body: PasswordRequest, response: Response) -> None:
            check_password(body.password)
            response.set_cookie(
                SESSION_COOKIE,
                signer.issue(),
                max_age=config.auth.session_days * SECONDS_PER_DAY,
                httponly=True,
                secure=cookie_secure,
                samesite="strict",
            )

    @app.post("/api/logout", status_code=status.HTTP_204_NO_CONTENT)
    def logout(response: Response) -> None:
        response.delete_cookie(SESSION_COOKIE)

    authenticated = [Depends(require_login)]

    @app.get("/api/me", dependencies=authenticated)
    def me() -> dict[str, bool | str]:
        return {"authenticated": True, "version": __version__}

    @app.get("/api/scope", dependencies=authenticated)
    def get_scope() -> dict[str, Any]:
        return scope_state()

    @app.post("/api/scope/unlock", dependencies=authenticated)
    def unlock(body: PasswordRequest) -> dict[str, Any]:
        check_password(body.password)
        scope.unlock()
        return scope_state()

    @app.put("/api/scope/base-dir", dependencies=authenticated)
    def set_base_dir(body: BaseDirRequest) -> dict[str, Any]:
        """Where files and new agents begin; confirmed with the password, as it widens what the
        file manager reaches."""
        check_password(body.password)
        scope.change_base_dir(Path(body.path).expanduser())
        write_base_dir(scope.base_dir)
        return scope_state()

    @app.post("/api/scope/lock", dependencies=authenticated)
    def lock() -> dict[str, Any]:
        scope.lock()
        return scope_state()

    @app.get("/api/agents", dependencies=authenticated)
    def agents() -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "label": p.label,
                "effort_levels": p.effort.levels if p.effort else [],
                "ultracode": bool(p.effort and p.effort.ultracode),
                # Switches its reasoning in place, without a restart.
                "effort_live": bool(p.effort and p.effort.live),
                "model_live": p.model_live is not None,
                "context_actions": [
                    action for action, command in context_commands(p).items() if command is not None
                ],
                "permission_modes": p.permission.modes if p.permission else [],
                "terminal": p.terminal,
                # Where it keeps its conversations; profiles with the same one continue each
                # other's (a switch between them resumes), None: it keeps none to resume.
                "conversations": p.conversations.source if p.conversations else None,
                # Offers a choice of models at start (GET /api/agents/{name}/models).
                "models": p.models is not None,
                "hint": p.hint,
            }
            for name, p in config.agents.items()
        ]

    @app.get("/api/agents/{name}/models", dependencies=authenticated)
    def agent_models(name: str) -> list[ModelChoice]:
        return profile_models(name)

    @app.get("/api/agents/{name}/levels", dependencies=authenticated)
    def agent_levels(name: str, model: str | None = None) -> list[str]:
        """The levels the agent takes with this model; empty: no level at all."""
        return effort_levels(name, model)

    @app.get("/api/terminal", dependencies=authenticated)
    def terminal_settings() -> dict[str, Any]:
        """The extra keys as arranged by the user (for every device), else the config's."""
        arranged = read_extra_keys()
        keys = (
            config.terminal.keys
            if arranged is None
            else [[TerminalKey.model_validate(key) for key in row] for row in arranged]
        )
        return {
            **config.terminal.model_dump(),
            "keys": [[key.model_dump() for key in row] for row in keys],
            "keys_arranged": arranged is not None,
        }

    @app.put(
        "/api/terminal/keys", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def arrange_keys(rows: list[list[TerminalKey]]) -> None:
        write_extra_keys([[key.model_dump() for key in row] for row in rows])

    @app.delete(
        "/api/terminal/keys", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def reset_keys() -> None:
        """Back to the config's keys."""
        reset_extra_keys()

    @app.get("/api/card-order", dependencies=authenticated)
    def card_order() -> list[str]:
        """Kept on the server, so the arrangement is the same on every device."""
        return read_card_order()

    @app.put("/api/card-order", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT)
    def arrange_cards(body: CardOrderRequest) -> None:
        write_card_order(body.folders)

    workspace_changes = ChangeNotifier()

    @app.get("/api/workspaces/events", dependencies=authenticated)
    async def workspace_events() -> StreamingResponse:
        """A message whenever a workspace changed, on any device."""
        return event_stream(workspace_changes.stream(), stopping)

    @app.get("/api/workspaces", dependencies=authenticated)
    def workspaces() -> WorkspaceSet:
        """All workspaces, kept on the server so every device and browser tab shows the same."""
        stored = read_workspaces()
        living = {session.id for session in sessions.list()}
        shown = {name: keep_living_agents(workspace, living) for name, workspace in stored.items()}
        unnamed = shown.get(UNNAMED_WORKSPACE, empty_workspace())
        return WorkspaceSet(
            unnamed=Workspace(**add_unassigned_agents(shown, living, unnamed)),
            named={
                name: Workspace(**workspace)
                for name, workspace in shown.items()
                if name != UNNAMED_WORKSPACE
            },
        )

    @app.put(
        "/api/workspaces/{name}", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def store_workspace(name: str, body: Workspace) -> None:
        with changing_workspaces() as stored:
            place_workspace(stored, name, body.model_dump())
        workspace_changes.notify()

    @app.put(
        "/api/unnamed-workspace", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def store_unnamed_workspace(body: Workspace) -> None:
        with changing_workspaces() as stored:
            place_workspace(stored, UNNAMED_WORKSPACE, body.model_dump())
        workspace_changes.notify()

    def check_workspace(workspace: str) -> None:
        if workspace != UNNAMED_WORKSPACE and workspace not in read_workspaces():
            raise UnknownWorkspaceError(workspace)

    def assign_workspace(session_id: str, workspace: str) -> None:
        with changing_workspaces() as stored:
            assign_agent(stored, workspace, session_id)
        workspace_changes.notify()

    @app.put(
        "/api/sessions/{session_id}/workspace",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def move_session(session_id: str, body: AssignWorkspaceRequest) -> None:
        """Move an agent to a workspace; the server keeps the assignment, every device shows it."""
        if sessions.by_id(session_id) is None:
            raise SessionNotFoundError(session_id)
        check_workspace(body.workspace)
        assign_workspace(session_id, body.workspace)

    notebook_changes = ChangeNotifier()

    @app.get("/api/notebooks/events", dependencies=authenticated)
    async def notebook_events() -> StreamingResponse:
        """A message whenever a notebook changed, on any device."""
        return event_stream(notebook_changes.stream(), stopping)

    @app.get("/api/notebooks", dependencies=authenticated)
    def notebooks() -> dict[str, Notebook]:
        """All notebooks, kept on the server so every device shows the same."""
        return {name: Notebook(**notebook) for name, notebook in read_notebooks().items()}

    @app.put(
        "/api/notebooks/{name}", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def store_notebook(name: str, body: Notebook) -> None:
        """Stores the whole notebook, creating it at the end of the tabs if it is new."""
        with changing_notes() as (stored, _):
            stored[name] = body.model_dump()
        notebook_changes.notify()

    @app.put(
        "/api/notebooks/{name}/name",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def rename_notebook_route(name: str, body: NotebookNameRequest) -> None:
        with changing_notes() as (stored, _):
            if name not in stored:
                raise UnknownNotebookError(name)
            if body.name != name and body.name in stored:
                raise NotebookExistsError(body.name)
            renamed = rename_notebook(stored, name, body.name)
            stored.clear()
            stored.update(renamed)
        notebook_changes.notify()

    @app.delete(
        "/api/notebooks/{name}", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def delete_notebook(name: str) -> None:
        """Into the notes' trash, like a folder or a note."""
        with changing_notes() as (stored, trash):
            trash_notebook(stored, trash, name)
        notebook_changes.notify()

    @app.delete(
        "/api/notebooks/{name}/folders/{folder}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def delete_note_folder(name: str, folder: int) -> None:
        with changing_notes() as (stored, trash):
            trash_folder(stored, trash, name, folder)
        notebook_changes.notify()

    @app.delete(
        "/api/notebooks/{name}/notes/{note}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def delete_note(name: str, note: int, folder: int | None = None) -> None:
        """A loose note, or with `folder` one of that folder (indices as the page shows them)."""
        with changing_notes() as (stored, trash):
            trash_note(stored, trash, name, folder, note)
        notebook_changes.notify()

    @app.get("/api/notes/trash", dependencies=authenticated)
    def notes_trash() -> list[NotesTrashEntry]:
        """Newest first; it changes with the notebooks (their events)."""
        return [NotesTrashEntry(**entry) for entry in read_notes_trash()]

    @app.post("/api/notes/trash/{entry_id}/restore", dependencies=authenticated)
    def restore_from_notes_trash(entry_id: str, body: NotesRestoreRequest) -> dict[str, str]:
        """Returns the notebook it went back into."""
        with changing_notes() as (stored, trash):
            notebook = restore_trashed(stored, trash, entry_id, body.name)
        notebook_changes.notify()
        return {"notebook": notebook}

    @app.delete(
        "/api/notes/trash/{entry_id}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def delete_from_notes_trash(entry_id: str) -> None:
        with changing_notes() as (_, trash):
            delete_trashed(trash, entry_id)
        notebook_changes.notify()

    @app.delete(
        "/api/notes/trash", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def empty_notes_trash() -> None:
        with changing_notes() as (_, trash):
            trash.clear()
        notebook_changes.notify()

    @app.delete(
        "/api/workspaces/{name}", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def delete_workspace(name: str) -> None:
        with changing_workspaces() as stored:
            remove_workspace(stored, name)
        workspace_changes.notify()

    @app.get("/api/push/key", dependencies=authenticated)
    def push_key() -> dict[str, str]:
        """The public key a device subscribes with (Push API applicationServerKey)."""
        return {"key": application_server_key()}

    @app.post(
        "/api/push/subscriptions",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def subscribe(body: PushSubscription) -> None:
        add_subscription(body.model_dump())

    @app.delete(
        "/api/push/subscriptions",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def unsubscribe(endpoint: str) -> None:
        remove_subscription(endpoint)

    @app.get("/api/catalog", dependencies=authenticated)
    def own_catalog() -> dict[str, Any]:
        """This machine's model catalog for the others (catalog.py): its name and the backends it
        reads itself, with their models and levels."""
        backends = served_catalog(config, date.today())
        return {
            "machine": machine_name(),
            "backends": {
                name: backend.model_dump(exclude_none=True) for name, backend in backends.items()
            },
        }

    @app.put(
        "/api/catalogs/{machine}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def receive_catalog(machine: str, body: CatalogRequest) -> None:
        """The catalog another machine sends, which controls this one (catalog.py)."""
        store_catalog(machine, body.backends)

    @app.get("/api/push/outbox", dependencies=authenticated)
    def push_outbox(after: int | None = None) -> dict[str, Any]:
        """The agents' messages since `after` (this machine's clock), for the Zentrale to send."""
        newest, messages = outbox_since(after)
        return {"after": newest, "messages": messages}

    @app.post("/api/push/test", dependencies=authenticated)
    def push_test() -> dict[str, int]:
        """A sample "finished" message to every subscribed device."""
        message = agent_message("test", "", "Agent-Orc", "")
        return {"delivered": send_to_all(message, config.push)}

    @app.get("/api/prompt-templates", dependencies=authenticated)
    def prompt_templates() -> list[dict[str, str]]:
        """Kept on the server, so every device offers the same ones."""
        return read_prompt_templates()

    @app.put(
        "/api/prompt-templates",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def store_prompt_templates(body: list[PromptTemplate]) -> None:
        write_prompt_templates([template.model_dump() for template in body])

    @app.get("/api/consumption", dependencies=authenticated)
    def consumption() -> list[dict[str, Any]]:
        """Claude's token consumption by day, project and model (all its conversations)."""
        return [
            {"day": day, "project": project, "model": model, **asdict(tokens)}
            for (day, project, model), tokens in sorted(claude_consumption(home).items())
        ]

    @app.get("/api/quota", dependencies=authenticated)
    def quota() -> list[dict[str, Any]]:
        """Usage limits per agent profile that reports them; windows are empty until it has. Those
        of single models (Fable) come after them, where the section `usage` measures them."""
        now = clock()
        models = model_windows(now, config.usage.poll_minutes) if config.usage else {}
        return [
            {
                "profile": name,
                "label": profile.label,
                "windows": {**(QUOTA_SOURCES[profile.quota](now) or {}), **models},
            }
            for name, profile in config.agents.items()
            if profile.quota is not None
        ]

    @app.get("/api/dictation", dependencies=authenticated)
    def dictation_settings() -> dict[str, Any]:
        # The browser's own speech recognition listens in the same language.
        return {
            "language": config.dictation.language,
            "stt": config.dictation.stt_url is not None,
            # Shown in the settings; None while the service does not answer.
            "service": asdict(status) if (status := service_status(config.dictation)) else None,
        }

    @app.post("/api/dictation", dependencies=authenticated)
    async def dictate(request: Request, device: Device) -> dict[str, str]:
        """Transcribe the recorded audio in the request body; the answer names the device used."""
        audio = await request.body()
        content_type = request.headers.get("content-type", "")
        # The call to the STT-Suite blocks for seconds, on the CPU even longer.
        result = await asyncio.to_thread(transcribe, audio, content_type, device, config.dictation)
        return {"text": result.text, "device": result.device}

    @app.get("/api/gpu-orc/holds", dependencies=authenticated)
    def gpu_orc_holds() -> list[dict[str, Any]]:
        """The hold (requested or active) of each GPU-Orc the backends name, or why it could not
        be asked."""
        return [entry.as_json() for entry in holds_of_backends(config, fetch_json)]

    @app.post("/api/gpu-orc/holds/grant", dependencies=authenticated)
    def grant_gpu_orc_hold(body: HoldRequest) -> dict[str, Any]:
        """A person hands the cards to a requested hold; answers with the hold as it is now."""
        return hold_json(grant_hold(config, body.backend, body.owner, fetch_json))

    @app.post("/api/gpu-orc/holds/end", dependencies=authenticated)
    def end_gpu_orc_hold(body: HoldRequest) -> dict[str, Any]:
        """A person asks the owner to end its hold. A requested hold is withdrawn at once (the
        answer's "hold" is null); an active one stays, marked with the person, until its owner lets
        go (hold_end_notice.py tells it)."""
        hold = request_hold_end(config, body.backend, body.owner, fetch_json)
        return {"hold": None if hold is None else hold_json(hold)}

    @app.post("/api/gpu-orc/holds/release", status_code=204, dependencies=authenticated)
    def release_gpu_orc_hold(body: HoldRequest) -> None:
        """A person lets go of a hold, requested or active, for an owner that does not react to the
        request for the end. It goes to GPU-Orc in the owner's name, so GPU-Orc records no person:
        it is logged here."""
        release_hold_now(config, body.backend, body.owner, fetch_json)
        logger.warning(
            "The page ended the GPU-Orc hold of %r (backend %s)", body.owner, body.backend
        )

    @app.get("/api/approvals/events", dependencies=authenticated)
    async def approval_events() -> StreamingResponse:
        """A message whenever the open permission requests changed, of any agent."""
        return event_stream(approval_changes.stream(), stopping)

    @app.get("/api/sessions", dependencies=authenticated)
    def list_sessions() -> list[dict[str, Any]]:
        requests = open_requests()
        scheduled = read_scheduled()
        seen = read_answers_seen()
        return [session_entry(s, requests, scheduled, seen) for s in sessions.list()]

    def session_entry(
        session: AgentSession,
        requests: list[ApprovalRequest],
        scheduled: list[ScheduledPrompt],
        seen: dict[str, str],
    ) -> dict[str, Any]:
        empty = {"model": None, "context_tokens": None, "context_percent": None}
        pending = pending_effort.get(session.id)
        levels, levels_problem = card_levels(session)
        status = session_status(session)
        cache = agent_cache(session)
        own = agent_reasoning(session.profile, session.id)
        return {
            **asdict(session),
            "name": session.name,
            **empty,
            **status,
            # As the agent reports it; before its first report, the level it started with.
            "effort": status.get("effort") or own.effort,
            "busy": session_busy(session),
            # Set when the agent stopped before its answer began (see stopped_early).
            "stopped_early": stopped_early.get(session.id),
            # A request moved out of the agent's input field, for the message field (its id).
            "taken_back": entry.id if (entry := taken_back.get(session.id)) else None,
            # Subagents or workflows still run, also while the agent itself rests.
            "subagents": subagents_working.get(session.id, False),
            # As stored for the agent; it gets them at start.
            "ultracode": own.ultracode,
            "permission_mode": agent_permission_mode(session.profile, session.id),
            "worktree": is_worktree(session.path),
            "handover": {
                **asdict(advise(session, config.handover)),
                "progress": handover_progress.get(session.id),
            },
            "cache": cache_entry(cache),
            "keep_warm": keep_warm_entry(session),
            "auto_yes": auto_yes_entry(session),
            "answers_all": session.id not in switches.summaries,
            # The newest answer looked at, on any device ("" none yet).
            "answers_seen": seen.get(session.id, ""),
            "transcript_version": transcript_version(session),
            # Typed while the agent works and not yet taken: the page says so at the input field.
            "queued": [asdict(message) for message in queued_messages(session)],
            # Typed and not found in the agent's conversation in time: the page offers to put the
            # text back into the field or to let it go.
            "undelivered": [asdict(u) for u in delivery.undelivered(session.id)],
            # Waiting for the user's answer; normally at most one, as Claude asks one at a time.
            "approvals": [
                approval_entry(r, session.profile) for r in requests if r.session == session.id
            ],
            # Requests the terminal waits for: with one, a sent message is its answer (no, and
            # what to do instead); with more, the message field is locked.
            "awaiting_answers": len(blocking_requests(session, requests)),
            # A dialog in the terminal no permission request stands for (see dialogs.py).
            "dialog": dialog_entry(session, requests),
            # The slider's levels: the profile's, or those of the chosen model; when these could
            # not be told, why (the card says so instead of the slider).
            "effort_levels": levels,
            "effort_levels_problem": levels_problem,
            "waiting_for_cards": waiting_for_cards(session.id),
            "scheduled": [asdict(p) for p in scheduled if p.session == session.id],
            "effort_pending": pending is not None,
            "pending_effort": pending.effort if pending else None,
            "pending_ultracode": pending.ultracode if pending else None,
            "pending_model": change.model if (change := pending_model.get(session.id)) else None,
        }

    @app.post("/api/sessions", dependencies=authenticated)
    def start_session(body: StartSessionRequest) -> AgentSession:
        path = scope.resolve(body.path)
        if not path.is_dir():
            raise NotADirectoryError(str(path))
        check_suffix(body.suffix)
        if body.workspace is not None:
            check_workspace(body.workspace)
        if body.worktree is not None:
            # A second working copy next to the project; checked against the scope before
            # it is created.
            scope.resolve(str(worktree_path(path, body.worktree)))
            path = create_worktree(path, body.worktree)
        if body.conversation is not None:
            ids = {c["id"] for c in conversations_of(body.profile, path)}
            if body.conversation not in ids:
                raise ConversationNotFoundError(body.conversation)
        env = prepare_start(
            body.profile, path, body.suffix, body.model, body.effort, body.ultracode
        )
        started = sessions.start(
            body.profile, path, body.resume, body.conversation, body.model, env, body.suffix
        )
        reset_switches(started.id)
        # A new start is a new agent: no conversations of an earlier one in its answers view.
        handovers.previous.pop(started.id, None)
        save_handovers()
        if handover_interrupts.pop(started.id, None) is not None:
            write_interrupts(handover_interrupts)
        if auto_yes_given.pop(started.id, None) is not None:
            write_auto_yes_given(auto_yes_given)
        if body.workspace is not None:
            assign_workspace(started.id, body.workspace)
        return started

    def conversations_of(profile_name: str, folder: Path) -> list[dict[str, Any]]:
        profile = config.agents.get(profile_name)
        if profile is None or profile.conversations is None:
            return []
        listing = CONVERSATION_SOURCES[profile.conversations.source](home, folder, clock)
        return [asdict(conversation) for conversation in listing]

    @app.get("/api/conversations", dependencies=authenticated)
    def list_conversations(profile: str, path: str) -> list[dict[str, Any]]:
        return conversations_of(profile, scope.resolve(path))

    def running_transcripts() -> set[Path]:
        transcripts = (session_transcript(s) for s in sessions.list() if s.running)
        return {transcript for transcript in transcripts if transcript is not None}

    @app.get("/api/conversations/all", dependencies=authenticated)
    def list_all_conversations() -> list[dict[str, Any]]:
        """Every project's earlier conversations within the access scope, to clean up."""
        projects = list_all_claude_conversations(home, clock, scope.contains, running_transcripts())
        return [asdict(project) for project in projects]

    @app.post("/api/conversations/delete", dependencies=authenticated)
    def delete_conversations(body: DeleteConversationsRequest) -> dict[str, int]:
        """Delete conversations for good (not into the trash); returns what was freed."""
        running = running_transcripts()
        freed = sum(
            delete_claude_conversation(home, ref.directory, ref.id, clock, scope.contains, running)
            for ref in body.conversations
        )
        return {"deleted": len(body.conversations), "freed_bytes": freed}

    @app.get("/api/conversations/search", dependencies=authenticated)
    def search_conversations(profile: str, path: str, query: str) -> list[dict[str, Any]]:
        """Earlier conversations in the folder whose messages contain the query."""
        agent = config.agents.get(profile)
        if agent is None or agent.conversations is None:
            return []
        search = CONVERSATION_SEARCHES[agent.conversations.source]
        return [asdict(hit) for hit in search(home, scope.resolve(path), query)]

    def plan_modes(profile_name: str) -> list[str]:
        """The modes an approved plan can let the agent work on in: those it may start in, but
        planning."""
        profile = config.agents.get(profile_name)
        if profile is None or profile.permission is None:
            return []
        return [mode for mode in profile.permission.modes if mode != PLAN_MODE]

    def approval_entry(request: ApprovalRequest, profile_name: str) -> dict[str, Any]:
        modes = plan_modes(profile_name) if request.plan is not None else []
        due = auto_yes_due.get(request.id)
        # Only with the switch on: without it, every request waits for the user anyway.
        refusal = (
            auto_yes_refusal(request, config.approvals.always_ask_commands)
            if request.session in switches.auto_yes
            else None
        )
        entry = {
            **asdict(request),
            "modes": modes,
            "auto_yes_at": due,
            "auto_yes_refusal": None if refusal is None else asdict(refusal),
        }
        # Only when asked for (approval_input): a whole file may be in it, and the list is polled.
        del entry["input"]
        return entry

    @app.get("/api/sessions/{session_id}/approval/{request_id}", dependencies=authenticated)
    def approval_input(session_id: str, request_id: str) -> dict[str, Any]:
        """Everything a waiting tool call was made with, to decide on it."""
        for request in open_requests():
            if request.id == request_id and request.session == session_id:
                return request.input
        raise ApprovalNotFoundError(request_id)

    @app.post(
        "/api/sessions/{session_id}/dialog-key",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def press_dialog_key(session_id: str, body: DialogKeyRequest) -> None:
        """A key for the dialog waiting in the agent's terminal, pressed from any view."""

        def press() -> bool:
            session = sessions.by_id(session_id)
            if session is None:
                raise SessionNotFoundError(session_id)
            if dialog_text(session) is None:
                raise DialogClosedError(session_id)
            sessions.press_keys(session_id, [DIALOG_KEYS[body.key]])
            return look_for_dialog(session)

        if await asyncio.to_thread(press):
            approval_changes.notify()

    @app.post(
        "/api/sessions/{session_id}/approval",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def answer_approval(session_id: str, body: ApprovalDecision) -> None:
        """The user's answer to a permission request, handed to the waiting hook."""
        waiting = [r for r in open_requests() if r.id == body.request and r.session == session_id]
        request = waiting[0] if waiting else None
        if request is None:
            raise ApprovalNotFoundError(body.request)
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        if body.mode is not None and body.mode not in plan_modes(session.profile):
            raise InvalidPermissionModeError(body.mode)
        message = body.message
        if message is not None:
            message = instead_message(message)
        # A subagent's request has no dialog: one on the screen then is another one.
        if request.agent is None:
            dialog_answered(session)
        decide(request, body.allow, body.suggestion, body.mode, message)

    def restart_agent(session_id: str, body: RestartRequest | None) -> AgentSession:
        """Resume the agent in its own session, ending a running answer and background tasks
        (the user confirmed that); attached terminals stay connected. An agent without a stored
        model gets the one in the request. Its switches stay: a change of model or effort is
        the same agent going on."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        model = body.model if body else None
        if model is not None:
            check_model(session.profile, model)
        chosen = session.chosen_model if model is None else model
        pending = pending_effort.pop(session_id, None)
        if pending is not None:
            # The agent gets its effort at start: a waiting change comes along.
            store_effort(session.profile, session.id, pending, chosen)
        elif model is not None:
            store_model_reasoning(session, model, body.effort if body else None)
        env = launch_env(session.profile, session.id, session.suffix, chosen)
        return resume_agent(session, env, model)

    @app.post("/api/sessions/{session_id}/restart", dependencies=authenticated)
    def restart_session(session_id: str, body: RestartRequest | None = None) -> AgentSession:
        """The user's restart of an agent: it goes on with its conversation, so its switches stay
        as they were (a new agent in the folder starts with them at their defaults)."""
        return restart_agent(session_id, body)

    def apply_model(session: AgentSession, model: str, effort: str | None) -> AgentSession:
        """Typed into a running agent that can switch in place, otherwise by resuming it."""
        pending_model.pop(session.id, None)
        live = config.agents[session.profile].model_live
        if not session.running or live is None:
            return restart_agent(session.id, RestartRequest(model=model, effort=effort))
        previous = agent_reasoning(session.profile, session.id)
        store_model_reasoning(session, model, effort)

        def switch() -> None:
            type_line(session.id, live.command.format(model=model))
            if live.confirm is not None:
                confirm_when_asked(
                    lambda: sessions.text(session.id, SCREEN_ONLY),
                    lambda: sessions.press_enter(session.id),
                    live.confirm,
                )
            sessions.set_model(session.id, model)

        keep_file_while(live.protected_file, switch)
        changed = sessions.by_id(session.id)
        if changed is None:
            raise SessionNotFoundError(session.id)
        live_level = live_effort(session.profile)
        if effort is not None and effort != previous.effort and live_level is not None:
            set_reasoning_live(
                lambda line: type_line(session.id, line),
                live_level,
                previous,
                agent_reasoning(session.profile, session.id),
            )
        return changed

    def apply_pending_models() -> None:
        for session_id, change in list(pending_model.items()):
            session = sessions.by_id(session_id)
            if session is None:
                pending_model.pop(session_id, None)
            elif not session.running or not must_wait(session):
                apply_model(session, change.model, change.effort)

    @app.post("/api/sessions/{session_id}/model", dependencies=authenticated)
    def change_model(session_id: str, body: ModelRequest) -> dict[str, bool]:
        """Switch the agent to another model: typed into a running agent that can switch in
        place (its conversation, background tasks and answer stay; a busy one first finishes
        its answer), otherwise by resuming it."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        check_model(session.profile, body.model)
        if body.model == session.chosen_model:
            if body.effort is None:
                return {"applied": True}
            # The same model: only the level changes, as the agent's card does it.
            kept = agent_reasoning(session.profile, session_id)
            return change_effort(
                session_id,
                EffortRequest(effort=body.effort, ultracode=kept.ultracode, immediately=False),
            )
        if body.effort is not None:
            validate_effort(session.profile, Reasoning(body.effort, False), body.model)
        live = config.agents[session.profile].model_live
        # Typing into a busy agent would mix with its work.
        if live is not None and session.running and must_wait(session):
            pending_model[session_id] = ModelChange(body.model, body.effort)
            return {"applied": False}
        apply_model(session, body.model, body.effort)
        return {"applied": True}

    @app.delete(
        "/api/sessions/{session_id}/model",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def cancel_model_change(session_id: str) -> None:
        pending_model.pop(session_id, None)

    def own_conversation(session: AgentSession) -> str | None:
        """The id of the conversation the agent is in (its transcript's name); None until it
        has one."""
        transcript = session_transcript(session)
        return None if transcript is None else transcript.stem

    def carries_conversation(from_profile: str, to_profile: str) -> bool:
        """Whether the folder's conversation goes on with the other profile: both keep it in
        the same place (Claude Code with the Anthropic models or a local one)."""
        before = config.agents[from_profile].conversations
        after = config.agents[to_profile].conversations
        return before is not None and after is not None and before.source == after.source

    @app.post("/api/sessions/{session_id}/profile", dependencies=authenticated)
    def change_profile(session_id: str, body: ProfileChangeRequest) -> AgentSession:
        """Switch the agent to another profile (e.g. from Claude to a local model or Codex) by
        starting that profile in its place, ending a running answer and background tasks (the
        user confirmed that). The conversation goes on if both profiles keep it in the same
        place, otherwise the new one starts a conversation of its own."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        target = config.agents.get(body.profile)
        if target is None:
            raise UnknownProfileError(body.profile)
        if body.profile == session.profile or target.terminal != session.terminal:
            raise InvalidProfileChangeError(body.profile)
        resume = carries_conversation(session.profile, body.profile)
        env = prepare_start(
            body.profile, session.path, session.suffix, body.model, body.effort, False
        )
        pending_effort.pop(session_id, None)
        pending_model.pop(session_id, None)
        conversation = own_conversation(session) if resume else None
        switched = sessions.change_profile(
            session, body.profile, resume, body.model, env, conversation
        )
        # The ended agent cannot report that it stopped working.
        store_activity(session_id, busy=False)
        return switched

    @app.post(
        "/api/sessions/{session_id}/context/{action}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def change_context(session_id: str, action: ContextAction) -> None:
        """Empty or shrink the agent's context in place (its process and background tasks keep
        running). Only an idle agent: doing it in the middle of an answer would throw its work
        away."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        command = context_commands(config.agents[session.profile])[action]
        if command is None:
            raise ContextCommandNotConfiguredError(action)
        # /clear would end a subagent that waits for its answer.
        if has_open_request(session_id):
            raise AwaitingAnswerError(session_id)
        if not session.running or session_busy(session):
            raise AgentBusyError(session_id)
        type_line(session_id, command)

    @app.post(
        "/api/sessions/{session_id}/handover",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def request_handover(session_id: str) -> None:
        """Type the handover request into the agent, as the user would."""
        session = sessions.by_id(session_id)
        if session is None or not session.running:
            raise SessionNotFoundError(session_id)
        if awaits_answer(session_id):
            raise AwaitingAnswerError(session_id)
        if not can_take_handover(session):
            raise AgentBusyError(session_id)
        ask_for_handover(session)

    @app.get("/api/handover", dependencies=authenticated)
    def handover_settings() -> dict[str, Any]:
        """Whether handovers are asked for by themselves (and to a fresh session), and from which
        shares of the context."""
        handover = read_handover_switches()
        return {
            "auto": handover.auto,
            "fresh": handover.fresh,
            "advice_percent": config.handover.advice_percent,
            "compact_percent": config.handover.compact_percent,
            "reserve_percent": config.handover.reserve_percent,
        }

    @app.put("/api/handover", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT)
    def set_handover_switches(body: HandoverSwitchesRequest) -> None:
        handover = HandoverSwitches(auto=body.auto, fresh=body.fresh)
        if handover != read_handover_switches():
            write_handover_switches(handover)
            machine_settings_changes.notify()

    @app.put(
        "/api/sessions/{session_id}/keep-warm",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def set_keep_warm_agent(session_id: str, body: KeepWarmRequest) -> None:
        if sessions.by_id(session_id) is None:
            raise SessionNotFoundError(session_id)
        if body.enabled:
            switches.keep_warm.add(session_id)
        else:
            switches.keep_warm.discard(session_id)
        save_switches()

    @app.put(
        "/api/sessions/{session_id}/auto-yes",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def set_auto_yes(session_id: str, body: AutoYesRequest) -> None:
        """Whether the agent's permission requests get a yes after a countdown (answer_by_switch),
        which starts now for those that wait already."""
        if sessions.by_id(session_id) is None:
            raise SessionNotFoundError(session_id)
        if body.enabled:
            switches.auto_yes.add(session_id)
        else:
            switches.auto_yes.discard(session_id)
        save_switches()

    @app.post(
        "/api/sessions/{session_id}/approval/{request_id}/hold",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def hold_approval(session_id: str, request_id: str) -> None:
        """Stops the countdown of this one request: it waits for the user."""
        for request in open_requests():
            if request.id == request_id and request.session == session_id:
                hold(request)
                auto_yes_due.pop(request_id, None)
                return
        raise ApprovalNotFoundError(request_id)

    @app.put(
        "/api/sessions/{session_id}/answers-mode",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def set_answers_mode(session_id: str, body: AnswersModeRequest) -> None:
        """Every text of the agent's answers (the default), or only the summaries."""
        if sessions.by_id(session_id) is None:
            raise SessionNotFoundError(session_id)
        if body.all_texts:
            switches.summaries.discard(session_id)
        else:
            switches.summaries.add(session_id)
        save_switches()

    def session_folder(session_id: str) -> Path:
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        return session.path

    @app.get("/api/sessions/{session_id}/changes", dependencies=authenticated)
    def list_changes(session_id: str) -> list[dict[str, str]]:
        """Files the agent changed in its project (git working tree against the last commit)."""
        return [asdict(change) for change in file_changes(session_folder(session_id))]

    @app.get("/api/sessions/{session_id}/changes/diff", dependencies=authenticated)
    def change_diff(session_id: str, path: str) -> dict[str, Any]:
        return asdict(file_diff(session_folder(session_id), path))

    def agent_permission_mode(profile_name: str, session_id: str) -> str | None:
        """The mode the agent starts in: its own, or else the configured one. Its settings file
        always states it, so it runs in the mode its card shows, whatever the user's own
        setting says."""
        profile = config.agents.get(profile_name)
        if profile is None or profile.permission is None:
            return None
        stored = read_agent_permission_mode(session_id)
        return profile.permission.default if stored is None else stored

    @app.put(
        "/api/sessions/{session_id}/permission-mode",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def change_permission_mode(session_id: str, body: PermissionModeRequest) -> None:
        """Takes effect at the agent's next start, like the effort of a running agent."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        profile = config.agents.get(session.profile)
        permission = profile.permission if profile else None
        if permission is None or body.mode not in permission.modes:
            raise InvalidPermissionModeError(body.mode)
        store_agent_permission_mode(session.id, body.mode)

    @app.post("/api/sessions/{session_id}/effort", dependencies=authenticated)
    def change_effort(session_id: str, body: EffortRequest) -> dict[str, bool]:
        """Change the effort now, or once the busy agent has finished its answer."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        reasoning = Reasoning(body.effort, body.ultracode)
        validate_effort(session.profile, reasoning, session.chosen_model)
        # Typing into a busy agent would mix with its work: an agent that switches in place
        # always waits for the end of its answer.
        immediately = body.immediately and live_effort(session.profile) is None
        if immediately or not session.running or not must_wait(session):
            apply_effort(session, reasoning)
            return {"applied": True}
        pending_effort[session_id] = reasoning
        return {"applied": False}

    @app.delete(
        "/api/sessions/{session_id}/effort",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def cancel_effort_change(session_id: str) -> None:
        pending_effort.pop(session_id, None)

    @app.get("/api/effort", dependencies=authenticated)
    def stored_effort(profile: str, path: str, suffix: str | None = None) -> Reasoning:
        """The reasoning an agent of this profile, folder and suffix last had (to preselect)."""
        terminal = profile in config.agents and config.agents[profile].terminal
        return agent_reasoning(profile, session_id_for(scope.resolve(path), terminal, suffix))

    @app.post("/api/sessions/{session_id}/attachments", dependencies=authenticated)
    async def attach(session_id: str, name: str, request: Request) -> dict[str, str]:
        """Store the file in the request body in the agent's folder; returns its path there."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        target, handle = open_attachment(session.path, name, clock)
        await write_body(request, target, handle)
        return {"path": str(target.relative_to(session.path))}

    @app.get("/api/sessions/{session_id}/answers", dependencies=authenticated)
    def session_answers(
        session_id: str, turns: int = 20, since_turn: str | None = None
    ) -> list[dict[str, Any]]:
        """The last requests of the user and what the agent wrote in answer (no thoughts, tool
        calls or results); empty for an agent that keeps no Claude transcript.

        `since_turn` is the newest request the caller has: only it (it may have grown) and the
        newer ones are sent, when it is among the last `turns`. A view that reloads at every
        change of a working agent then gets the answer in progress, not the whole conversation."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        # Newest conversation first; earlier ones (before a handover to a fresh session) fill up.
        found: list[Turn] = []
        for transcript in reversed(agent_transcripts(session)):
            older = read_turns(transcript, turns - len(found), config.approvals.instead_prompt)
            found = older + found
            if len(found) >= turns:
                break
        ids = [turn.id for turn in found]
        if since_turn in ids:
            found = found[ids.index(since_turn) :]
        interrupts = handover_interrupts.get(session_id, [])
        for stop in (stop for turn in found for stop in turn.stops):
            stop.by_handover = stopped_by_handover(stop.time, interrupts)
        add_auto_yes(found, auto_yes_given.get(session_id, []))
        return [asdict(turn) for turn in found]

    def agent_transcripts(session: AgentSession) -> list[Path]:
        """The agent's conversations, oldest first: those before a handover to a fresh session,
        then the current one. Only Claude's own transcripts, wherever the status document points."""
        paths = [Path(path) for path in handovers.previous.get(session.id, [])]
        current = session_transcript(session)
        if current is not None and current not in paths:
            paths.append(current)
        claude = home / CLAUDE_PROJECTS
        return [path for path in paths if path.is_file() and path.resolve().is_relative_to(claude)]

    def image_in(transcript: Path, entry_id: str, index: int) -> tuple[bytes, str] | None:
        try:
            return read_image(transcript, entry_id, index)
        except FileNotFoundError:
            return None

    @app.get("/api/sessions/{session_id}/images/{entry_id}/{index}", dependencies=authenticated)
    def session_image(session_id: str, entry_id: str, index: int) -> Response:
        """A picture of a request or of something typed during an answer (from the transcript)."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        data, media_type = next(
            (
                image
                for transcript in reversed(agent_transcripts(session))
                if (image := image_in(transcript, entry_id, index)) is not None
            ),
            (None, None),
        )
        if data is None or media_type is None:
            raise FileNotFoundError(entry_id)
        return Response(
            data,
            media_type=media_type,
            # The entry's id never names another picture: the browser may keep it.
            headers={
                "Cache-Control": "private, max-age=31536000, immutable",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/sessions/{session_id}/uploads/{name}", dependencies=authenticated)
    def session_upload(session_id: str, name: str) -> FileResponse:
        """A picture the user attached for this agent (its message names it by path)."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        return served_file(uploaded_image(session.path, name), download=False)

    @app.get("/api/peers", dependencies=authenticated)
    def peers_state() -> dict[str, Any]:
        """Whether AI-Connect is set up, and as whom the user writes to its agents."""
        settings = config.peers
        if settings is None:
            return {"configured": False, "user_name": ""}
        return {"configured": True, "user_name": settings.user_name}

    @app.get("/api/peers/events", dependencies=authenticated)
    async def peer_events() -> StreamingResponse:
        """AI-Connect's lines as they come: the peers, the past messages, then live events. The
        stream ends with the program (its last line says why); the page then connects again."""
        settings = config.peers
        if settings is None:
            raise NotConfiguredError("peers")

        async def events() -> AsyncGenerator[str]:
            async for line in peers.observe(settings, KEEP_ALIVE_SECONDS):
                yield ": keep-alive\n\n" if line is None else f"data: {line}\n\n"

        return event_stream(events(), stopping)

    @app.post("/api/peers/message", dependencies=authenticated)
    def peer_message(body: PeerMessageRequest) -> dict[str, Any]:
        """Writes to agents as the user; per recipient the message id and whether it was online."""
        if config.peers is None:
            raise NotConfiguredError("peers")
        return {"sent": peers.send(config.peers, body.to, body.content)}

    @app.get("/api/announce", dependencies=authenticated)
    def announce_state() -> dict[str, Any]:
        """Whether answers can be read on the Echo, what it is called, which rooms are connected now
        and how long a text may be."""
        settings = config.announce
        if settings is None:
            return {"configured": False, "rooms": [], "max_chars": 0, "label": ""}
        rooms = announcing.rooms(settings, config_dir())
        return {
            "configured": True,
            "rooms": rooms,
            "max_chars": settings.max_chars,
            "label": settings.label,
        }

    @app.post("/api/announce", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT)
    def announce_text(body: AnnounceRequest) -> None:
        """Hands the text to AIfred, which says it on the Echo Dot of the room."""
        if config.announce is None:
            raise NotConfiguredError("announce")
        announcing.announce(config.announce, config_dir(), body.room, body.texts, body.speaker)

    def tts_settings() -> TtsSuiteConfig:
        if config.tts_suite is None:
            raise NotConfiguredError("tts_suite")
        return config.tts_suite

    @app.get("/api/tts", dependencies=authenticated)
    def tts_state() -> dict[str, Any]:
        """Whether a TTS-Suite service reads answers aloud and what it is called."""
        settings = config.tts_suite
        return {"configured": settings is not None, "label": settings.label if settings else ""}

    @app.get("/api/tts/catalog", dependencies=authenticated)
    def tts_catalog() -> list[dict[str, Any]]:
        """What the service can speak with: each engine on each machine."""
        return speech_service.catalog(tts_settings(), config_dir())

    @app.get("/api/tts/voices", dependencies=authenticated)
    def tts_voices(engine: str) -> list[dict[str, str]]:
        return speech_service.voices(tts_settings(), config_dir(), engine)

    @app.get("/api/tts/choices", dependencies=authenticated)
    def tts_choices() -> TtsChoices:
        """The user's choice, with what the catalog has now."""
        rows = speech_service.catalog(tts_settings(), config_dir())
        return TtsChoices.model_validate(speech_service.merged_choices(read_tts_choices(), rows))

    settings_changes = ChangeNotifier()

    @app.get("/api/settings/events", dependencies=authenticated)
    async def settings_events() -> StreamingResponse:
        """A message whenever the shared settings changed, on any device."""
        return event_stream(settings_changes.stream(), stopping)

    @app.get("/api/settings", dependencies=authenticated)
    def shared_settings() -> SharedSettings:
        """The settings that are the same on every device (defaults where none was chosen)."""
        return SharedSettings.model_validate(read_settings())

    @app.patch("/api/settings", dependencies=authenticated)
    def change_shared_settings(change: dict[str, Any]) -> SharedSettings:
        """Changes some of the shared settings (by name) and answers with all of them."""
        with changing_settings() as stored:
            before = SharedSettings.model_validate(stored["settings"])
            now = changed(stored["settings"], change)
            stored["settings"] = now.model_dump()
        settings_changes.notify()
        # Only a real change goes on: two machines that each hold the other as theirs then do not
        # send the same settings back and forth.
        if now != before:
            machine_settings_changes.notify()
        return now

    @app.put("/api/tts/choices", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT)
    def store_tts_choices(body: TtsChoices) -> None:
        places = [(entry.engine, entry.host) for entry in body.entries]
        if len(set(places)) != len(places):
            raise TtsChoiceInvalidError("an engine may be listed once on a machine")
        write_tts_choices(body.model_dump(exclude={"entries": {"__all__": {"offered"}}}))

    def open_tts_stream(body: TtsSpeakRequest) -> speech_service.FrameStream:
        settings = tts_settings()
        rows = speech_service.catalog(settings, config_dir())
        chosen = speech_service.with_loaded_first(
            speech_service.merged_choices(read_tts_choices(), rows), rows
        )
        return speech_service.speak(
            settings, config_dir(), body.text, body.language, body.speed, body.pitch, chosen
        )

    @app.post("/api/tts/speak", dependencies=authenticated)
    async def tts_speak(body: TtsSpeakRequest) -> StreamingResponse:
        """The service's frames of audio for the text, passed on as they come. When the client goes
        (a cancel in the browser), the stream to the service is closed, so that it makes nothing
        more of this reading."""
        stream = await asyncio.to_thread(open_tts_stream, body)

        async def frames() -> AsyncIterator[bytes]:
            try:
                while chunk := await asyncio.to_thread(stream.read):
                    yield chunk
            finally:
                stream.close()

        return StreamingResponse(frames(), media_type=speech_service.FRAMES_MEDIA_TYPE)

    def require_voice_token(authorization: str | None = Header(default=None)) -> None:
        if config.voice is None:
            raise NotConfiguredError("voice")
        token = (config_dir() / config.voice.token_file).read_text(encoding="utf-8").strip()
        if not hmac.compare_digest(authorization or "", f"Bearer {token}"):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED)

    def voice_agents() -> list[VoiceAgent]:
        """The running agents the user can address, with when each answered last."""
        agents = []
        for session in sessions.list():
            if not session.running or session.terminal:
                continue
            transcript = session_transcript(session)
            last_spoke = None
            if transcript is not None and transcript.resolve().is_relative_to(
                home / CLAUDE_PROJECTS
            ):
                texts = [t for turn in read_turns(transcript, 1) for t in turn.texts]
                last_spoke = datetime.fromisoformat(texts[-1].time).timestamp() if texts else None
            agents.append(VoiceAgent(session.id, session.name, last_spoke))
        return agents

    @app.post("/api/voice", dependencies=[Depends(require_voice_token)])
    async def voice(
        room: Annotated[str, Form()],
        text: Annotated[str, Form()],
        wake: Annotated[str, Form(min_length=1)],
        audio: UploadFile,
        route: Annotated[str | None, Form()] = None,
    ) -> dict[str, str | None]:
        """What the user said on an Echo Dot after the wake word, as words (the form fields) and
        as the recording (a WAV): the text is typed into the agent named, at once when its name
        was heard well enough, else after the Echo has asked back and heard a yes. `wake`: the
        phrase the user said to the Echo, which the spoken lines name; it is set on the Echo only,
        so it comes with every request.
        `route`: the name AIfred gave the voice route this came through; every line spoken for
        this request, and the agent's later answer, is announced under it, so AIfred keeps the
        whole conversation in one session."""
        recording = await audio.read()
        return await asyncio.to_thread(handle_voice, room, text, wake, recording, route)

    def handle_voice(
        room: str, text: str, wake: str, recording: bytes, route: str | None
    ) -> dict[str, str | None]:
        assert config.voice is not None and config.announce is not None and voice_router is not None
        now = clock()
        decision = voice_router.handle(room, text, voice_agents(), now)
        lines = {
            Action.ASK: config.voice.ask_line,
            Action.SEND: config.voice.sent_line,
            Action.DISCARD: config.voice.discarded_line,
            Action.WHICH_AGENT: config.voice.which_agent_line,
            Action.NO_AGENT: config.voice.no_agent_line,
        }
        request = decision.text
        if decision.action is Action.SEND and decision.agent is not None:
            working = sessions.by_id(decision.agent.id)
            if working is not None and must_wait(working):
                lines[Action.SEND] = config.voice.sent_busy_line
            # The agent sees that this was spoken (see VoiceConfig.typed_prefix). The reply hook
            # and the answers (spokenAs) recognize the request by exactly what was typed.
            request = config.voice.typed_prefix.format(room=room) + decision.text
            type_or_queue(decision.agent.id, request)
            expect_reply(config.voice, decision.agent.id, room, request, route, now)
        agent = decision.agent
        asked_id = voice_asked.pop(room, None)
        # What answers the open question is about the sentence that question was about.
        about_id = asked_id if decision.answered else None
        entry = new_entry(
            now,
            room=room,
            heard=text,
            action=decision.action.value,
            agent_id=agent.id if agent else None,
            agent=agent.name if agent else None,
            request=request,
            score=decision.score,
            source=about_id if decision.action is Action.SEND else None,
        )
        append_entry(entry, config.voice.keep_entries)
        store_recording(entry.id, recording)
        drop_old_recordings(now, config.voice.recording_days)
        if decision.action in (Action.ASK, Action.WHICH_AGENT):
            voice_asked[room] = about_id if decision.answered else entry.id
        name = agent.name if agent else ""
        spoken = lines[decision.action].format(agent=name, wake=wake)
        # The answer goes back at once, the line is spoken afterwards: AIfred plays it on the Echo
        # only once the round that brought this request has ended, and that round waits for this
        # answer. Spoken first, both waited for each other until AIfred gave up after its timeout
        # and noted a failure that was none (30.11.2026). A failed announcement ends the thread
        # with its traceback in the log.
        threading.Thread(
            target=announcing.announce,
            args=(
                config.announce,
                config_dir(),
                room,
                [spoken],
                name or announcing.APP_SPEAKER,
                route,
            ),
            daemon=True,
            name="voice-announce",
        ).start()
        return {"action": decision.action.value, "agent": name or None}

    @app.get("/api/voice/{entry_id}/audio", dependencies=authenticated)
    def voice_audio(entry_id: str) -> FileResponse:
        """The recording of something said to an agent on the Echo Dot."""
        return served_file(recording_file(entry_id), download=False)

    @app.get("/api/sessions/{session_id}/voice", dependencies=authenticated)
    def session_voice(session_id: str) -> list[dict[str, Any]]:
        """What was spoken to this agent on the Echo Dot and sent on, to mark those requests in
        its answers."""
        return requests_to_agent(session_id)

    @app.get("/api/sessions/{session_id}/text", dependencies=authenticated)
    def session_text(session_id: str) -> dict[str, str]:
        """Plain text of the terminal, for selecting and copying on a phone."""
        return {"text": sessions.text(session_id, config.terminal.text_history_lines)}

    @app.delete(
        "/api/sessions/{session_id}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def stop_session(session_id: str) -> None:
        session = sessions.by_id(session_id)
        if session is not None:
            take_back(session)
        sessions.stop(session_id)
        remove_scheduled_of(session_id)
        forget_agent(session_id)
        forget_replies(session_id)

    @app.post("/api/sessions/{session_id}/scheduled", dependencies=authenticated)
    def schedule_prompt(session_id: str, body: ScheduledPromptRequest) -> ScheduledPrompt:
        """Type the prompt into the agent at the given time (once it is idle)."""
        if sessions.by_id(session_id) is None:
            raise SessionNotFoundError(session_id)
        return add_scheduled(session_id, body.text, body.at, Reason.USER)

    @app.put(
        "/api/sessions/{session_id}/answers-seen",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def answers_seen(session_id: str, body: AnswersSeenRequest) -> None:
        """The answers up to this time were looked at; earlier times change nothing.

        Async on purpose: run on the event loop, read and write of one mark cannot interleave
        with another's (a page marks several answers at once), so a later time is never
        overwritten by an earlier one."""
        if sessions.by_id(session_id) is None:
            raise SessionNotFoundError(session_id)
        mark_answers_seen(session_id, body.time)

    @app.post(
        "/api/sessions/{session_id}/message",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def send_message(session_id: str, body: MessageRequest) -> None:
        """Type the message into the agent and submit it. The server types it, so the Enter
        follows the last piece of text after the pause, however long the text is. While the agent
        waits for an answer to a permission request, the message is that answer: no, and what to
        do instead. A command, or more than one request, is refused."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        requests = blocking_requests(session, open_requests())
        if not requests:
            if take_back(session):
                raise TakenBackError(session_id)
            type_line(session_id, body.text)
        elif len(requests) > 1 or body.text.startswith(UNRECORDED_PREFIXES):
            raise AwaitingAnswerError(session_id)
        else:
            decide(requests[0], False, message=instead_message(body.text))

    @app.post("/api/sessions/{session_id}/taken-back", dependencies=authenticated)
    def claim_taken_back(session_id: str) -> dict[str, str | None]:
        """The text of a request moved out of the agent's input field, for one page only: the
        first to ask puts it into its message field, the others get none."""
        entry = taken_back.pop(session_id, None)
        return {"text": None if entry is None else entry.text}

    @app.delete(
        "/api/sessions/{session_id}/undelivered/{entry_id}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def drop_undelivered(session_id: str, entry_id: str) -> None:
        """The user took note of a text that did not arrive (or took it back into the field)."""
        delivery.drop(entry_id)

    @app.delete(
        "/api/scheduled/{prompt_id}",
        dependencies=authenticated,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def cancel_scheduled(prompt_id: str) -> None:
        remove_scheduled(prompt_id)

    def broadcast_texts(body: BroadcastRequest) -> dict[str, str]:
        """The prompt for each of the chosen running agents, with the files a note links to
        brought into that agent's folder, so it can read them."""
        running = {s.id for s in sessions.list() if s.running}
        missing = [session_id for session_id in body.sessions if session_id not in running]
        if missing:
            raise SessionNotFoundError(", ".join(missing))
        folders = {s.id: s.path for s in sessions.list()}
        return {
            session_id: bring_note_files(body.text, folders[session_id], notes_dir(), clock)
            for session_id in body.sessions
        }

    @app.post("/api/broadcast", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT)
    def broadcast(body: BroadcastRequest) -> None:
        """Type the same prompt into several agents, as the user would into each."""
        for session_id, text in broadcast_texts(body).items():
            type_or_queue(session_id, text)

    @app.post("/api/broadcast/drafts", dependencies=authenticated)
    def broadcast_drafts(body: BroadcastRequest) -> dict[str, str]:
        """The prompt as each agent would get it, but typed nowhere: the page puts it into the
        agents' input fields, where the user reads and sends it."""
        return broadcast_texts(body)

    @app.post("/api/sessions/{session_id}/remove-worktree", dependencies=authenticated)
    def remove_session_worktree(session_id: str) -> dict[str, Any]:
        """Remove the worktree of an ended agent, and the agent's card with it."""
        session = sessions.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        if session.running:
            raise SessionAlreadyRunningError(session_id)
        removal = remove_worktree(session.path)
        sessions.stop(session_id)
        return asdict(removal)

    def websocket_refusal(websocket: WebSocket) -> int | None:
        """The close code that turns a WebSocket away (not logged in, another page's), or None."""
        if not is_logged_in(websocket.cookies.get(SESSION_COOKIE)):
            return WS_CLOSE_UNAUTHORIZED
        # Browsers send cookies on cross-site WebSocket handshakes too; the Origin check
        # stops other web pages from opening a terminal with the user's login. (A socket is
        # reached by no browser, only by the other Agent-Orc, which has checked it itself.)
        origin_foreign = urlsplit(
            websocket.headers.get("origin", "")
        ).netloc != websocket.headers.get("host")
        if signer is not None and origin_foreign:
            return WS_CLOSE_FORBIDDEN_ORIGIN
        return None

    def host_link(name: str) -> HostLink:
        link = host_links.get(name)
        if link is None:
            raise UnknownHostError(name)
        return link

    @app.get("/api/hosts/events", dependencies=authenticated)
    async def host_events() -> StreamingResponse:
        """A message whenever one of the other machines changed its state."""
        return event_stream(host_changes.stream(), stopping)

    @app.get("/api/hosts", dependencies=authenticated)
    async def list_hosts() -> dict[str, Any]:
        """This machine's name and the other machines with their state (hosts.HostState)."""
        await host_states_known.wait()
        return {
            "self": socket.gethostname(),
            "hosts": [
                {
                    "name": name,
                    "state": state,
                    "can_wake": host_link(name).config.wake is not None,
                }
                for name, state in host_states.items()
            ],
        }

    @app.post("/api/hosts/{name}/wake", status_code=status.HTTP_204_NO_CONTENT,
              dependencies=authenticated)  # fmt: skip
    async def wake_host(name: str) -> None:
        """Sends the machine its Wake-on-LAN packet. The target is only the configured one; the
        request carries nothing. It does not wait for the machine: its state shows when it is up."""
        wake = host_link(name).config.wake
        if wake is None:
            raise WakeNotConfiguredError(name)
        await asyncio.to_thread(send_magic_packet, wake.mac, wake.broadcast, wake.port)
        logger.info("wake-on-lan: sent to host %s (mac %s)", name, wake.mac)

    def power_allowed() -> dict[PowerAction, bool]:
        allowed = config.power
        return {
            "suspend": allowed is not None and allowed.suspend,
            "poweroff": allowed is not None and allowed.poweroff,
        }

    @app.get("/api/power", dependencies=authenticated)
    def power_permissions() -> dict[PowerAction, bool]:
        """What this machine's own config lets another Agent-Orc do to it."""
        return power_allowed()

    @app.post("/api/power/{action}", status_code=status.HTTP_202_ACCEPTED,
              dependencies=authenticated)  # fmt: skip
    async def power_this_machine(action: PowerAction) -> None:
        """Puts this machine to sleep or switches it off, if its config allows. The command is
        fixed; the request carries nothing. The answer follows the command's own: logind accepts
        the request first and acts after, so the answer normally leaves before the machine goes."""
        if not power_allowed()[action]:
            raise PowerNotAllowedError(action)
        await power(action)

    @app.get("/hosts/{name}", dependencies=authenticated)
    def host_start(name: str) -> RedirectResponse:
        """The other machine's app is served below "/hosts/<name>/"; the page's relative addresses
        need the slash. (Relative itself, so it holds wherever this app is served.)"""
        host_link(name)
        return RedirectResponse(f"{name}/")

    # The page of another machine is this app's own (one interface, one build); only its API is
    # that machine's. Everything below "/hosts/<name>/" that is not "api/" is this app's PWA.
    pwa = PwaFiles(static_dir) if static_dir is not None else None

    @app.api_route(
        "/hosts/{name}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
        dependencies=authenticated,
    )
    async def host_request(name: str, path: str, request: Request) -> Response:
        link = host_link(name)
        if path.startswith("api/"):
            return await forward(request, link, path, stopping)
        if pwa is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        return await pwa.get_response(os.path.normpath(path or "."), request.scope)

    @app.websocket("/hosts/{name}/{path:path}")
    async def host_websocket(websocket: WebSocket, name: str, path: str) -> None:
        if (refusal := websocket_refusal(websocket)) is not None:
            await websocket.close(refusal)
        elif name not in host_links:
            await websocket.close(WS_CLOSE_SESSION_NOT_FOUND)
        else:
            await forward_websocket(websocket, host_links[name], path)

    @app.websocket("/api/sessions/{session_id}/terminal")
    async def terminal(websocket: WebSocket, session_id: str, cols: int, rows: int) -> None:
        """The browser sends its terminal size along (cols, rows), so tmux starts at it."""
        if (refusal := websocket_refusal(websocket)) is not None:
            await websocket.close(refusal)
            return
        if all(session.id != session_id for session in sessions.list()):
            await websocket.close(WS_CLOSE_SESSION_NOT_FOUND)
            return
        await websocket.accept()
        await bridge(websocket, config.tmux.socket_name, config.terminal, session_id, cols, rows)

    @app.get("/api/files", dependencies=authenticated)
    def list_files(path: str) -> list[files.FileEntry]:
        return files.list_directory(scope.resolve(path))

    @app.post("/api/files/folder", dependencies=authenticated)
    def create_folder(body: CreateFolderRequest) -> dict[str, str]:
        folder = files.create_folder(scope.resolve(body.parent), body.name)
        return {"path": str(folder)}

    @app.post("/api/files/rename", dependencies=authenticated)
    def rename(body: RenameRequest) -> dict[str, str]:
        path = scope.resolve(body.path)
        ensure_no_session_inside(path)
        return {"path": str(files.rename(path, body.new_name))}

    @app.post("/api/files/transfer", dependencies=authenticated)
    def transfer_files(body: TransferRequest) -> dict[str, list[str]]:
        """Move (or copy) the paths into the folder; returns where each landed. Nothing is
        overwritten: a taken name gets a number."""
        folder = scope.resolve(body.folder)
        if not folder.is_dir():
            raise NotADirectoryError(str(folder))
        sources = [scope.resolve(path) for path in body.paths]
        for source in sources:
            if source in (scope.base_dir, scope.home):
                raise OutsideScopeError(str(source))
            # An agent works in its folder: moving it away from under it would break it.
            if not body.as_copy:
                ensure_no_session_inside(source)
        return {"paths": [str(path) for path in files.transfer_into(sources, folder, body.as_copy)]}

    def upload_destination(folder: str, subfolder: str) -> Path:
        """The folder an upload goes into: `subfolder` below `folder`, made if it is not there. It
        is checked again with the subfolder: a link in it must not lead out of the scope."""
        target_folder = scope.resolve(folder)
        if not target_folder.is_dir():
            raise NotADirectoryError(str(target_folder))
        destination = scope.resolve(str(files.upload_directory(target_folder, subfolder)))
        destination.mkdir(parents=True, exist_ok=True)
        return destination

    @app.post("/api/files/directory", dependencies=authenticated)
    def make_directory(body: DirectoryRequest) -> dict[str, str]:
        """Make `subfolder` below the folder (and the folders on the way): a dropped folder keeps
        its empty folders, too. One that is there already stays as it is."""
        return {"path": str(upload_destination(body.folder, body.subfolder))}

    @app.post("/api/files/upload", dependencies=authenticated)
    async def upload_file(
        folder: str, name: str, request: Request, subfolder: str = ""
    ) -> dict[str, str]:
        """Store the file in the request body in the folder, or in `subfolder` below it (made if
        it is not there: a dropped folder keeps its structure); returns its path. The name stays
        as it is (see upload_file_name), and one that is taken gets a number: nothing is
        overwritten."""
        destination = upload_destination(folder, subfolder)
        target, handle = files.create_new_file(destination, files.upload_file_name(name))
        await write_body(request, target, handle)
        return {"path": str(target)}

    @app.get("/api/files/content", dependencies=authenticated)
    def read_file(path: str) -> files.TextFile:
        return files.read_text(scope.resolve(path), max_edit_bytes)

    def served_file(path: Path, download: bool, sandbox: str = "sandbox") -> FileResponse:
        headers = {"X-Content-Type-Options": "nosniff"}
        # Opened directly, a file the agent wrote (an SVG, an HTML page) runs no script under
        # Agent-Orc's origin. A PDF is shown by the browser's own viewer, which the sandbox blocks.
        if mimetypes.guess_type(path.name)[0] != "application/pdf":
            headers["Content-Security-Policy"] = sandbox
        return FileResponse(
            path,
            filename=path.name,
            content_disposition_type="attachment" if download else "inline",
            headers=headers,
        )

    @app.post(f"/api/{NOTE_FILES_URL.removeprefix('api/')}", dependencies=authenticated)
    async def attach_to_note(name: str, request: Request) -> dict[str, str]:
        """Store a file for a note; returns where the note links to it."""
        target, handle = open_attachment(notes_dir(), name, clock)
        await write_body(request, target, handle)
        return {"url": f"{NOTE_FILES_URL}/{target.name}"}

    @app.get(f"/api/{NOTE_FILES_URL.removeprefix('api/')}/{{name}}", dependencies=authenticated)
    def note_file(name: str) -> FileResponse:
        path = notes_dir() / UPLOADS_DIR / name
        # Only files of the folder itself, never a path out of it.
        if Path(name).name != name or not path.is_file():
            raise FileNotFoundError(name)
        return served_file(path, download=False)

    @app.get("/api/files/raw", dependencies=authenticated)
    def raw_file(path: str, download: bool = False) -> FileResponse:
        """The file as it is: pictures for the viewer, anything else to download."""
        resolved = scope.resolve(path)
        if not resolved.is_file():
            raise FileNotFoundError(str(resolved))
        return served_file(resolved, download)

    @app.get("/api/files/view/{path:path}", dependencies=authenticated)
    def viewed_file(path: str, scripts: bool = False) -> FileResponse:
        """An HTML page shown as a page, with the path in the address. Without scripts it belongs
        to Agent-Orc's origin, so the login goes along for the styles and pictures it names beside
        it, and nothing in it runs. With scripts (asked for by the user) they run, but without that
        origin: they reach neither this page nor the login, and so neither the files beside it.
        Never both: a script with the origin could lift its sandbox."""
        resolved = scope.resolve("/" + path)
        if not resolved.is_file():
            raise FileNotFoundError(str(resolved))
        sandbox = "sandbox allow-scripts" if scripts else "sandbox allow-same-origin"
        return served_file(resolved, download=False, sandbox=sandbox)

    @app.post("/api/files/existing", dependencies=authenticated)
    def existing_files(body: ExistingPathsRequest) -> dict[str, dict[str, str]]:
        """Of the paths in an agent's output, those that exist in scope, so they can be opened."""
        found = files.existing_paths(scope.resolve(body.base), body.candidates)
        return {
            text: {"path": str(path), "kind": "folder" if path.is_dir() else "file"}
            for text, path in found.items()
            if scope.contains(path)
        }

    @app.put("/api/files/content", dependencies=authenticated)
    def write_file(body: WriteFileRequest) -> dict[str, str]:
        path = scope.resolve(body.path)
        version = files.write_text(path, body.content, body.expected_version, max_edit_bytes)
        return {"version": version}

    @app.post("/api/files/trash", dependencies=authenticated)
    def move_to_trash(body: PathRequest) -> dict[str, Any]:
        path = scope.resolve(body.path)
        if path in (scope.base_dir, scope.home):
            raise OutsideScopeError(str(path))
        ensure_no_session_inside(path)
        return asdict(trash.move(path))

    @app.get("/api/trash", dependencies=authenticated)
    def list_trash() -> list[dict[str, Any]]:
        return [asdict(entry) for entry in trash.list()]

    @app.post("/api/trash/restore", dependencies=authenticated)
    def restore(body: TrashEntryRequest) -> dict[str, str]:
        # Restoring writes to the original location, which must be in scope.
        scope.resolve(str(trash.entry(body.id).original_path.parent))
        return {"path": str(trash.restore(body.id))}

    @app.delete(
        "/api/trash/{entry_id}", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT
    )
    def delete_from_trash(entry_id: str) -> None:
        trash.delete(entry_id)

    @app.delete("/api/trash", dependencies=authenticated, status_code=status.HTTP_204_NO_CONTENT)
    def empty_trash() -> None:
        trash.empty()

    if pwa is not None:
        # Also over another machine's API: its page is this app's, so a reload gets this build,
        # whatever that machine runs.
        app.add_middleware(BuildIdHeader, build_id_file=pwa.build_id_file)
        # Mounted last, so the API routes above take precedence.
        app.mount("/", pwa, name="pwa")

    app.add_middleware(CloseBrokenOffAnswers)
    return app


def event_stream(events: AsyncGenerator[str], stopping: asyncio.Event) -> StreamingResponse:
    """Server-sent events, neither cached nor held back by a proxy, until the server stops."""
    return StreamingResponse(
        until_stopped(events, stopping),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


async def _speech_service_error(_request: Request, error: Exception) -> JSONResponse:
    """The TTS-Suite's own error code goes on (prefixed), so the page can say what it means."""
    # Registered for this type only; Starlette types its handlers with Exception.
    assert isinstance(error, speech_service.SpeechServiceError)
    return JSONResponse(
        {"error": f"{SPEECH_SERVICE_ERROR_PREFIX}{error.code}", "detail": str(error)},
        status_code=status.HTTP_502_BAD_GATEWAY,
    )


def _error_handler(status_code: int) -> Any:
    async def handle(_request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(
            {"error": type(error).__name__, "detail": str(error)}, status_code=status_code
        )

    return handle
