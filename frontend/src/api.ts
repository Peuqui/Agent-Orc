import { ref } from 'vue'
import type { GpuHold, GpuOrcHolds } from './gpuHolds'
import { hostOf, rootOf } from './hostPaths'
import type { PermissionSuggestion } from './permissionSuggestions'
import type { PowerAction, PowerPermissions } from './power'
import { answeredByProxyLogin } from './proxyLogin'
import { messageSent } from './sentMessage'

/** A model a profile offers at start; the note is shown beside it (e.g. until when it is free). */
export interface ModelChoice {
  name: string
  note: string | null
}

/** What the model dialog hands back: the agent (profile), its model if it has a choice, and the
 * level it runs with if it takes levels. */
export interface AgentChoice {
  profile: string
  model: string | null
  effort: string | null
}

export type ContextAction = 'clear' | 'compact'

export interface AgentProfile {
  name: string
  label: string
  /** Selectable reasoning effort; empty if the agent has none. */
  effort_levels: string[]
  /** The agent offers ultracode (workflow orchestration) next to the effort. */
  ultracode: boolean
  /** Switches its reasoning in place, without a restart (Claude: /effort). */
  effort_live: boolean
  /** Switches its model in place, without a restart (Claude: /model). */
  model_live: boolean
  /** What a running agent can do with its context in place (Claude: /clear, /compact). */
  context_actions: ContextAction[]
  /** Permission modes a session may start in; empty if the agent has none. */
  permission_modes: string[]
  /** A plain terminal, no agent: it may run next to a folder's agent. */
  terminal: boolean
  /** Where it keeps its conversations; agents with the same one go on with each other's. */
  conversations: string | null
  /** Offers a choice of models at start (GET agents/{name}/models). */
  models: boolean
  /** Shown in the start dialog when this profile is chosen; from the config. */
  hint: string | null
}

/** A file the agent changed (git working tree against the last commit); status as git puts it. */
export interface FileChange {
  path: string
  /** "M", "A", "D", "R", "??" (new, untracked), ... */
  status: string
}

export interface FileDiff {
  text: string
  /** Cut at the server's limit. */
  truncated: boolean
}

/** A text the user keeps for prompts used again and again. */
export interface PromptTemplate {
  label: string
  text: string
}

/** A message in AI-Connect, as its bridge stores it; timestamp in UTC (ISO). */
export interface PeerMessage {
  id: number
  from: string
  to: string
  content: string
  /** What came with it, e.g. an attached file. */
  context: string | null
  timestamp: string
}

/** A peer online in AI-Connect, with what it does right now. */
export interface Peer {
  name: string
  /** "busy", "idle", "waiting", ... */
  state: string | null
  state_detail: string | null
  /** The line it set on what it works on. */
  status: string | null
}

/** One line of AI-Connect's stream (GET peers/events, of this machine's own app). */
export type PeerEvent =
  | { event: 'peers'; peers: Peer[] }
  | ({ event: 'message' } & PeerMessage)
  | { event: 'history_end' }
  | { event: 'error'; kind: 'token_refused' | 'token_missing' | 'unreachable' | 'closed'; message?: string }

/** A note of a notebook; the text is Markdown. */
export interface Note {
  title: string
  text: string
}

export interface NoteFolder {
  name: string
  notes: Note[]
}

/** Notes, loose and in folders; one tab of the notes page. */
export interface Notebook {
  notes: Note[]
  folders: NoteFolder[]
}

/** Something deleted from the notebooks; it waits until restored or deleted for good. */
export interface NotesTrashEntry {
  id: string
  kind: 'notebook' | 'folder' | 'note'
  /** ISO time (UTC). */
  deleted_at: string
  /** The notebook it was in (a notebook: its name). */
  notebook: string
  /** The folder a note was in; null for a loose note, a folder or a notebook. */
  folder: string | null
  content: Notebook | NoteFolder | Note
}

/** One text the agent wrote while answering. */
export interface AnswerText {
  id: string
  /** ISO time (UTC). */
  time: string
  /** Markdown. */
  text: string
}

/** What the user typed while the agent was answering. */
export interface Interjection {
  id: string
  /** When it was typed (ISO, UTC). */
  time: string
  text: string
  /** Pictures that came with it (their content is not shown). */
  images: number
  /** The agent has not taken it yet. */
  pending: boolean
  /** The answer to a permission request (no, and what to do instead). */
  answer: boolean
}

/** A text typed into the agent that did not show up in its conversation in time. */
export interface Undelivered {
  id: string
  session_id: string
  /** When it was typed (ISO, UTC). */
  time: string
  text: string
}

/** A request of the user and the texts the agent wrote in answer, the last one the summary. */
export interface Turn {
  id: string
  time: string
  prompt: string
  /** Pictures that came with the request. */
  images: number
  texts: AnswerText[]
  interjections: Interjection[]
  stops: Stop[]
  auto_yes: AutoYes[]
}

/** A permission request Agent-Orc answered with yes after the countdown, without the user. */
export interface AutoYes {
  id: string
  time: string
  tool: string
  /** What was allowed: the command, the file, ... */
  subject: string
}

/** The answer was stopped here (Esc). */
export interface Stop {
  id: string
  time: string
  /** Agent-Orc pressed it after the handover was written, not the user. */
  by_handover: boolean
}

/** What the STT-Suite uses per device: its engine and the model, like "parakeet fp32". */
export interface DictationService {
  gpu: string
  cpu: string
  /** Whether a GPU worker sits on the machine of the service (the only GPU a "cuda" dictation uses). */
  gpu_loaded: boolean
  /** Whether a GPU worker sits on any machine (an "auto" dictation may run on another machine's GPU). */
  gpu_loaded_any: boolean
  cpu_loaded: boolean
  /** Seconds until the first idle GPU worker on any machine ends itself; null when none of them ever does. */
  gpu_ttl_remaining_seconds: number | null
}

/** A request spoken to the agent on the Echo and sent on (its time is when it was sent). */
export interface SpokenRequest {
  id: string
  time: string
  request: string
  /** The sentence as the recognition heard it, with the agent's name. */
  heard: string
  /** How well the spoken name matched the agent's, 0 to 1; null when none was spoken. */
  score: number | null
  /** The recording is still kept (it goes with a stopped agent and after some days). */
  recording: boolean
}

/** Claude's token consumption of one day, project and model. */
export interface ConsumptionRow {
  /** YYYY-MM-DD, local time. */
  day: string
  /** The folder the conversation ran in. */
  project: string
  model: string
  input: number
  cache_write: number
  cache_read: number
  output: number
  /** Answers. */
  messages: number
}

/** A permission request of an agent, waiting for the user (also asked in its terminal). */
export type DialogKey = 'up' | 'down' | 'enter' | 'escape'

export interface Approval {
  id: string
  tool: string
  /** What the tool would do: the command, the file, ... */
  subject: string
  description: string | null
  /** What Claude Code offers instead of asking again, as it sent them. */
  suggestions: PermissionSuggestion[]
  /** A plan approval: the plan in Markdown, approved with one of `modes` to work on in. */
  plan: string | null
  modes: string[]
  /** Claude's id of the subagent that asks; null for the main agent. */
  agent: string | null
  /** When the agent asked, in Unix seconds. */
  asked_at: number
  /** When it gets its automatic yes, in Unix seconds; null if it waits for the user. */
  auto_yes_at: number | null
  /** Why it waits for the user although the agent's automatic yes is on; null if it gets it or the switch is off. */
  auto_yes_refusal: AutoYesRefusal | null
}

export interface AutoYesRefusal {
  /** held: the user stopped its countdown. command: it contains words that always wait. */
  kind: 'held' | 'question' | 'plan' | 'command'
  /** For a command: where these words stand in it, with the rest of their line. */
  places: { before: string; word: string; after: string }[]
}

/** The answer to a request: yes (maybe with a suggestion, a plan with its mode), or no with what to
 * do instead; no without a message stops the agent, as Esc in the terminal. */
export interface ApprovalAnswer {
  allow: boolean
  suggestion?: number
  mode?: string
  message?: string
}

/** A prompt typed into an agent later: planned by the user, or the resume after its usage limit. */
export interface ScheduledPrompt {
  id: string
  session: string
  text: string
  /** Unix seconds. */
  at: number
  reason: 'user' | 'limit'
}

export interface ExistingPath {
  path: string
  kind: 'file' | 'folder'
}

export type HandoverProgress = 'asked' | 'working' | 'interrupting' | 'done' | 'advised' | 'cleared' | 'resumed'

export interface HandoverSettings {
  auto: boolean
  /** Hand over to a fresh session (/clear and the handover read in) instead of going on. */
  fresh: boolean
  advice_percent: number
  /** Where Claude Code compacts, as a share of the fill it reports. */
  compact_percent: number
  /** Due once less than this share is left before that point. */
  reserve_percent: number
}

export interface AgentSession {
  id: string
  profile: string
  path: string
  running: boolean
  exit_status: number | null
  created: number
  /** A plain terminal, next to the folder's agent if it has one. */
  terminal: boolean
  /** The model chosen at start (profiles with a choice of models). */
  chosen_model: string | null
  /** Sets a further agent in the folder apart from the first; null for the first. */
  suffix: string | null
  /** The time of the newest answer looked at, on any device ("" none yet). */
  answers_seen: string
  /** Changes with every entry the agent writes to its conversation (null: none yet). */
  transcript_version: string | null
  /** Typed while the agent works and not yet taken (Claude hands it over after the running step). */
  queued: Interjection[]
  /** Typed and not found in the agent's conversation in time; the server never types it again. */
  undelivered: Undelivered[]
  // Permission requests the terminal waits for: with one, a sent message is its answer (no, and
  // what to do instead); with more, the message field is locked.
  awaiting_answers: number
  /** A dialog waiting in the terminal that no permission request stands for. */
  dialog: { id: string; text: string; since: number } | null
  // Set while a request Claude put back into the terminal's input field waits to be taken into
  // the message field (claimTakenBack).
  taken_back: string | null
  // Seconds since 1970, when the agent last stopped before its answer began: the conversation
  // holds no trace of that.
  stopped_early: number | null
  /** The folder's name, with the suffix of a further agent. */
  name: string
  /** The levels its slider offers: the profile's, or those of the chosen model. */
  effort_levels: string[]
  /** Why the levels could not be told (its slider is missing then); null when they could. */
  effort_levels_problem: string | null
  /** The card gate turned its request away while GPU-Orc holds the cards; null when it does not wait. */
  waiting_for_cards: { reason: string; since: string } | null
  /** Reported by the agent itself (Claude: via `agent-orc statusline`); null until it reports. */
  model: string | null
  effort: string | null
  /** The agent is working on an answer (reported by its hooks). */
  busy: boolean
  /** Subagents or workflows still run, also while the agent itself rests (read from its screen). */
  subagents: boolean
  /** Stored for the folder; the agent reads it at start. */
  ultracode: boolean
  /** Permission mode the folder's sessions start in (the configured one until the folder has
   * its own); null for agents without permission modes. */
  permission_mode: string | null
  approvals: Approval[]
  /** Earliest first; typed once due and the agent is idle. */
  scheduled: ScheduledPrompt[]
  /** Runs in a git worktree of its own (removable once ended). */
  worktree: boolean
  /** Handing over to a fresh session (handover.py): advised from the advice share of the context
   * on, due from the threshold on (just below Claude Code's own compaction); where it stands. */
  handover: { recommended: boolean; due: boolean; progress: HandoverProgress | null }
  /** When the window ends: the last request (Unix seconds) plus its window; the age turns amber
   * warning_seconds before. `kind` says what ends: the prompt cache, or the local model that its
   * server unloads. Null until the agent has answered. */
  cache: { last_request: number; window_seconds: number; warning_seconds: number; kind: 'prompt_cache' | 'model' } | null
  /** Keeping the prompt cache or the local model warm (keepwarm.py): whether the profile has it, whether it is on for
   * this agent, and the prompts typed during this rest. */
  /** Permission requests get a yes after a countdown, except shell commands with one of `always_ask`. */
  /** `last_given`: when the agent last got its yes without the user (ISO, UTC). */
  auto_yes: { available: boolean; enabled: boolean; always_ask: string[]; last_given: string | null }
  keep_warm: { available: boolean; enabled: boolean; pings: number; max_pings: number }
  /** The answers show every text the agent wrote (the default), not only the summaries. Kept by
   * the server for every device, until the agent's session ends. */
  answers_all: boolean
  /** A reasoning change waits until the current answer is finished. */
  effort_pending: boolean
  pending_effort: string | null
  pending_ultracode: boolean | null
  /** A model change of a busy agent waits until the current answer is finished. */
  pending_model: string | null
  /** Occupied context in tokens and as the share Claude reports (against the window it works
   * with, not the nominal one); null when unknown. */
  context_tokens: number | null
  context_percent: number | null
}

/** One usage window of an account, e.g. five hours or a week; resets_at in Unix seconds. */
export interface QuotaWindow {
  used_percentage: number
  resets_at: number
}

/** Usage limits of an agent profile; windows stay empty until the agent has reported them. */
export interface AgentQuota {
  profile: string
  label: string
  windows: Record<string, QuotaWindow>
}

/** Reasoning of an agent, stored per folder: effort (null: the agent's default) and ultracode. */
export interface Reasoning {
  effort: string | null
  ultracode: boolean
}

/** Where the STT-Suite transcribes: the GPU is near instant, the CPU slower but always there; auto lets the
 * service walk its own list (GPU first, the CPU last). */
export type DictationDevice = 'cuda' | 'cpu' | 'auto'

/** Several agents side by side, as the workspace page arranges them. How many columns fill the screen and how wide they are is
 * kept in each browser (useWorkspaceTab.ts), not on the server: screens differ. */
export interface Workspace {
  /** Open agents, in column order. */
  tabs: string[]
  /** The agent whose column is the active one (the red one). */
  active: string | null
}

/** The unnamed workspace and the named ones by name. */
export interface WorkspaceSet {
  unnamed: Workspace
  named: Record<string, Workspace>
}

export interface FileEntry {
  name: string
  path: string
  is_dir: boolean
  size: number
  modified: number
}

export interface ScopeState {
  root: string
  base_dir: string
  seconds_unlocked: number
  unlock_minutes: number
  /** False on a machine without a login (controlled over SSH): nothing to confirm with. */
  password_required: boolean
}

export interface TrashEntry {
  id: string
  original_path: string
  deleted_at: string
  is_dir: boolean
}

export interface TextFile {
  content: string
  /** Opaque version token; compare and send back unchanged. */
  version: string
}

export type Modifier = 'ctrl' | 'alt'

export interface TerminalKey {
  label: string
  send: string | null
  modifier: Modifier | null
  /** A text key (macro): Enter follows the text, as when sending from the input field. */
  submit: boolean
  /** What the key does, shown as its tooltip. */
  title: string | null
}

export interface TerminalSettings {
  keys: TerminalKey[][]
  /** The user arranged the keys (for every device); otherwise the config's hold. */
  keys_arranged: boolean
}

/** A project's conversations for the clean-up list. */
export interface ProjectConversations {
  /** The name of Claude's transcript directory, to address deletions. */
  directory: string
  folder: string
  conversations: CleanupConversation[]
}

/** What another machine is like: its Agent-Orc answers; the machine is there but its Agent-Orc does not;
 * the machine is there but nothing listens on its SSH port; or it is not there at all. */
export type HostStatus = 'online' | 'service_off' | 'ssh_down' | 'off'

export interface HostsState {
  /** This machine's name. */
  self: string
  hosts: { name: string; state: HostStatus; /** The config tells how to wake it (Wake-on-LAN). */ can_wake: boolean }[]
}

export interface CleanupConversation extends Conversation {
  /** An agent runs in it or it was written to just now: cannot be deleted. */
  in_use: boolean
}

export interface Conversation {
  id: string
  title: string
  modified: number
  size: number
  /** Written to in the last minutes: probably still open elsewhere, e.g. in VS Code. */
  recently_active: boolean
}

/** An earlier conversation whose messages contain the searched words. */
export interface ConversationHit {
  id: string
  title: string
  modified: number
  /** Where the words were found first, with some context. */
  excerpt: string
  matches: number
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    /** From the Retry-After header of a login lockout. */
    readonly retryAfterSeconds: number | null,
  ) {
    super(message)
  }
}

/** null until the first request tells whether the login cookie is valid. */
export const authenticated = ref<boolean | null>(null)

/** The version of the server this page talks to (pyproject.toml's, via /api/me); null until known. */
export const appVersion = ref<string | null>(null)

/** The server runs a different build than this page: it needs a reload. */
export const newVersion = ref(false)

/** Whether the last request reached this machine's app: false from a request that got no answer
 * until the next one that does. Shown as a lasting notice instead of a message per failed request. */
export const serverReachable = ref(true)

const NO_CONTENT = 204
// Sent by the server with the id of its installed build (agent_orc.api.BUILD_ID_HEADER).
const BUILD_ID_HEADER = 'X-Build-Id'
export const NETWORK_ERROR = 'NetworkError'
/** Before the TTS-Suite's own error code (agent_orc.api.SPEECH_SERVICE_ERROR_PREFIX): errors.tts.<code>. */
export const SPEECH_SERVICE_ERROR_PREFIX = 'tts.'
/** What a reverse proxy answers while the app behind it is down (502 Bad Gateway, 503, 504). */
const PROXY_UNREACHABLE_STATUSES = [502, 503, 504]

/** The machine whose app this page is (served below /hosts/<name>/ by this machine's own), if it
 * is not this machine's own. */
export const currentHost = hostOf(new URL(document.baseURI).pathname)

/** The address of this machine's own app, from wherever the page is. */
export function rootAddress(): string {
  const root = new URL(document.baseURI)
  root.pathname = rootOf(root.pathname)
  root.search = ''
  root.hash = ''
  return root.href
}

/** The part of an address that leads to another machine's app (empty for this machine's own). */
export function hostPrefix(host: string | null | undefined): string {
  return host == null ? '' : `hosts/${encodeURIComponent(host)}/`
}

/** How much text an engine is given at once. */
export type TtsUnit = 'sentence' | 'paragraph' | 'whole'

/** A row of the TTS service's catalog: an engine on a machine (host null: the service's own). */
export interface TtsCatalogRow {
  engine: string
  host: string | null
  label: Record<string, string>
  label_short: Record<string, string>
  unit_default: TtsUnit
  cloud: boolean
  needs_gpu: boolean
  status: string
  installed: boolean
}

/** An engine on a machine as the user set it; the list is the order of speaking. */
export interface TtsEntry {
  engine: string
  host: string | null
  unit: TtsUnit
  enabled: boolean
  /** The service still offers it; one it does not stays in the list but is never sent. */
  offered: boolean
}

/** What the user chose of the TTS service: the entries, and one voice per engine. */
/** What the user sets for an engine in place of the service's own values; null: the service decides. */
export interface TtsTuning {
  speed: number | null
  pitch: number | null
}

export interface TtsChoices {
  entries: TtsEntry[]
  paragraph_pause_ms: number
  prefer_loaded: boolean
  /** The service's own list (set on its page) speaks instead of the entries; voice, speed and pitch
   * per engine still go along. */
  auto: boolean
  voices: Record<string, string>
  /** Speed and pitch per engine, sent with every reading. */
  tuning: Record<string, TtsTuning>
}

/** The settings that are the same on every device, kept on the server (shared_settings.py has the defaults). */
export interface SharedSettings {
  speech_rate: number | null
  speech_pitch: number | null
  speech_announce_name: boolean
  speech_max_chars: number
  speech_voices: Record<string, string>
  keep_warm_max_pings: number
  auto_yes_seconds: number
}

interface SendOptions {
  body?: unknown
  upload?: Blob
  query?: Record<string, string>
  host?: string | null
  fromRoot?: boolean
  /** Ends the request (an answer that is read as a stream and may be given up). */
  signal?: AbortSignal
}

/** No HTTP answer at all (server down, network gone) or one that broke off on the way: this machine's
 * app not reached, shown as the lasting notice (serverReachable) instead of a message per request. A
 * request the caller gave up says nothing about the server. */
function unreached(error: unknown, signal: AbortSignal | null | undefined): ApiError {
  if (!signal?.aborted) serverReachable.value = false
  return new ApiError(0, NETWORK_ERROR, String(error), null)
}

/** fetch for whatever this machine's app serves (the API, recordings, files): a request that got no
 * answer rejects as the app not reached (27.11.: three direct fetches showed "TypeError: Failed to
 * fetch" as a message each while the phone's connection hung). */
export async function fetchServed(url: URL | string, init: RequestInit = {}): Promise<Response> {
  try {
    return await fetch(url, init)
  } catch (error) {
    throw unreached(error, init.signal)
  }
}

/** A body read from an answer of the app (`response.json()`, `.arrayBuffer()`, a stream's `read()`):
 * one that breaks off on the way (a TypeError; malformed JSON is a SyntaxError) is the app not
 * reached too. */
export async function readServed<T>(body: Promise<T>, signal?: AbortSignal | null): Promise<T> {
  try {
    return await body
  } catch (error) {
    if (error instanceof TypeError) throw unreached(error, signal)
    throw error
  }
}

/** The answer of the app to the request, once it is a success; an error answer is an ApiError. The
 * body is not read yet. Of `options`: body is sent as JSON, upload (e.g. recorded audio) as it is;
 * `host` asks that machine's app (null: this machine's own, the Zentrale), `fromRoot` this machine's own;
 * without either, the app of the machine whose page this is. */
async function fetchApi(method: string, path: string, options: SendOptions = {}): Promise<Response> {
  // Relative to the page, so the app also works under a reverse-proxy sub-path (and below
  // /hosts/<name>/, where it is another machine's). A machine named is named from this one's own.
  const base = options.fromRoot || options.host !== undefined ? rootAddress() : document.baseURI
  const url = new URL(`${hostPrefix(options.host)}api/${path}`, base)
  for (const [key, value] of Object.entries(options.query ?? {})) {
    url.searchParams.set(key, value)
  }
  let headers: Record<string, string> = {}
  let body: BodyInit | undefined
  if (options.upload !== undefined) {
    headers = { 'Content-Type': options.upload.type }
    body = options.upload
  } else if (options.body !== undefined) {
    headers = { 'Content-Type': 'application/json' }
    body = JSON.stringify(options.body)
  }
  const response = await fetchServed(url, { method, credentials: 'same-origin', headers, body, signal: options.signal })
  // What is not JSON did not come from the app: the reverse proxy without a backend (a restart,
  // a deploy) is the app not reached either.
  const isJson = response.headers.get('Content-Type')?.includes('application/json') ?? false
  const proxyWithoutApp = !isJson && PROXY_UNREACHABLE_STATUSES.includes(response.status)
  serverReachable.value = !proxyWithoutApp
  if (answeredByProxyLogin(response.redirected, response.headers.get('Content-Type'))) {
    // The reverse proxy's login has run out: reloading the page goes through the proxy again (the
    // service worker does not answer navigations, vite.config.ts), which shows its login page and
    // then sends the user back here.
    window.location.reload()
    throw new ApiError(0, NETWORK_ERROR, 'login of the reverse proxy has run out', null)
  }
  // Every page is this machine's own app's, and it sends its build with every answer, also with
  // another machine's (api.py): each says whether the page is out of date.
  checkBuild(response)
  // Another machine's app has no login: it is this machine's that has run out.
  if (response.status === 401 && path !== 'login' && path !== 'scope/unlock') authenticated.value = false
  if (!response.ok) {
    // Not JSON and not the proxy without a backend: an uncaught error of the server, which answers
    // in plain text.
    if (!isJson) {
      if (proxyWithoutApp) throw new ApiError(0, NETWORK_ERROR, String(response.status), null)
      throw new ApiError(response.status, `http${response.status}`, `${response.status} ${response.statusText}`, null)
    }
    const data = await readServed(response.json(), options.signal)
    // Agent-Orc errors carry {error, detail}; FastAPI's own errors only {detail}.
    const code: string = data.error ?? `http${response.status}`
    const detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    const retryAfter = response.headers.get('Retry-After')
    throw new ApiError(response.status, code, detail, retryAfter === null ? null : Number(retryAfter))
  }
  return response
}

async function send<T>(method: string, path: string, options: SendOptions = {}): Promise<T> {
  const response = await fetchApi(method, path, options)
  return response.status === NO_CONTENT ? (undefined as T) : ((await readServed(response.json(), options.signal)) as T)
}

function checkBuild(response: Response): void {
  const serverBuild = response.headers.get(BUILD_ID_HEADER)
  // The Vite dev server's page is no installed build, so there is nothing to compare.
  if (!import.meta.env.DEV && serverBuild !== null && serverBuild !== __BUILD_ID__) {
    newVersion.value = true
  }
}

/** The calls to the app of `host` (null: this machine's own; another machine's is below
 * /hosts/<name>/), or to the app of the machine whose page this is without `host`. A call with its
 * own `host` or `fromRoot` goes where it says. */
function createApi(host?: string | null) {
  const request = <T>(method: string, path: string, options: Parameters<typeof send>[2] = {}) =>
    send<T>(method, path, options.fromRoot ? options : { host, ...options })
  return {
    // The login is this machine's own app's, the only one there is.
    login: (password: string) => request<void>('POST', 'login', { body: { password }, fromRoot: true }),
    logout: () => request<void>('POST', 'logout', { fromRoot: true }),
    me: () => request<{ authenticated: boolean; version: string }>('GET', 'me', { fromRoot: true }),

    scope: () => request<ScopeState>('GET', 'scope'),
    unlock: (password: string) => request<ScopeState>('POST', 'scope/unlock', { body: { password } }),
    /** Where files and new agents begin, on the machine whose app this is. */
    setBaseDir: (path: string, password: string) =>
      request<ScopeState>('PUT', 'scope/base-dir', { body: { path, password } }),
    lock: () => request<ScopeState>('POST', 'scope/lock'),

    agents: () => request<AgentProfile[]>('GET', 'agents'),
    terminalSettings: () => request<TerminalSettings>('GET', 'terminal', { fromRoot: true }),
    /** Stores the extra keys for every device. */
    arrangeKeys: (rows: TerminalKey[][]) => request<void>('PUT', 'terminal/keys', { body: rows, fromRoot: true }),
    /** Back to the extra keys of the config. */
    resetKeys: () => request<void>('DELETE', 'terminal/keys', { fromRoot: true }),
    sessions: () => request<AgentSession[]>('GET', 'sessions'),
    /** This machine's name and the others', from this machine's own app (also from another's page). */
    hosts: () => request<HostsState>('GET', 'hosts', { fromRoot: true }),
    /** The hold of each GPU-Orc the backends of this machine name, or why one could not be asked. */
    gpuOrcHolds: () => request<GpuOrcHolds[]>('GET', 'gpu-orc/holds', { fromRoot: true }),
    /** A person hands the cards to the requested hold of `owner` at the GPU-Orc of the backend. */
    grantGpuOrcHold: (backend: string, owner: string) =>
      request<GpuHold>('POST', 'gpu-orc/holds/grant', { body: { backend, owner }, fromRoot: true }),
    /** A person asks `owner` to end its hold at the GPU-Orc of the backend: a requested hold is
     * withdrawn at once (`hold` null), an active one stays, marked, until its owner lets go. */
    askGpuOrcHoldEnd: (backend: string, owner: string) =>
      request<{ hold: GpuHold | null }>('POST', 'gpu-orc/holds/end', { body: { backend, owner }, fromRoot: true }),
    /** A person lets go of the hold of `owner` at once, for an owner that does not react to the
     * request for the end; a hold that another owner took meanwhile is refused, never ended. */
    releaseGpuOrcHold: (backend: string, owner: string) =>
      request<void>('POST', 'gpu-orc/holds/release', { body: { backend, owner }, fromRoot: true }),
    /** Sends the machine its Wake-on-LAN packet (to the target of the config); it does not wait for the machine. */
    wakeHost: (host: string) => request<void>('POST', `hosts/${encodeURIComponent(host)}/wake`, { fromRoot: true }),
    /** What the machine's own config lets this one do to it (put it to sleep, switch it off). */
    hostPower: (host: string) => request<PowerPermissions>('GET', 'power', { host, fromRoot: true }),
    /** Puts the machine to sleep or switches it off; the machine may be gone before the answer arrives. */
    powerHost: (host: string, action: PowerAction) =>
      request<void>('POST', `power/${action}`, { host, fromRoot: true }),
    /** The agents of another machine, as that machine's own app reports them. */
    hostSessions: (host: string) => request<AgentSession[]>('GET', 'sessions', { host, fromRoot: true }),
    /**
     * reasoning is stored for the folder; conversation resumes that earlier conversation,
     * resume the last one.
     */
    startSession: (
      profile: string,
      path: string,
      resume: boolean,
      reasoning: Reasoning,
      conversation: string | null = null,
      /** Start in a new git worktree on this new branch. */
      worktree: string | null = null,
      /** For profiles with a choice of models (AgentProfile.models). */
      model: string | null = null,
      /** The workspace the agent joins (null: the one it is in; "": the unnamed one). */
      workspace: string | null = null,
      /** Sets a further agent in the folder apart from the first (required once that one runs). */
      suffix: string | null = null,
    ) =>
      request<AgentSession>('POST', 'sessions', {
        body: { profile, path, model, resume, ...reasoning, conversation, worktree, workspace, suffix },
      }),
    /** Moves an agent to a workspace ("": the unnamed one); the server keeps it, every device shows it. */
    moveSession: (sessionId: string, workspace: string) =>
      request<void>('PUT', `sessions/${encodeURIComponent(sessionId)}/workspace`, { body: { workspace } }),
    /** The models a profile offers at start (e.g. the local ones of llama-swap). */
    agentModels: (profile: string) => request<ModelChoice[]>('GET', `agents/${encodeURIComponent(profile)}/models`),
    /** The levels the profile takes with this model; empty: no level at all. */
    agentLevels: (profile: string, model: string) =>
      request<string[]>('GET', `agents/${encodeURIComponent(profile)}/levels`, { query: { model } }),
    /** Removes the worktree of an ended agent and its card; the branch only if merged. */
    removeWorktree: (sessionId: string) =>
      request<{ branch: string; branch_deleted: boolean }>(
        'POST',
        `sessions/${encodeURIComponent(sessionId)}/remove-worktree`,
      ),
    conversations: (profile: string, path: string) =>
      request<Conversation[]>('GET', 'conversations', { query: { profile, path } }),
    searchConversations: (profile: string, path: string, query: string) =>
      request<ConversationHit[]>('GET', 'conversations/search', { query: { profile, path, query } }),
    /** The reasoning the agent of this profile, folder and suffix last had (to preselect). */
    storedReasoning: (profile: string, path: string, suffix: string | null) =>
      request<Reasoning>('GET', 'effort', { query: suffix === null ? { profile, path } : { profile, path, suffix } }),
    /**
     * Stores the folder's reasoning and resumes the agent (it reads it only at start).
     * Without `immediately` a busy agent first finishes its answer; then applied is false.
     */
    changeReasoning: (sessionId: string, reasoning: Reasoning, immediately: boolean) =>
      request<{ applied: boolean }>('POST', `sessions/${encodeURIComponent(sessionId)}/effort`, {
        body: { ...reasoning, immediately },
      }),
    /** Answers a permission request in the agent's place of the terminal prompt. */
    /** `suggestion`: index of the request's suggestion to apply with the allowance ("don't ask again"). */
    pressDialogKey: (sessionId: string, key: DialogKey) =>
      request<void>('POST', `sessions/${encodeURIComponent(sessionId)}/dialog-key`, { body: { key } }),
    /** Everything the waiting tool call was made with. */
    approvalInput: (sessionId: string, requestId: string) =>
      request<Record<string, unknown>>('GET', `sessions/${encodeURIComponent(sessionId)}/approval/${requestId}`),
    holdApproval: (sessionId: string, requestId: string) =>
      request<void>('POST', `sessions/${encodeURIComponent(sessionId)}/approval/${requestId}/hold`),
    answerApproval: (sessionId: string, requestId: string, answer: ApprovalAnswer) =>
      request<void>('POST', `sessions/${encodeURIComponent(sessionId)}/approval`, {
        body: { request: requestId, ...answer },
      }),
    changes: (sessionId: string) =>
      request<FileChange[]>('GET', `sessions/${encodeURIComponent(sessionId)}/changes`),
    changeDiff: (sessionId: string, path: string) =>
      request<FileDiff>('GET', `sessions/${encodeURIComponent(sessionId)}/changes/diff`, { query: { path } }),
    promptTemplates: () => request<PromptTemplate[]>('GET', 'prompt-templates', { fromRoot: true }),
    storePromptTemplates: (templates: PromptTemplate[]) =>
      request<void>('PUT', 'prompt-templates', { body: templates, fromRoot: true }),
    /** The consumption on this machine, or on another (`host`). A page of another machine's app asks
     * this machine's own, too: it sums them all. */
    consumption: (host?: string) => request<ConsumptionRow[]>('GET', 'consumption', { host, fromRoot: true }),
    /** Resumes the agent in its own session; a running answer and background tasks end. */
    restartSession: (sessionId: string, model: string | null = null, effort: string | null = null) =>
      request<AgentSession>('POST', `sessions/${encodeURIComponent(sessionId)}/restart`, { body: { model, effort } }),
    /** Switches the agent to the model: in place if it can, otherwise by resuming it; applied is
     * false while a busy agent finishes its answer first. */
    changeModel: (sessionId: string, model: string, effort: string | null) =>
      request<{ applied: boolean }>('POST', `sessions/${encodeURIComponent(sessionId)}/model`, {
        body: { model, effort },
      }),
    /** Starts another agent (profile) in the session's place; a running answer and background
     * tasks end. The conversation goes on if both keep it in the same place. */
    changeProfile: (sessionId: string, choice: AgentChoice) =>
      request<AgentSession>('POST', `sessions/${encodeURIComponent(sessionId)}/profile`, { body: choice }),
    /** Types the prompt into the agent at `at` (Unix seconds), once it is idle. */
    schedulePrompt: (sessionId: string, text: string, at: number) =>
      request<ScheduledPrompt>('POST', `sessions/${encodeURIComponent(sessionId)}/scheduled`, {
        body: { text, at },
      }),
    cancelScheduled: (promptId: string) =>
      request<void>('DELETE', `scheduled/${encodeURIComponent(promptId)}`),
    /** The agent's answers up to this time were looked at (the server only goes forward). */
    markAnswersSeen: (sessionId: string, time: string) =>
      request<void>('PUT', `sessions/${encodeURIComponent(sessionId)}/answers-seen`, { body: { time } }),
    /** The user took note of a text that did not arrive (idempotent: another device may have done so). */
    dropUndelivered: (sessionId: string, id: string) =>
      request<void>('DELETE', `sessions/${encodeURIComponent(sessionId)}/undelivered/${encodeURIComponent(id)}`),
    /** The text of a request moved out of the terminal's input field, given to one page only. */
    claimTakenBack: (sessionId: string) =>
      request<{ text: string | null }>('POST', `sessions/${encodeURIComponent(sessionId)}/taken-back`),
    /** Types the message into the agent and submits it (the server types, then presses Enter). */
    sendMessage: (sessionId: string, text: string) =>
      request<void>('POST', `sessions/${encodeURIComponent(sessionId)}/message`, { body: { text } }).then(messageSent),
    /** Types the same prompt into each of the (running) agents and submits it. */
    broadcast: (sessionIds: string[], text: string) =>
      request<void>('POST', 'broadcast', { body: { sessions: sessionIds, text } }).then(messageSent),
    /** The prompt as each of the (running) agents would get it, by session id, typed nowhere. */
    broadcastDrafts: (sessionIds: string[], text: string) =>
      request<Record<string, string>>('POST', 'broadcast/drafts', { body: { sessions: sessionIds, text } }),
    /** Types the handover request into the agent. */
    requestHandover: (sessionId: string) =>
      request<void>('POST', `sessions/${encodeURIComponent(sessionId)}/handover`),
    setKeepWarm: (sessionId: string, enabled: boolean) =>
      request<void>('PUT', `sessions/${encodeURIComponent(sessionId)}/keep-warm`, { body: { enabled } }),
    setAutoYes: (sessionId: string, enabled: boolean) =>
      request<void>('PUT', `sessions/${encodeURIComponent(sessionId)}/auto-yes`, { body: { enabled } }),
    setAnswersMode: (sessionId: string, allTexts: boolean) =>
      request<void>('PUT', `sessions/${encodeURIComponent(sessionId)}/answers-mode`, { body: { all_texts: allTexts } }),
    /** Whether handovers are asked for by themselves, and from which shares of the context. The user's,
     * kept by this machine's own app, which hands the switches on to the other machines (api.py). */
    handover: () => request<HandoverSettings>('GET', 'handover', { fromRoot: true }),
    setHandover: (auto: boolean, fresh: boolean) =>
      request<void>('PUT', 'handover', { body: { auto, fresh }, fromRoot: true }),
    /** Takes effect at the agent's next start. */
    changePermissionMode: (sessionId: string, mode: string) =>
      request<void>('PUT', `sessions/${encodeURIComponent(sessionId)}/permission-mode`, { body: { mode } }),
    cancelEffortChange: (sessionId: string) =>
      request<void>('DELETE', `sessions/${encodeURIComponent(sessionId)}/effort`),
    /** Empties or shrinks the context of an idle agent, without a restart. */
    changeContext: (sessionId: string, action: ContextAction) =>
      request<void>('POST', `sessions/${encodeURIComponent(sessionId)}/context/${action}`),
    cancelModelChange: (sessionId: string) =>
      request<void>('DELETE', `sessions/${encodeURIComponent(sessionId)}/model`),
    stopSession: (id: string) => request<void>('DELETE', `sessions/${encodeURIComponent(id)}`),
    /** The terminal as plain text, for selecting and copying. */
    /** Where a picture of a request or of something typed during an answer is served (index from 0). */
    answerImageUrl: (sessionId: string, entryId: string, index: number) =>
      `api/sessions/${encodeURIComponent(sessionId)}/images/${encodeURIComponent(entryId)}/${index}`,
    /** Whether answers can be read on the Echo, what the settings call it, the rooms connected now, the longest text. */
    // AI-Connect is one for all machines, and this machine's own app reads it along: its pages (and
    // those of another machine's app) ask this one.
    peers: () => request<{ configured: boolean; user_name: string }>('GET', 'peers', { fromRoot: true }),
    peerMessage: (to: string[], content: string) =>
      request<{ sent: { to: string; id: number; online: boolean }[] }>('POST', 'peers/message', { body: { to, content }, fromRoot: true }),

    // Dictation, reading aloud and the shared settings belong to the user and their devices, not to the
    // machine an agent runs on: this machine's own app serves them, also to another machine's page.
    /** Whether a TTS-Suite service reads answers aloud, and what it is called. */
    tts: () => request<{ configured: boolean; label: string }>('GET', 'tts', { fromRoot: true }),
    /** What the service can speak with (each engine on each machine), and the voices of an engine. */
    ttsCatalog: () => request<TtsCatalogRow[]>('GET', 'tts/catalog', { fromRoot: true }),
    ttsVoices: (engine: string) => request<{ id: string; label: string }[]>('GET', 'tts/voices', { query: { engine }, fromRoot: true }),
    /** Which engines speak, in which order and with which voice (what the catalog has now is in it). */
    ttsChoices: () => request<TtsChoices>('GET', 'tts/choices', { fromRoot: true }),
    /** The shared settings, all of them. */
    settings: () => request<SharedSettings>('GET', 'settings', { fromRoot: true }),
    /** Changes some of the shared settings (by name); answers with all of them. */
    changeSettings: (change: Partial<SharedSettings>) => request<SharedSettings>('PATCH', 'settings', { body: change, fromRoot: true }),
    storeTtsChoices: (choices: TtsChoices) => request<void>('PUT', 'tts/choices', { body: choices, fromRoot: true }),
    /** The service's frames of audio for the text (see audioFrames.ts), read as they come. `speed` and `pitch`
     * override the service's own (see TtsChoices for those set per engine); null: the service's values apply. */
    ttsSpeak: (text: string, language: string, speed: number | null, pitch: number | null, signal: AbortSignal) =>
      fetchApi('POST', 'tts/speak', { body: { text, language, speed, pitch }, fromRoot: true, signal }),
    announce: () =>
      request<{ configured: boolean; rooms: string[]; max_chars: number; label: string }>('GET', 'announce', { fromRoot: true }),
    /** Has the text said on the Echo of the room ("*": all); returns once it is queued. */
    announceTexts: (room: string, texts: string[], speaker: string) =>
      request<void>('POST', 'announce', { body: { room, texts, speaker }, fromRoot: true }),
    /** Where a picture attached for the agent is served (the file name in its uploads folder). */
    uploadUrl: (sessionId: string, name: string) =>
      `api/sessions/${encodeURIComponent(sessionId)}/uploads/${encodeURIComponent(name)}`,
    /** The last requests of the user with the agent's texts, oldest first (no thoughts or tools). */
    /** `sinceTurn`: the newest request held; only it and the newer ones come (see mergeTurns). */
    answers: (sessionId: string, turns: number, sinceTurn?: string) =>
      request<Turn[]>('GET', `sessions/${encodeURIComponent(sessionId)}/answers`, {
        query: { turns: String(turns), ...(sinceTurn === undefined ? {} : { since_turn: sinceTurn }) },
      }),
    /** Where the recording of something said on the Echo is served (the id of its entry). */
    recordingUrl: (id: string) => `api/voice/${encodeURIComponent(id)}/audio`,
    /** What was spoken to the agent on the Echo, to mark those requests in its answers. */
    spoken: (sessionId: string) => request<SpokenRequest[]>('GET', `sessions/${encodeURIComponent(sessionId)}/voice`),
    sessionText: (id: string) =>
      request<{ text: string }>('GET', `sessions/${encodeURIComponent(id)}/text`),

    // The usage limits belong to the account, which this machine's own app reports (the machine
    // that serves the page); a page of another machine's app asks this one, too.
    quota: () => request<AgentQuota[]>('GET', 'quota', { fromRoot: true }),
    /** Folders of the agent cards in the order the user arranged them (kept on the server). */
    cardOrder: () => request<string[]>('GET', 'card-order'),
    arrangeCards: (folders: string[]) => request<void>('PUT', 'card-order', { body: { folders } }),

    /** The server's public key a device subscribes to push messages with. */
    pushKey: () => request<{ key: string }>('GET', 'push/key', { fromRoot: true }),
    subscribePush: (subscription: PushSubscriptionJSON) =>
      request<void>('POST', 'push/subscriptions', { body: subscription, fromRoot: true }),
    unsubscribePush: (endpoint: string) =>
      request<void>('DELETE', 'push/subscriptions', { query: { endpoint }, fromRoot: true }),
    /** A sample message to every subscribed device; returns how many took it. */
    testPush: () => request<{ delivered: number }>('POST', 'push/test', { fromRoot: true }),

    /** Every workspace, as the server keeps them for all devices. */
    workspaces: () => request<WorkspaceSet>('GET', 'workspaces'),
    /** An agent leaves its other workspaces: it lives in one. */
    storeUnnamedWorkspace: (workspace: Workspace) =>
      request<void>('PUT', 'unnamed-workspace', { body: workspace }),
    storeWorkspace: (name: string, workspace: Workspace) =>
      request<void>('PUT', `workspaces/${encodeURIComponent(name)}`, { body: workspace }),
    deleteWorkspace: (name: string) => request<void>('DELETE', `workspaces/${encodeURIComponent(name)}`),

    /** Every notebook by name, in tab order, as the server keeps them for all devices. */
    notebooks: () => request<Record<string, Notebook>>('GET', 'notebooks'),
    /** Stores the whole notebook; a new name adds a tab. */
    storeNotebook: (name: string, notebook: Notebook) =>
      request<void>('PUT', `notebooks/${encodeURIComponent(name)}`, { body: notebook }),
    renameNotebook: (name: string, newName: string) =>
      request<void>('PUT', `notebooks/${encodeURIComponent(name)}/name`, { body: { name: newName } }),
    /** Into the notes' trash, like a folder or a note. */
    deleteNotebook: (name: string) => request<void>('DELETE', `notebooks/${encodeURIComponent(name)}`),
    deleteNoteFolder: (name: string, folder: number) =>
      request<void>('DELETE', `notebooks/${encodeURIComponent(name)}/folders/${folder}`),
    /** A loose note (folder null) or one of that folder. */
    deleteNote: (name: string, folder: number | null, note: number) =>
      request<void>(
        'DELETE',
        `notebooks/${encodeURIComponent(name)}/notes/${note}${folder === null ? '' : `?folder=${folder}`}`,
      ),
    notesTrash: () => request<NotesTrashEntry[]>('GET', 'notes/trash'),
    /** Returns the notebook it went back into; `name` for a notebook whose own name is taken. */
    restoreNotes: (id: string, name?: string) =>
      request<{ notebook: string }>('POST', `notes/trash/${encodeURIComponent(id)}/restore`, { body: { name } }),
    deleteFromNotesTrash: (id: string) => request<void>('DELETE', `notes/trash/${encodeURIComponent(id)}`),
    emptyNotesTrash: () => request<void>('DELETE', 'notes/trash'),

    /** Stores a file for a note; returns the address the note links to it with. */
    attachToNote: (file: File) =>
      request<{ url: string }>('POST', 'notes/files', { upload: file, query: { name: file.name } }),
    /** Store a file in the agent's folder; returns its path there, as the agent reads it. */
    attach: (sessionId: string, file: File) =>
      request<{ path: string }>('POST', `sessions/${encodeURIComponent(sessionId)}/attachments`, {
        upload: file,
        query: { name: file.name },
      }),

    /** service: what the STT-Suite transcribes with, null while it does not answer. */
    dictationSettings: () =>
      request<{ language: string; stt: boolean; service: DictationService | null }>('GET', 'dictation', { fromRoot: true }),
    /** Transcribe recorded speech on the chosen device; `device` in the answer is where it really ran. */
    dictate: (audio: Blob, device: DictationDevice) =>
      request<{ text: string; device: 'cuda' | 'cpu' }>('POST', 'dictation', { upload: audio, query: { device }, fromRoot: true }),

    listFiles: (path: string) => request<FileEntry[]>('GET', 'files', { query: { path } }),
    /** Stores the file in the folder, or in `subfolder` below it (made if need be), under its name;
     * a taken name gets a number. */
    uploadFile: (folder: string, file: File, subfolder = '') =>
      request<{ path: string }>('POST', 'files/upload', {
        upload: file,
        query: subfolder ? { folder, name: file.name, subfolder } : { folder, name: file.name },
      }),
    /** Makes `subfolder` below the folder (and the ones on the way); one that is there stays as it is. */
    makeDirectory: (folder: string, subfolder: string) =>
      request<{ path: string }>('POST', 'files/directory', { body: { folder, subfolder } }),
    /** Moves (or copies) the paths into the folder; a taken name gets a number. Returns where each landed. */
    transferFiles: (paths: string[], folder: string, asCopy: boolean) =>
      request<{ paths: string[] }>('POST', 'files/transfer', { body: { paths, folder, as_copy: asCopy } }),
    createFolder: (parent: string, name: string) =>
      request<{ path: string }>('POST', 'files/folder', { body: { parent, name } }),
    rename: (path: string, newName: string) =>
      request<{ path: string }>('POST', 'files/rename', { body: { path, new_name: newName } }),
    readFile: (path: string) => request<TextFile>('GET', 'files/content', { query: { path } }),
    /** Of the paths an agent wrote (relative to base, absolute or from ~), those that exist. */
    existingPaths: (base: string, candidates: string[]) =>
      request<Record<string, ExistingPath>>('POST', 'files/existing', { body: { base, candidates } }),
    writeFile: (path: string, content: string, expectedVersion: string | null) =>
      request<{ version: string }>('PUT', 'files/content', {
        body: { path, content, expected_version: expectedVersion },
      }),
    moveToTrash: (path: string) => request<TrashEntry>('POST', 'files/trash', { body: { path } }),

    listTrash: () => request<TrashEntry[]>('GET', 'trash'),
    restore: (id: string) => request<{ path: string }>('POST', 'trash/restore', { body: { id } }),
    deleteFromTrash: (id: string) => request<void>('DELETE', `trash/${encodeURIComponent(id)}`),
    emptyTrash: () => request<void>('DELETE', 'trash'),

    listAllConversations: () => request<ProjectConversations[]>('GET', 'conversations/all'),
    /** For good, not into the trash. */
    deleteConversations: (conversations: { directory: string; id: string }[]) =>
      request<{ deleted: number; freed_bytes: number }>('POST', 'conversations/delete', {
        body: { conversations },
      }),
  }
}

export const api = createApi()

const hostApis = new Map<string, ReturnType<typeof createApi>>()

/** The calls to the app of `host` (null: this machine's own, the Zentrale); `api` for the machine
 * whose page this is. */
export function apiFor(host: string | null): typeof api {
  if (host === currentHost) return api
  const key = host ?? ''
  let found = hostApis.get(key)
  if (found === undefined) {
    found = createApi(host)
    hostApis.set(key, found)
  }
  return found
}

/** The file as it is, for pictures and downloads (the login cookie goes along). */
export function rawFileUrl(path: string, download = false): string {
  const url = new URL('api/files/raw', document.baseURI)
  url.search = new URLSearchParams(download ? { path, download: 'true' } : { path }).toString()
  return url.toString()
}

/** An HTML file as a page: the path is in the address, so what it names beside it is found.
 * `scripts`: its scripts run, but then without what lies beside it (see the server). */
export function pageViewUrl(path: string, scripts: boolean): string {
  const encoded = path.split('/').map(encodeURIComponent).join('/')
  const url = new URL(`api/files/view${encoded}`, document.baseURI)
  if (scripts) url.search = new URLSearchParams({ scripts: 'true' }).toString()
  return url.toString()
}

/**
 * WebSocket URL of a session's terminal, relative to the page like all API calls; the size goes
 * along, so tmux draws for this terminal from the start.
 */
export function terminalUrl(sessionId: string, cols: number, rows: number): string {
  const url = new URL(`api/sessions/${encodeURIComponent(sessionId)}/terminal`, document.baseURI)
  url.search = new URLSearchParams({ cols: String(cols), rows: String(rows) }).toString()
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}
