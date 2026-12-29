<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="frontend/brand/logo.svg">
    <img src="frontend/brand/logo-light.svg" alt="Agent-Ørc — Agent Orchestrator" width="440">
  </picture>
</p>

[Deutsch](README.de.md)

> In daily use, tested on Linux with Claude Code; the profiles for Codex and Aider are prepared
> but untested.

Agent-Orc starts, watches and stops coding agents (Claude Code, Codex, Aider, …) on your own
Linux machine, from a web app that works on the phone as well as on the desktop (PWA).

Every agent runs in its own `tmux` session inside a project folder. Closing the browser only
detaches: the agents keep working, and you pick them up again from any device. Other machines
that run Agent-Orc can be shown in the same app, through an SSH tunnel ([Several machines](#several-machines)).

<p align="center">
  <img src="docs/screenshots/overview-en.png" alt="Overview: agent cards with context ring, effort slider and Claude usage" width="860">
</p>

## What it does

**Agents**
- Pick a folder and start an agent with one tap; stop, resume, or resume an older Claude
  conversation of that folder.
- Every card shows the agent's model, how full its context is (ring: green, amber, red from
  70 %), whether it is working right now, and the reasoning effort as a slider with an
  ultracode switch (Claude, per project folder).
- Claude's 5-hour and weekly usage at the top; cards can be dragged into your own order.
- What an agent changed in its project: changed, new and deleted files with their diffs (git).
- Token consumption of all Claude conversations per day, project and model; search in earlier
  conversations; a handover advice once an agent's context grows large. Agent-Orc asks for the
  handover itself and hands over to a fresh session instead of letting Claude Code compact (both
  on by default, switched off in the settings menu): the agent writes `.agent-orc/handover.md`
  and stops, `/clear` starts a new conversation in the folder, which reads the handover first
  (before anything another hook wakes it with) and goes on; the answers view shows both.
- Optionally keeps resting agents warm (a tiny request shortly before the window ends), switched on
  per agent, so the next message needs no wait. For Claude the window ends when the prompt cache
  expires (about an hour); then the next message reads the whole context in again. The switch stays on across
  restarts of Agent-Orc and of the agent (⟳); a new agent in the folder starts with it off. For a
  local model on a llama-swap (see “Other backends”) the window is the model's `ttl` there: the
  model is unloaded when it ends, and the next message loads it again (a few minutes). The request
  keeps the model loaded, so it goes on holding the graphics cards for other programs.
- When another dialog waits in the terminal (a menu, a question, an offer of Claude Code), the card
  shows it as it stands there, with the keys ↑ ↓ ⏎ Esc, in every view. It is told by the line of key
  hints at its foot (`dialog_footer` in the profile), so one a later version brings is found, too.
  While it is open, Agent-Orc types nothing into the agent; after 30 s your devices are notified.
- Notifications on your phone or desktop when an agent is done or waits for a permission or an
  answer (Web Push, switched on per device); tapping one opens the agent.
- The permission mode an agent starts in, per project (ask, edit, auto, plan; auto by default).
  When an agent asks for permission, its card shows the command with “Allow” (a tap on it shows everything the tool was called with, in a
  window of its own) and the rules
  Claude Code offers instead of asking again (“Always: Bash(git push:*)”, applied as in the
  terminal). Denying works as in the terminal: with a hint what Claude should do instead, or
  without one, which stops Claude as Esc does. A plan is shown in full, with “Approve” per
  permission mode of the agent, or “Keep planning” with what should change. The first answer
  counts, on the card or in the terminal. While the request waits, a message sent to the agent is
  the denial with that hint, and nothing is typed into the terminal: the text and its Enter would
  answer the request. Broadcasts, scheduled prompts and what was said to an Echo are kept until it
  is answered; commands, and a message while several requests wait, are refused. A background
  subagent's request stays open when the main agent ends its answer; Claude Code shows no dialog
  for it in the terminal, so it is answered on the card, and a message goes to the main agent as
  usual. Away from the
  agent, the request shows in a banner at
  the top of every page; × (or a press beside the banner, or Escape) folds it into a red pill in
  the header that a tap opens again. Folding sends nothing, the agent keeps waiting; its next
  request shows open again.
- Automatic yes per agent: the check mark with an “A” next to its name answers its requests with yes
  after a visible countdown (30 s by default, in the settings menu), always only this one time; “Stop
  countdown” on the card stops it for that request. Commands containing one of the words in
  `approvals.always_ask_commands` (`rm` and `ssh` by default), questions with choices and plans
  still wait for you. Only the command's text is checked, without text that `cat > file.md <<'E'`
  merely writes into a text file (`.md`, `.txt`): Agent-Orc does not see what a script it calls
  does. Every waiting request shows when it was asked and how long the agent has waited.
  If a request waits for you despite the switch, the card says why and shows the place in the command.
  Every automatic yes is listed with its command and time among the answers and in the log.
- Backends: `agent-orc backend` runs Claude Code on local models (e.g. vLLM or llama-swap) or
  with other providers (e.g. Qwen on Alibaba's DashScope). The start dialog then offers the
  models and their reasoning levels, with a note per model (such as how long it is free to
  use). See “Other backends” below.
- An agent can start in a git worktree of its own (a second working copy on a new branch), so
  two agents can work on one project; removed again once it has ended, without losing work.
- Restart (⟳) with the conversation resumed, schedule prompts for later, and carry on by
  itself after the usage limit once the quota is reset.
- Send the same prompt to several agents at once, submitted or only put into their input.
- Every card has a workspace field: an agent joins the workspace chosen at start and can be
  moved to another later; one without a workspace stands in “Default”. An agent that has no
  stored model is asked for one when it is restarted or resumed.
- A plain terminal in the project folder (“>_”), also next to the running agent. Without an
  agent it starts like one: “>_” beside “Start a new agent” leads to the file view, where you
  choose the folder and “Open terminal here”.

**Workspaces**
- Several agents side by side as columns; drag the column heads to sort them and the dividers
  between two columns to move their boundary (the width of all together stays). The widths and the number of columns that fill the screen are kept on the device, per workspace.
- Workspaces live on the server, so every device shows the same and a change appears
  everywhere at once. "Default" stands there while there is no workspace yet, and the "+" in the bar starts a new
  one; give it a name and it becomes a named one, which shows up in the overview and in the bar of every workspace. An
  agent stands in exactly one workspace: adding it to another moves it. One click jumps to the
  tab that shows a workspace – handy for spreading workspaces over several monitors. On the
  phone the bar switches in place.
- Drop a column head on another workspace's name in the bar to move the agent there; a button
  next to the column count resets all widths dragged to another size.
- Shortcuts on a computer: Alt+Shift+1 … 9 for the columns, Alt+Shift+← / → for the
  workspaces.
- On a phone one column at a time: a sideways swipe in the terminal brings the next. The header
  is made for the narrow screen: the workspace's name is a button with a menu behind it (rename
  it, go to another workspace, start a new one, delete it), then “+” to add an agent, the
  speaker that reads aloud by itself, and the machine as a short button (cut at whole letters to
  the width of “Mini”; its menu holds the full names); the settings, the language and the help
  sit behind ☰. The extra keys fold away, and a terminal's actions sit behind ⋮.

<p align="center">
  <img src="docs/screenshots/workspace-en.png" alt="Workspace with an agent and its terminal side by side" width="860">
</p>

**Answers**

<p align="center">
  <img src="docs/screenshots/answers-en.png" alt="Answers view of two agents: their answers with tables and the paragraph for listening, unread ones marked red, the spinner at the microphone while one is working" width="860">
</p>

- A switch in every terminal shows only what the agent answered (its last text per request, on
  request every text) instead of the terminal with its thoughts and diffs; what you typed
  during an answer and its pictures are shown too.
- Read them aloud with the voices of the browser (one answer, from here on, or all new ones;
  code and tables are left out). The speech output is a list of engines: with an `announce:`
  section in the config, the paragraph for listening can also be said on an Echo Dot through
  [AIfred](https://github.com/Peuqui/AIfred-Intelligence), in the room chosen in the settings.
  With a `tts_suite:` section, a [TTS-Suite](https://github.com/Peuqui/TTS-Suite) service on the
  server speaks: the engines it offers (on other machines and in the cloud, too) are put in order,
  switched on and given a voice in a window of their own in the settings (or the suite's own automatic
  list speaks instead, with a voice, speed and pitch per engine set there), and the first piece plays
  while the rest is still being made; the browser plays what the service sends, and the token stays
  on the server. The speaker button “New (n)” turns grey when nothing is new, like the check mark beside it. The 🔊 in front of an answer's
  paragraph for listening is a button that reads it again; with the TTS-Suite the repeat plays from the browser's memory
  (last 8 readings, emptied by a reload) without asking the service again.
- Every code block in the answers, in notes and in the Markdown preview has a copy button at the
  right edge of the block, over its text; it stays there while the block scrolls sideways. One
  tap puts the block into the clipboard, without the line break at its end (pasted into a
  terminal, a command would otherwise run at once), which beats marking exactly the right
  letters on a phone. Code within a sentence (the blue words) is copied by a click on it; a path
  that names a file or folder opens it instead.

**Chats** (with [AI-Connect](https://github.com/Peuqui/AI-Connect), the bridge that lets agent sessions talk to each other; optional)
- Read along live: by conversation (a chat as in a messenger: you on the right, of two agents the
  one who began on the left, the bridge's notices small in the middle), as a timeline, or as
  lanes (a sequence diagram with an arrow per message); the agents online with their state
  (working, waiting, ready).
- Split by day (today, yesterday, weekday and date), each message with its time only; the same
  message several times in a row (such as a standby notice of the bridge) stands there once, with
  its count and time span.
- Every agent has its own colour in all views (name, lane, arrow); the bridge's notices are grey,
  dashed and at the far end in the lanes. The handshake's tags (`[LGTM]`, `[CONTINUE]`) are small
  marks beside the message instead of part of its text; the sender's own name, which many agents
  put in front of their message, is left out, as it stands above it.
- A click on an agent (in the list at the top, or on its name over the lanes) shows only what
  concerns it: a filter by conversation and in the timeline, the lanes fade the rest; a second
  click shows everything again.
- A closed conversation shows its last message and how many are unread (not your own, not the
  bridge's notices); read is what was open, remembered per device.
- Switched on by the `peers:` section of the config; AI-Connect keeps its tokens in its own files.
- Write to one, several or all of them as yourself; Enter sends, Shift+Enter breaks the line. In
  an open conversation the field below answers everyone in it.

**Several machines**
- Another machine with its own Agent-Orc (a second PC, a WSL on Windows, a server) shows up in
  the same app: a machine menu in the header, and its agents below your own on the overview.
  Its terminals, workspaces, notes and files are the machine's own and open as in any app.
- One login, one address: the other machine has neither a port nor a password, and your SSH key
  is the way in.
- Each machine serves its own web app: a page “from” another machine runs with that machine's
  version of the interface. After a change to the web app, ship it to every machine
  (`deploy/deploy.sh`); a phone loads the new version of each page once (the “Reload app”
  entry at the bottom of the ☰ menu forces it).

**Notes**
- Notebooks as tabs, each with loose notes and folders, kept on the server like the workspaces.
- A note is Markdown, edited as it looks (like Obsidian's live preview): headings, bold, lists,
  code, links, pictures and tables show formatted, only the line with the cursor shows its Markdown
  characters. With a formatting bar (bold, italic, heading, list, code, link), tasks to tick
  (`- [ ]`) and a search over titles and text.
- Attach photos, screenshots and files to a note; they are stored on the server and copied into
  an agent's folder when the note is sent to it. Pictures show as thumbnails, PDFs with a preview
  of the first page (all pages on request, drawn by [pdf.js](https://mozilla.github.io/pdf.js/)).
- Dictate into a note (STT-Suite), copy it, or put it into the input of one or more agents (optionally submitted).

**Terminal**
- A plain input field below the terminal, so phone keyboards, autocorrect and dictation work;
  Enter sends, Shift+Enter starts a new line.
- Dictation through a local [STT-Suite](https://github.com/Peuqui/STT-Suite) service (GPU or CPU,
  engine chosen per device, e.g. Parakeet or Whisper) or the browser's own speech recognition, chosen per
  device in the settings menu.
- Prompt templates for frequent instructions, one tap into the input field.
- Attach a photo, a screenshot (from the gallery, captured from the screen on the desktop, or
  simply pasted with Ctrl+V) or a file: it lands in the project folder, shows as a small preview
  above the input field and goes to the agent with the next message.
- Extra-keys bar (Esc, Tab, Shift+Tab, arrows, sticky Ctrl/Alt, …) for the on-screen keyboard,
  freely arranged and with text keys (macros); a text view for selecting and copying, clickable
  links. Esc pressed in the message field goes to the agent as well (it interrupts it), unless it
  closes a menu of the field; a second Esc within a second is left out, so Claude Code's Rewind
  list does not open by accident. The answers view shows "The agent is still working" as long as
  it does, then where you stopped it or Agent-Orc interrupted it once its handover was written, and what you answered to a permission request. Stopped before
  the answer began, Claude Code puts your message back into the terminal's input field; Agent-Orc
  moves it into its own message field, so the next message is not appended to it. The key ✕Sub stops the agent's subagents and workflows running
  in the background, which Esc does not.
- With a mouse, Shift and drag marks text in the terminal itself (a plain drag scrolls, tmux takes
  it); letting go copies it, and Ctrl+C with text marked copies it too instead of interrupting the
  agent.
- On a touch screen a tap into the terminal focuses it (so the extra keys work) without raising
  the on-screen keyboard; the keyboard button at the end of the extra-keys bar raises and lowers
  it, and shows when it is up. In a plain terminal the keyboard then types into the terminal
  itself (history with the arrow keys, completion with Tab, the keyboard's own dictation); with
  an agent it opens the message field. Seen with Gboard: typing and its dictation work in the
  terminal, but tapping a word suggestion of the suggestion strip sends “delete the word, insert
  the other” and shows doubled text; the page cannot switch that off.
- A running dictation survives a change of view or workspace: back at the agent it can be ended, and
  the text goes into its field.
- After a dictation the message field scrolls to its end, so the new words are in view even when
  the text is longer than the field.
- A jog grip at the edge of a terminal or of the answers scrolls fast while it is pulled away
  from the middle: slowly over most of the track, up to 200 lines a second at its end.
- Two font sizes per device, in pixels, in the ☰ menu (A− and A+): one for the terminals, one for
  the views (answers, notes, conversations, files, the editor, consumption, changes), whose
  texts all scale together. A change keeps the text you are reading in place, also when larger
  letters wrap into more lines.

**Files and more**
- Browse, edit and trash files in your project folders (the trash sits beside the list: drag a
  file onto it, restore or empty it there); Markdown and HTML as a page (pencil: edit), PDFs with
  all pages (pdf.js), Word documents (.docx, converted by
  [mammoth](https://github.com/mwilliamson/mammoth.js)), pictures, sound and video; other files to
  download. An HTML page shows the CSS and pictures beside it but runs nothing; “Run scripts”
  lets its scripts run, sealed off from Agent-Orc and the login (then without the files beside
  it).
- File paths in an agent's output are clickable and open the file (at the line named) or the
  folder: in the terminal, and in the answers view for paths written as code (`docs/TODO.md`,
  `src/app.py:42`). Only paths that exist in the agent's folder are offered.
- The ☰ menu is a short list, each entry a window of its own right below the button. Reading
  aloud (speed and pitch as decimal fields, the agent's name, maximum length) is saved on the server
  and is the same on every device, a change reaches all open ones; the dictation (STT-Suite or
  browser, CPU or GPU, send at once, microphone, tones), what reads aloud, the browser voice, the
  terminal font, the two font sizes, line spacing and scroll speed stay with the device.
  The language (DE/EN, for this device) is a row in it, and its last entry, the help (light bulb),
  explains the app.
- Menus and choices look the same everywhere: a list that opens at the button which asked for it,
  on a phone as on a computer (not the system's picker). It opens above or below, wherever the
  room is (the header and the bottom bar of the app count), and scrolls when neither side has
  enough.
- Claude Code sessions start with Remote Control, so they also show up in the Claude app. Stopping
  or restarting an agent asks it to end by itself first (its `exit_command`, for Claude `/exit`,
  with `terminal.exit_wait_seconds` to do so) and only then kills what still runs: a killed Claude
  Code leaves its session in the app as an offline entry, which you would have to archive by hand.
  An end from outside (the machine or the WSL is switched off) cannot be softened that way.

<p align="center">
  <img src="docs/screenshots/phone-overview-en.png" alt="Overview on the phone" width="280">
  &nbsp;&nbsp;
  <img src="docs/screenshots/phone-terminal-en.png" alt="Terminal on the phone with input field and extra keys" width="280">
</p>

## Requirements

- Linux with `git` and `tmux`
- Python 3.12 or newer, with its `venv` module (Debian/Ubuntu: `apt install python3-venv`)
- Node.js 20.19+ or 22.12+ with npm (builds the web app during installation; Ubuntu's own
  `nodejs` package is too old, see below)
- the agent CLIs you want to use, e.g. [Claude Code](https://docs.claude.com/en/docs/claude-code)
- optional, for dictation: [STT-Suite](https://github.com/Peuqui/STT-Suite) (local speech
  recognition)
- optional, for several machines: `ssh` with key login to each of them

The installation was tried on fresh systems, each as a stranger would do it:

- **Debian 13** works with its own packages: `sudo apt-get install -y git tmux python3-venv nodejs npm`
  (Python 3.13, Node.js 20.19).
- **Fedora 43** works with its own packages: `sudo dnf install -y git tmux python3 nodejs npm`
  (Python 3.14, Node.js 22).
- **Ubuntu 24.04** has Python 3.12, but its `nodejs` package is Node 18, too old for the build. A
  current Node.js comes from NodeSource:

  ```bash
  sudo apt-get install -y git tmux python3-venv curl ca-certificates
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt-get install -y nodejs
  ```

- **Debian 12 and Ubuntu 22.04** are too old (Python 3.11 / 3.10, Node 18): the installer says so and
  stops; a newer Python has to come from elsewhere.

`deploy/install.sh` checks the Node.js and Python versions first and names what is missing.

## Installation

```bash
git clone https://github.com/Peuqui/Agent-Orc.git && cd Agent-Orc
deploy/install.sh          # builds the web app, installs into ~/.local/share/agent-orc/venv
agent-orc setup            # asks a few questions, writes the config and the password
agent-orc serve            # http://127.0.0.1:8770
```

`deploy/install.sh` links the `agent-orc` command into `~/.local/bin`, which must be on your
`PATH`.

Instead of cloning, the ZIP of the repository does as well (GitHub: Code, Download ZIP):
`unzip Agent-Orc-main.zip && cd Agent-Orc-main && deploy/install.sh`, then the same steps.

`agent-orc setup` checks that `tmux` and `git` are there and which agent CLIs it finds, then
asks for:

- the folder that holds your projects (created if it does not exist),
- whether another Agent-Orc controls this machine through SSH (then it listens on a socket and
  asks for no password, see [Several machines](#several-machines)); if not, whether it runs behind
  HTTPS or on plain HTTP for a first local test,
- an STT-Suite service for dictation, if you run one (it checks that it answers); without one
  the microphone uses the browser's own speech recognition (Chrome),
- whether to run Claude Code on local models (llama-swap, vLLM) or on Qwen at Alibaba's DashScope
  (see [Other backends](#other-backends)): the server's address and, for DashScope, the API key,
  which goes into a file only you can read; the models the server lists end up in the config,
- your e-mail address for the push services that deliver notifications (optional),
- the password for the web app.

It writes `~/.config/agent-orc/config.yaml`, the shipped default with your answers; its comments
explain every other setting. `agent-orc set-password` changes the password later.

Then open `http://127.0.0.1:8770` and log in with your password.

### Updating

```bash
git pull && deploy/install.sh
```

The script installs only committed code and restarts a running `agent-orc@<user>` service;
for that the user needs the right to restart it (e.g. a polkit rule), otherwise restart it
yourself. Running agents keep running across the restart.
Before that, `agent-orc check-config` checks that the config fits the new version; if it does not,
it names what differs and does not restart, so the service keeps running the old version.
`deploy/deploy.sh` checks the same on the other machine.


**From before 13 October 2026:** the setting `dictation.whisper_url` in `config.yaml` is now `dictation.stt_url` (the service is the STT-Suite); rename it, or the config is refused.

### As a service

`deploy/agent-orc@.service` runs Agent-Orc for one user (`agent-orc` must be on that user's
`PATH`):

```bash
sudo cp deploy/agent-orc@.service /etc/systemd/system/
sudo systemctl enable --now agent-orc@$USER
```

### Behind nginx

`deploy/nginx-location.conf` serves Agent-Orc under `/agent-orc/` inside an HTTPS server block,
including the terminal WebSocket. Behind HTTPS the app can be installed on the phone's home
screen.

### Several machines

Each machine runs an Agent-Orc of its own; the one you open in the browser (the main machine)
shows the others. Nothing is installed from source on the others, the main machine builds the
web app and ships it over SSH. The other machine needs `python3` (3.12+, with `venv`), `tmux`,
`git`, the agent CLIs you want there, and an SSH login with a key (not a password).

```bash
# 1. On the main machine: ship the program to the other one (ssh options as you would give ssh).
deploy/deploy.sh -p 2222 me@other-machine
# 2. Once, on the other machine: answer "yes" to the question about another Agent-Orc.
ssh -t -p 2222 me@other-machine agent-orc setup
# 3. Again: now it finds a config and starts the service (a systemd user service).
deploy/deploy.sh -p 2222 me@other-machine
```

Then name the machine in the main machine's `~/.config/agent-orc/config.yaml` and restart it
(the config comments hold the same example):

```yaml
hosts:
  Other:
    ssh: ["-p", "2222", "me@other-machine"]
    socket: /home/me/.local/state/agent-orc/run/agent-orc.sock   # the other machine's server.socket
```

The machine then appears in the machine menu in the header (it stays on the page you are on)
and below your agents on the overview. Behind it, the main machine keeps an SSH tunnel open to
the other's socket, builds it again when it breaks, and passes the other machine's app on under
`/hosts/<name>/`; your login there is the only one. The usage limits and the conversations tab
always come from the main machine (one account, one AI-Connect).

`deploy/deploy.sh` is also the update: run it again after every change (it ships only committed
code, like `deploy/install.sh`). Agents there keep running across it. The service stops with the
machine's user session; `loginctl enable-linger` (as root, once) keeps it running without a login.
A machine that is off, or whose tunnel is down, shows as unreachable.

#### Waking a machine that is off

Add `wake` to the machine and its card on the overview gets a "Wake" button while it is
unreachable (Wake-on-LAN must be on in its BIOS and network card):

```yaml
hosts:
  Other:
    ...
    wake: {mac: "aa:bb:cc:dd:ee:ff", broadcast: "192.168.0.255"}   # port 9 unless `port:` says otherwise
```

`mac` is the network card the machine wakes on, `broadcast` your home network's broadcast
address (checked as an IPv4 address when the config loads). The button sends one magic packet
(UDP broadcast) and shows "waking ..." until the machine answers. Security: the target comes only
from the config; the request (`POST /api/hosts/<name>/wake`) carries no address and sits behind
the login like the rest. The packet only switches the machine on.

#### Putting a machine to sleep or switching it off

The overview can put another machine to sleep ("Sleep") or switch it off ("Shut down"). The
machine that is switched decides, in its own config; both are off unless allowed:

```yaml
power:
  suspend: true
  poweroff: true
```

This Agent-Orc asks each reachable other machine (`GET /api/power` through the tunnel) what it
allows and shows only those buttons on its card, each after a confirmation. They never appear on a
machine's own card, and not for a machine that is off (it gets "Wake" instead). The machine
runs `systemctl suspend` or `systemctl poweroff` (fixed commands, nothing from the request) and
answers 202; if systemctl refuses at once, its message comes back as the error. Agent-Orc does not
check whether agents are still working.

**Under WSL** the machine is Windows, not the Linux of WSL (`systemctl suspend` there only freezes
WSL, and Windows runs on). Agent-Orc recognises WSL by its kernel and uses Windows' own programs from
the C: drive instead: standby through PowerShell (`SetSuspendState('Suspend', …)`, standby and not
hibernation, Wake-on-LAN stays allowed) and `shutdown.exe /s /f /t 0` (a full shutdown; `/f` because a locked Windows, as after a wake without input, refuses one without it, and open programs are closed unasked). No polkit rule is needed there.
A command still running after 5 s counts as accepted (Windows' standby returns only after waking).

The request comes from a service without a seat or terminal, so polkit must allow it for the
service's user. As root on the machine that is switched (replace `mp` by the service's user),
create `/etc/polkit-1/rules.d/50-agent-orc-power.rules`:

```js
polkit.addRule(function(action, subject) {
    var ids = [
        "org.freedesktop.login1.suspend",
        "org.freedesktop.login1.suspend-multiple-sessions",
        "org.freedesktop.login1.power-off",
        "org.freedesktop.login1.power-off-multiple-sessions"
    ];
    if (ids.indexOf(action.id) >= 0 && subject.user == "mp") {
        return polkit.Result.YES;
    }
});
```

The `-ignore-inhibit` actions are deliberately not granted: a program holding an inhibitor lock
(a running download, an open session on the console) still blocks the action, and that shows as an
error on the button.

#### A WSL on Windows as the other machine

WSL ends a distribution a short while after its last open WSL window is gone, and neither the
SSH tunnel nor the services inside (Agent-Orc, sshd) count as one: the tunnel then breaks with
`kex_exchange_identification: Connection reset` while the PC still answers `ping`. Keep a
session open, for example a hidden one that starts with Windows (`Start-WSL.vbs` in the Startup
folder). The full path to `wsl.exe` matters: the bare name failed with "Permission denied"
(error 800A0046). In VBScript a quote inside a string is written twice:

```vbscript
CreateObject("Wscript.Shell").Run """C:\Program Files\WSL\wsl.exe"" -d Ubuntu-24.04 --exec sleep infinity", 0, False
```

`wsl -l -v` shows the distribution as `Running` while it holds; use the name it prints. The
Windows-side port forwarding to the WSL address (`netsh portproxy`) is not part of Agent-Orc.

**`systemctl --user` after a start without a Windows login.** With `loginctl enable-linger` the
service starts with the distribution, but then WSLg may mount its own directory over
`/run/user/1000` after systemd has put its sockets there. They are hidden: `systemctl --user`
fails with `Failed to connect to bus`, and so does the restart at the end of `deploy/deploy.sh`
(the new program is installed, the old one keeps running; for a change to the web app alone that
does not matter, it is served from disk). Restarting the user manager once (`systemctl restart
user@1000`, as root) puts the sockets into the visible layer; both directories then live side by
side and WSLg stays. [`docs/aragon/Start-WSL.vbs`](docs/aragon/Start-WSL.vbs) does it after every
start (as root through `wsl.exe -u root`, which needs no password): it waits up to 60 seconds for
WSLg's layer, restarts `user@1000` only if the bus is hidden, and logs what it did to
`/var/log/wsl-user-bus-fix.log`. Adapt the distribution's name and the user's number (1000). In
VBScript `Fix` is a command, so it cannot be a variable name. A double click while WSL runs
starts one more `sleep infinity` (harmless).

### Tip: let new agents get going at once

A Claude Code agent waits for your first message. Its start command in the config takes a first
request at the end, e.g. to run the steps your hooks ask for:

```yaml
agents:
  claude:
    start: [claude, --settings, ..., --remote-control, "{name}",
      "Session start: run the mandatory steps from your start context, then say in one sentence that you are ready."]
```

Resuming does not repeat it.

### Usage limits for the agents

With the section `usage` in the config, Agent-Orc asks Claude Code every ten minutes how far the
account's limits are used up: the week for all models, the week for a single model (Fable) and the
five hours, as far as the plan has them. That costs no tokens, and the credentials stay with Claude
Code. Every session on the machine can read the result:

- `agent-orc usage` prints a table: percent, percent per hour, when 100 % is reached at this rate (if
  before the reset), the next reset, and your resets and offers. It says `OUTDATED` when measuring fails.
- `~/.local/state/agent-orc/usage.json` has the same as JSON (`measured_at`, `error`, `limits`, `resets`,
  `offers`, and `line`: all of it in one line). A non-null `error` means the figures are old.
- `~/.local/state/agent-orc/usage-history.jsonl` has every measurement, one per line.

The limit of a single model stands in the page's usage bar, too, beside the week.

A Claude session that works is told by itself, once per threshold, when a limit was reset, and before
one of your resets lapses. Resting sessions are left alone until they work again. Your own devices get
a push message at 90 and 95 percent of a limit, and 24, 12 and 4 hours before a reset lapses, whether
an agent works or not.

Claude Code does not name the resets you may redeem, nor offers. Keep them in
`~/.config/agent-orc/usage-resets.yaml`, and remove a reset once you have redeemed it (Agent-Orc never
redeems one). It is read at every measurement:

```yaml
resets:
  - {label: Weekly reset, expires: 2026-12-25}
  - {label: Fable reset, count: 2, expires: 2027-03-09}
offers:
  - {label: 2x usage, until: 2027-01-04T01:00:00+01:00}
```

## Other backends

`agent-orc backend` starts Claude Code on a service other than Anthropic's. Every start is a
process of its own whose environment alone says where it talks to, so agents on Anthropic's
service, on a local server and in a cloud run side by side. (A server that swaps big models in
and out, such as llama-swap with an exclusive group, holds only one of them: agents on different
models of it push each other out.)

```
agent-orc backend models <backend>             the models on offer, one per line
agent-orc backend levels <backend> <model>     the reasoning levels a model takes
agent-orc backend ttl <backend> <model>        seconds the server keeps it loaded (nothing: for good)
agent-orc backend run <backend> [<model>] ...  Claude Code on it (more arguments go to Claude)
```

A backend is described in the `backends` section of the config, and a profile `claude-<backend>`
uses it; `agent-orc setup` writes both when you ask for a backend. The server must offer Anthropic's
Messages API below `anthropic_path` and list its models below `models_path`. Every model the server
lists is on offer, or with `models` only those named there (a name may be a shell pattern);
`free_until` hides a model once its free quota has ended. A wanted reasoning level the model lacks
becomes the next higher one it has, as a model refuses a level its chat template does not know.
`levels` in `models` gives a model's levels, unless `llama_swap_config` or `catalog_from` is set: then
the levels come from the chat templates, and `models` gives no levels.

For a llama-swap on the same machine, `llama_swap_config` names its configuration. Servers of
embeddings in it (`--embedding`, `--embeddings`, vLLM's `--task embed` or `--runner pooling`) are not
offered. The levels of each model come from the chat template of the model its command names after
`--model` or `vllm serve`: `chat_template.jinja`, else `chat_template` in `tokenizer_config.json`;
when that names no levels, the prompt encoder `encoding/encoding_*.py` (DeepSeek); a GGUF file
carries its template itself.

When that llama-swap is on another machine,
`catalog_from: {machine: <its host name>, backend: <its backend>}` takes the models and levels from
that machine's catalog instead. `agent-orc setup` asks which of the two it is: whether the llama-swap
runs on this machine (then the path of its configuration) or on which one (then its host name and
its backend there). An Agent-Orc that controls
others (`hosts`) sends its own catalog to each of them and fetches theirs, as soon as it reaches one
and then every minute, so the catalogs arrive whichever of the two machines controls the other. A
machine that reads no llama-swap itself sends none. Each catalog is kept as
`~/.local/state/agent-orc/catalogs/<host name>.json`; one that cannot be read is logged, and the
exchange goes on.

Keep warm works for a model of a llama-swap, too. What ends the window differs: with Claude the
prompt cache expires, with a local model llama-swap unloads the model. Its window is the `ttl` the model has in
llama-swap's configuration (seconds without a request until it is unloaded; none or 0: never), read
by `agent-orc backend ttl` (the profile's `model_ttl_command`) and, for a backend on another machine,
taken from its catalog. The keep-warm request then keeps the model loaded, and it goes on holding
the cards for other programs. For a cloud backend the command prints nothing: no window, no request.
A window no longer than `lead_minutes` (a short ttl) gets its request `short_lead_minutes` before
its end, where the profile's `keep_warm` gives it (the local profile: two minutes); Claude's
profile gives none, so its five-minute cache over the quota gets no requests.

If the levels of a model cannot be told (its file is not there, or the other machine's catalog gives
the reason), the agent's card shows the reason instead of the slider, and the session list stays. A
failed lookup, and one that runs longer than 15 seconds, is kept for 30 seconds before it is asked
again.

The key comes from exactly one of `key`, `key_file` (readable for you alone, `chmod 600`) or
`key_env`. Where the server reports it (vLLM: `max_model_len`), the context length is handed to
Claude Code, which would otherwise assume 200k. Like the key variables, an inherited
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` is not passed on by `agent-orc backend run`. Hooks of the session
find the backend's name, its address and the model in `AGENT_ORC_BACKEND`,
`AGENT_ORC_BACKEND_URL` and `AGENT_ORC_BACKEND_MODEL`.

With `gpu_orc: {port: 5070}` a backend asks [GPU-Orc](https://github.com/Peuqui/GPU-Orc) on the
machine of its models to free the graphics cards for the model before it loads: at the start, and
through the hook `agent-orc agent-free-cards` at every input (a server may have unloaded the model
after its idle time). GPU-Orc runs beside the model server, at the backend's address with its own
port; from another machine it needs its token (`token_file`), and `model_server` names its model
server when it has more than one. What it did is shown; when it does not answer or the cards stay
held, that is shown as a problem, and the start or the input goes on. A backend without `gpu_orc`
asks GPU-Orc nothing. The protocol is `src/agent_orc/gpu_orc_client.py`, a copy of GPU-Orc's shared
client (edit it in GPU-Orc, never here; `gpuorc.py` is Agent-Orc's thin side of it).

A hold of GPU-Orc (somebody keeps the cards) stops the start of a local session whose model is not
loaded yet, with the reason; a hold only requested does too, since GPU-Orc would clear a model loaded now
in the middle of the session once a person grants the hold and no session works. With `card_gate` in the config (port, `refusal`, `resume_prompt`,
`check_seconds`; `refusal` knows `{reason}`, `{since}` and `{state}`) the sessions Agent-Orc starts on a backend with `gpu_orc` talk to a gate on
127.0.0.1 instead of the server: each with a mark of its own as its key, which the gate checks. A
request whose model is not loaded is turned away while the cards are held (or while GPU-Orc does not
answer), with `refusal` as the reason; this covers what bypasses the hooks, such as a session woken by
an AI-Connect message. The agent's card then shows that it waits for the cards, and once the hold has
ended Agent-Orc types `resume_prompt` into it (a turn ended by an API error leaves the session asleep
otherwise, with its messages unread). See docs/PLAN-2026-11-14-kartentor.md.

While a GPU-Orc of a backend holds the cards (a hold requested or effective), the owner, the state and
the reason show at the top of every page: as a banner while a decision is open (requested, nobody
handed the cards yet), otherwise as a pill in the page's header (red while requested, amber once
handed over or effective; short of room it shrinks to a round patch of that colour) that a tap opens into the banner
(`GET /api/gpu-orc/holds`, one entry per GPU-Orc however many backends name it). A requested hold that nobody handed the cards yet has the
button "Hand over the cards": it tells GPU-Orc that a person lets the owner have them
(`POST /api/gpu-orc/holds/grant` with `backend` and `owner`; GPU-Orc's answer, such as no hold or the
hold of another owner, is shown as the error). The name GPU-Orc is told as the person who handed them
over, or asked for the end of a hold, is `gpu_orc_person` in the config (default `agent-orc`; the login
knows no user name). "Ask for the end" asks the owner to end its hold (`POST /api/gpu-orc/holds/end` with `backend` and `owner`; the
answer is `{"hold": ...}`). A requested hold has nothing on the cards and is withdrawn at once (`"hold": null`); an
active one stays, marked `end_requested_by` (the banner shows who asked), until its owner lets go itself, because
it first has to end its work cleanly (a chain of the owner asks GPU-Orc's `hold-continues` between its steps).
GPU-Orc tells nobody, so Agent-Orc does: with `hold_end_notice` in the config (`text` with `{owner}`, `{machine}`
and `{by}`, and `check_seconds`; without the block no one is told) a watcher asks the GPU-Orcs of the backends
every `check_seconds` and types `text` once into the session whose folder name is the hold's owner, at once, also
while it works (Claude Code queues an input during a turn). A hold is told once (key: GPU-Orc, owner and the hold's
start); after a restart of Agent-Orc a request still pending is typed once more. Only when the owner does not
react, "Release now" lets go of the hold for it (`POST /api/gpu-orc/holds/release` with `backend` and `owner`,
answer 204). That goes to GPU-Orc in the owner's name and without force, so a hold that another owner took
meanwhile is refused instead of ended; GPU-Orc then records no person, so Agent-Orc logs the release itself.
Releasing stops no process: the owner's running work goes on, but others may take the cards. × (or a press
beside the banner, or Escape) folds the banner into the pill in this browser only; it sends nothing.

So that a click on "Hand over the cards" does not break off an answer that is running, Agent-Orc
tells every GPU-Orc of its backends while a running session on one of them works (`POST /work`; one
report per GPU-Orc however many backends name it), and ends the report when the last of them rests.
GPU-Orc clears a handed-over hold only once no work of anybody else is reported. A session turned away by
the card gate and waiting for the cards does not count: GPU-Orc would wait for it and it for the hold. Which
backend a session works on is the one its profile starts (`agent-orc backend run <name>` in `start`). The
report is renewed every `gpu_orc_work_poll_seconds` (default 15) and ends by itself after
`gpu_orc_work_ttl_seconds` (default 60) without renewal; its name is
`agent-orc@<host name>`, so that Agent-Orcs on several machines never end each other's report). A
GPU-Orc that does not answer is logged once, not on every poll. Without a backend with `gpu_orc`
nothing is reported.

```yaml
backends:
  local:
    label: Local models
    base_urls: [http://127.0.0.1:11435]
    key_variable: ANTHROPIC_API_KEY
    key: no-key
    llama_swap_config: ~/.config/llama-swap/config.yaml
  dashscope:
    label: Qwen (DashScope)
    base_urls: [https://dashscope-intl.aliyuncs.com]
    anthropic_path: /apps/anthropic
    models_path: /compatible-mode/v1/models
    key_file: ~/.config/agent-orc/dashscope.key
    models:
      qwen3.8-flash: {levels: [low, medium, xhigh]}
```

For local models, [llama-swap](https://github.com/mostlygeek/llama-swap) works: it serves several
models behind one address, loads each on request and offers Anthropic's API.
[`docs/backends/llama-swap.example.yaml`](docs/backends/llama-swap.example.yaml) is a minimal
configuration with the matching `backends` entry.

## Tests

```bash
~/.venv/devtools/bin/ruff check . && ~/.venv/devtools/bin/mypy && venv/bin/python -m pytest   # backend, with a real tmux
cd frontend && npm test                                               # pure frontend logic (Node's test runner)
```

The app's icons (its own stroke icons, `frontend/src/icons.ts`) are shown in the overview
[docs/icons/agent-orc-icons.png](docs/icons/agent-orc-icons.png) (also as HTML beside it). After a
change to the icons, `cd frontend && npm run icons` writes both anew; a test reports an outdated
overview.

## Security

Agent-Orc gives shell-level access to your machine. It has its own login and listens on
`127.0.0.1` only. Expose it to the internet only behind HTTPS, ideally behind a reverse proxy
with additional authentication.

A machine controlled from another one has no login and no port at all: it listens on a Unix
socket in a folder that only its user may enter (checked at every start), and what gets in is
whoever may log in to that machine over SSH with the key. Keep that key as safe as the login.

## Star History

![Star History](https://raw.githubusercontent.com/Peuqui/Traffic/main/data/Agent-Orc/star-history.svg)

<sub>Recorded daily in [Peuqui/Traffic](https://github.com/Peuqui/Traffic), together with views and clones. GitHub restricted the stargazer API to repo admins on 2026-06-30, so external chart services now need a token with write access.</sub>

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free to download and use for any noncommercial purpose; commercial use needs the author's permission.
