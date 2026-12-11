# Senko-san Desktop Assistant

A voice-driven desktop companion inspired by Senko-san, with Ukrainian speech
recognition, spoken replies, persistent conversation history, and background
coding tasks through Codex.

**Version 0.2.0 · Experimental · Linux · Python 3.14+**

## What it does

- Recognizes microphone audio with a local Faster Whisper model.
- Generates replies with OpenAI and speech with Fish Audio.
- Stores conversation history in SQLite and loads optional startup memories.
- Runs terminal commands and monitors background Codex tasks.
- Connects independent components through a private D-Bus daemon.
- Controls the desktop microphone with `senko microphone on|off|switch`; it starts off.
- `senko push-to-talk` toggles manual recording: the first invocation remembers the
  microphone state and enables it, and the next submits the recording and restores
  that state. Bind the same command to a hotkey. Silence does not submit or discard
  audio in this mode. Other microphone commands are ignored until recording ends.
  The tray shows the regular microphone state. The existing 10 MiB audio submission
  limit still applies (about 164 seconds at 16 kHz).

## Production deployment

To install or update on Linux, use the [system installer](deployment/INSTALL.md):
it prepares `/opt/senko`, accounts, credentials, the CLI launcher and systemd
services. It previews changes by default, preserves existing data and backs up
configuration before replacing it.

For the root-owned `/opt/senko` installation, follow
[the production upgrade instructions](deployment/README.md). Core runs as
`Senka`, reads `/etc/senka/core.env` through systemd, and writes logs under
`/var/log/senka`. The desktop CLI runs as your regular user and needs no API keys.

## Requirements

This first release runs from a source checkout. It currently assumes a Linux
machine with an NVIDIA GPU, CUDA 12/cuDNN 9, working microphone/speaker devices,
and PortAudio and libsndfile system libraries. Local IPC also requires a
supported `dbus-daemon` with the 1.16.4 security fixes or equivalent backports.

You also need `uv`, Python 3.14 or newer,
an authenticated Codex installation compatible with the pinned SDK, and OpenAI
and Fish Audio credentials. Whisper uses `large-v3` with CUDA/float16 and
`local_files_only=True`: download its model into the Hugging Face cache before
starting the assistant.

## Setup

From the repository root:

```bash
uv sync --locked --all-packages
cp .env.example .env
```

Fill in `.env` with your own credentials. Never commit that file.

The current runtime has fixed paths. Before starting, prepare these locations
for your own unprivileged account:

| Path | Purpose |
| --- | --- |
| `/run/senko/` | Daemon-owned directory; socket is `/run/senko/senko.sock` |
| `/home/Senka/memory/` | Writable directory for `history.db` |
| `/home/Senka/main_memories.md` | Optional long-term memory |
| `/home/Senka/notes_to_next_start.md` | Optional startup notes |
| `/home/Senka/skills/` | Copy of this checkout's `skills/` directory |

Provision these directories with appropriate ownership; `/run` is normally
recreated on boot. If those paths do not fit your machine, update
`protocol/src/senko_protocol/path.py`, `core/src/core/components/types.py`,
`senko_prompt.md`, and the skill instructions before running.
Do not run the assistant as root.

## Run

First prepare/start the private daemon and authorize the Linux accounts using
[the deployment guide](deployment/README.md). Its tests use temporary private
buses and never connect to the production socket.
Then start the assistant and audio client in separate terminals:

```bash
uv run python -m pipeline.main
```

```bash
uv run python -m senko_client
```

Use `Ctrl+C` to stop each process. Keep the checkout in place: prompts and skills
are source files, and standalone wheel installation is not supported by this
release.

To install the CLI launcher for your source checkout, see
[the CLI instructions](client/README.md). `senko status` invokes Core's registered
procedure. Microphone commands invoke Desktop directly and work without Core.

## Telegram

Two independent integrations are optional. Empty Telegram fields in `.env` leave
both disabled. Restart Core after editing configuration. The installer asks for
Telegram credentials privately, preserving existing protected values on Enter,
and saves them in `/etc/senka/core.env`. With complete personal-account credentials,
it enables the account and checks its session as `Senka` before starting Core.
An already authorized session skips login; otherwise the installer displays a QR
code in the terminal for linking the account.

For the private bot, fill `TELEGRAM_BOT_TOKEN` (from BotFather) and
`TELEGRAM_OWNER_ID` (your positive numeric user ID). Start a conversation with the
bot from that account. Only private messages from that exact user are accepted;
messages from groups and other users are ignored before transcription or LLM use.
Senko receives text and voice transcriptions and replies with
`telegrambot_send_message`. The same tool can send you proactive updates when you
ask for them; its recipient cannot be changed by the model.

Voice files are downloaded with a 20 MiB limit and decoded from OGG/Opus using
Faster Whisper's PyAV decoder. Recognition uses the existing local Ukrainian
Whisper model and requires the same model cache and CUDA setup as microphone
input. Other attachment types are reported without decoding their contents.

For your personal account, also fill `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`
from [Telegram API development tools](https://my.telegram.org). Stop Core and run
the one-time interactive login as the same Linux user, with the same environment
and state directory as Core:

```bash
uv run python -m core.telegram.authorize
```

Enter your phone number, login code and 2FA password in that terminal when asked.
If the login code does not arrive, use `python -m core.telegram.authorize --qr`
in the same environment instead. Cancel the previous login with Ctrl+C first.
In Telegram on your phone, open Settings > Devices > Link Desktop Device and
scan the QR code displayed in the terminal. Expired codes refresh automatically;
enter your 2FA password in the terminal if requested. No phone login code is needed.
The command verifies that the logged-in user matches `TELEGRAM_OWNER_ID`.
Then set `TELEGRAM_ACCOUNT_ENABLED=true` and restart Core. Runtime startup never
prompts for login. The bot works independently without this account login.

`TELEGRAM_ACCOUNT_CHAT_IDS` optionally limits personal-account receiving, sending
and marking read to comma-separated numeric chat IDs. Blank allows incoming
messages from all accessible chats. Incoming notifications include sender, chat,
message and reply IDs. Hidden authors remain unidentified. Correspondence is
treated as third-party data; sending as you requires your authorization.
`telegramaccount_list_chats` lists or searches accessible chats by title, contact name,
and username, with pagination. Ambiguous recipients must be clarified before sending.
Contact names may replace public profile names in Telegram's returned data.
Photos and static stickers are described by the configured vision-capable OpenAI model;
animated/video stickers use their available raster thumbnail. This sends image contents
to OpenAI. Unsupported or unavailable images are reported without dropping the message.
`telegramaccount_get_history` reads the latest N messages (`offset=0, limit=N`)
or positions N–M from newest (`offset=N-1, limit=M-N+1`), up to 100 per call.
Results are presented oldest first and include sender ID/name/username, `is_owner`,
timestamps, reply targets, forwarding and attachment indicators. Use the returned
`next_before_message_id` with offset zero for stable pagination to older messages.
Offsets count available messages, not numeric message IDs, and can shift as new messages arrive.
History retrieval does not mark read or download attachments automatically.
`telegramaccount_view_image` inspects an account photo/sticker by chat and message ID.
All account tools respect `TELEGRAM_ACCOUNT_CHAT_IDS` and inspection does not mark read.
`telegramaccount_send_message` sends plain text from your account;
`telegramaccount_mark_read` marks messages read through an explicit message ID.
Receiving notifications does not automatically mark them read. Messages from
your separate bot are excluded from account notifications to avoid duplicates.

Both receivers stay available during sleep and wake Senko in silent mode.
An already active assistant keeps its current mode. Incoming messages are stored
in a local SQLite inbox before delivery, deduplicated and retained across mode
changes until added to conversation history. The Bot API offset is saved with
the received message. A crash between history storage and inbox acknowledgement
can replay a message; sending messages is not an exactly-once operation. Updates
that Telegram no longer retains cannot be recovered by the local inbox.

`TELEGRAM_STATE_DIR` defaults to `~/.local/share/senko/telegram`. It contains
the private `account.session` and `inbox.sqlite3` files. Keep this directory private:
the session grants account access and the inbox contains correspondence. It is
separate from `.env` and must belong to the Linux user running Core.

### Telegram attention and delivery policy

The system prompt asks Senko to assess message contents, sender and chat against
long-term memory, current projects and the owner's present needs before notifying.
Urgent or actionable information deserves a brief notice identifying who wrote,
where and why it matters. Routine or irrelevant messages should produce no
notification. A programming-channel repository post is worth mentioning when its
capabilities could help current work, with a short explanation of that relevance.
Useful non-urgent context can be retained for later without creating unnecessary tasks.

The owner authorizes marking routine informational channel posts read after
assessment, including irrelevant posts. Unresolved private correspondence should
not be silently cleared. Marking read through an ID also affects earlier messages
in that chat, so the prompt requires accounting for those messages first.

For ordinary requests from known collaborators on established shared projects,
the prompt authorizes Senko to check for duplicates, save or update a todo with
source context, acknowledge receipt from the personal account and notify the
owner of the new task. Execution still follows existing project authorization;
new scope, uncertain identities and new commitments need the owner's decision.
Read status changes follow successful handling, and tool results must confirm
saved tasks, sent replies and read acknowledgements.

Owner bot messages receive bot replies unless the owner requests another route.
When the owner says they are away or selects bot delivery, notices, questions and
results go to the bot until that preference changes. Runtime mode alone does not
establish physical presence. Important notices use voice when active and voice is
the chosen route. Silent mode defaults to the bot because the owner may be away
from the computer and would not hear speech. Senko can independently switch to
active for appropriate voice interaction and return to silent, subject to the
owner's instructions; bot delivery is a preference, not a mode-switching limitation.

These are prompt instructions, not a deterministic notification filter. No runtime
or Fish Audio behavior was changed for this policy. In the current response loop,
an empty response with no text deltas produces no speech-queue entry and no Fish
Audio request. Tool-only processing can likewise finish without speech. Whitespace
or placeholder text is not an enforced mute mechanism: the TTS worker has no
blank-text guard. The prompt therefore asks for no assistant text when remaining
quiet and prohibits spoken triage preambles, filler and duplicate bot replies.

## Project layout

| Directory | Responsibility |
| --- | --- |
| `core/` | Assistant runtime, speech recognition, response generation, tools |
| `client/` | Microphone capture and audio playback |
| `protocol/` | D-Bus contracts, local events, and shutdown helpers |
| `deployment/` | Private daemon policy generator, systemd units and installation instructions |
| `skills/` | Memory and task-management instructions and helpers |
| `tests/` | Offline behavior and integration tests |

## Privacy and permissions

Audio is transcribed locally. Conversation text and tool output can be sent to
OpenAI; reply text is sent to Fish Audio, and Codex uses its configured service.

The terminal tool executes commands with the assistant account's permissions.
Use an account with access only to files and services you intend it to control.
Prompt instructions are not an operating-system sandbox.

New history entries and Codex text logs mask some recognizable credential
formats. This is best-effort filtering: it does not sanitize every possible
secret, rewrite existing history/logs, or prevent data from reaching external
APIs. Review stored data before sharing it. Codex logs default to `logs/`;
`LOG_DIR` overrides that directory.

If a Codex event stream disconnects without confirmed completion, the task stays
reserved to prevent another task from editing the same directory concurrently.
Check the remote task's status and request cancellation as needed before
restarting the assistant.

## Memory optimization plan

The following work is planned; these optimizations are not implemented yet.
Apply the steps in order, measuring server RAM, swap and GPU memory after each
stage under comparable microphone and Telegram workloads, including sleep and
wake transitions.

1. **Required:** Move speech recognition into a separate process that exits in
   sleep mode, releasing its RAM and GPU allocations. Account for model loading
   time when waking and for recognition requested by Telegram during sleep.
2. **Required:** Use one shared speech recognition service for microphone and
   Telegram input, avoiding simultaneous duplicate Whisper models.
3. **Conditional:** If memory usage is still too high after both required steps,
   evaluate `int8_float16` instead of `float16`. Measure memory savings and
   Ukrainian transcription accuracy before adopting it.
4. **Fallback:** Only if step 3 still leaves memory usage too high, evaluate a
   smaller Whisper model using representative Ukrainian recordings, comparing
   memory use, transcription accuracy and latency.

No numerical memory target has been agreed yet; reassess measured usage after
the required steps before proceeding to the conditional options.

## Development checks

```bash
uv run python -m unittest discover -s tests -v
uv lock --check
```

Tests mock remote services and start real temporary private D-Bus daemons. A passing suite does not validate a
live GPU, microphone, paid API, or an authenticated Codex session. See the
[D-Bus contracts](protocol/README.md) for payload limits and cancellation.


Runtime modes: Senko starts in `sleep`. Use `senko mode` to inspect the mode,
`senko mode active` for voice conversation, `senko mode silent` to work through
`/home/Senka/todo.md` without audio, or `senko mode sleep` to stop work and release
speech recognition resources. IPC remains connected in all modes. Silent mode
retains completed tasks for later reporting; unavailable/unchanged work is checked
every 30 seconds without repeated model calls. Codex turns continue during sleep and results wake Senko in silent mode;
waking reassesses unfinished tasks. Desktop audio follows mode changes automatically.
The tray shows a crescent for sleep, a checklist for silent, and microphone status
for active. Enabling the microphone or push-to-talk automatically switches to active mode.

During push-to-talk, microphone off finishes and submits the recording once.
Switching to silent/sleep waits for complete queued replies, speech synthesis, and
Desktop playback, whether requested through a tool, CLI, or tray. Any push-to-talk
recording is submitted once first. `senko mode` reports the current mode until the
transition finishes, so an assistant-requested change does not cut off its reply.
A newer mode request replaces the pending target; active cancels that transition.

Incoming text is processed in arrival order. During tool use, the current tool
finishes and its result is saved before queued input starts a new history chunk.
The next generation sees both the saved result and the new message, so Senko can
revise its plan. Remaining tools from the previous batch are recorded as not
executed and may be requested again after reassessment. Without new input, tool
rounds and replies stay in the same chunk. Completed replies are saved before the
next request. Telegram inputs include transport, sender, chat, and
message metadata; Codex results and monitor errors identify their automated source.
