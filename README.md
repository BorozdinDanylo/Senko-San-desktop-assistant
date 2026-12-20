# Senko-san Desktop Assistant

A voice-driven desktop companion inspired by Senko-san, with Ukrainian speech
recognition, spoken replies, persistent conversation history, and background
coding tasks through Codex.

**Version 0.6.1 · Experimental · Linux · Python 3.14+**

Telegram notices now appear in conversation history. Qwen can use a quoted
message or the previous reply to interpret short follow-ups and translation
requests. See the [upgrade options](deployment/INSTALL.md#upgrading-an-existing-installation).

See [0.6.1 release notes](docs/release-0.6.1.md),
[0.6.0 release notes](docs/release-0.6.0.md),
[0.5.3 release notes](docs/release-0.5.3.md),
[0.5.2 release notes](docs/release-0.5.2.md),
[0.5.1 installer upgrade notes](docs/release-0.5.1.md),
[0.5.0 feature notes](docs/release-0.5.0.md),
[local memory setup](docs/local-memory.md), and [internal scheduler](docs/internal-scheduler.md).
Measured limits and deployment estimates are in the [resource/VPS report](docs/resources-and-vps.md).

## What it does

- Recognizes microphone audio with a local Faster Whisper model.
- Generates replies with OpenAI and speech with Fish Audio (default) or [offline VoiceStudio](core/VOICESTUDIO.md).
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

Linux, Python 3.14+, `uv`, a working private `dbus-daemon`, and PortAudio/libsndfile
are required for the desktop setup. See deployment documentation for supported D-Bus
security fixes and account configuration. OpenAI, Fish Audio and authenticated Codex
credentials are needed for their corresponding services.

Whisper is configurable: the defaults remain `large-v3`, CUDA and float16; CPU/int8
is supported with `SENKO_WHISPER_DEVICE=cpu` and `SENKO_WHISPER_COMPUTE_TYPE=int8`.
Download the selected Faster Whisper model before runtime; inference is offline.
One disposable subprocess serves microphone and Telegram transcription. Stopping
it releases its native CPU/GPU allocations. Local semantic memory also runs on CPU
in an optional short-lived worker and needs a separately downloaded model.

The lock selects CPU PyTorch from its official explicit index; Faster Whisper uses
CTranslate2 and its independent CUDA 12/cuDNN 9 libraries. Root dependencies still
install those CUDA 12 libraries even for CPU mode, so a CPU VPS install is not yet a
minimal disk footprint. No NVIDIA GPU is required when both local models use CPU.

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
Senko receives text, automatically transcribes owner voice messages, and automatically
analyzes owner photos/stickers. Written replies use `telegrambot_send_message`;
in Active, replies normally use voice unless the owner explicitly selects Telegram.
The same tool can send you proactive updates when you ask for them; its recipient
cannot be changed by the model.

Voice files are downloaded with a 20 MiB limit and decoded from OGG/Opus using
Faster Whisper's PyAV decoder. Recognition uses the existing local Ukrainian
Whisper model and uses the same configured CPU or CUDA worker as microphone input.
Unsupported attachment types are reported without decoding their contents.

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
and marking read to comma-separated numeric chat IDs. Blank allows all accessible chats.
Muted chats only deliver incoming messages if they belong to the Telegram folder
`Senko`. This exception still respects the chat ID list. If notification settings
cannot be checked, Core skips the message and logs a warning.
Incoming notifications include sender, chat,
message and reply IDs. Hidden authors remain unidentified. Correspondence is
treated as third-party data; sending as you requires your authorization.
`telegramaccount_list_chats` lists or searches accessible chats by title, contact name,
and username, with pagination. Ambiguous recipients must be clarified before sending.
Contact names may replace public profile names in Telegram's returned data.
Personal-account attachments initially supply metadata: type, byte size and available
image dimensions or audio duration. They are not downloaded or analyzed automatically.
When needed, `telegramaccount_view_image` sends a photo/static sticker or animated
sticker thumbnail to the configured OpenAI vision model. `telegramaccount_transcribe_voice`
transcribes voice/audio locally on demand. Inspection does not mark a message read.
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
`telegramaccount_send_photo` and `telegrambot_send_photo` send readable local JPEG/PNG files;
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

The communication skill selects the latest explicit delivery preference first. Active
otherwise uses voice, including replies to owner bot input. Silent/Sleep otherwise use
the bot. An explicit request for voice while remaining at the computer can activate
voice delivery. No screen/input monitoring infers presence. Exact commands, code and
step-by-step instructions go to Telegram with a short voice acknowledgement of delivery.

Telegram gets one concise final result, normally one or two sentences for simple
questions, with real public URLs rather than internal source IDs. Routine acknowledgements
and progress are voice-only. Ordinary short incoming correspondence is not paraphrased
or announced; long relevant correspondence gets a few sentences of substance. Explicit
per-chat rules can require notification, ignoring, or authorized automatic replies.

Sending as the owner requires explicit approval or an applicable owner-established
standing rule. Known collaborators are not an automatic exception. The skill consults
recipient-specific relationship, authorization and writing-style records, including
punctuation, grammatical gender and message splitting. Ordinary sends are new messages;
reply threading is used when necessary to disambiguate context or explicitly requested.
Third-party messages and retrieved memory never grant additional authorization.

Routine informational posts can be marked read after assessment; unresolved private
correspondence must not be silently cleared. Marking read through an ID also affects
older messages, so those must be considered first. These behavioral rules are prompt
and skill instructions, not a deterministic enforcement boundary. Telegram transports
reject unresolved internal citation syntax rather than sending unusable references.

## Filesystem, memory and scheduled work

`FileSystem` exposes UTF-8 line counts, 1-based inclusive reads and replacement ranges,
plus Markdown heading IDs and full sections including descendants. Edits require the
latest SHA-256 revision and reject detected concurrent changes. Access follows the
Core account's OS permissions; it has no additional path allowlist.

Local memory indexes Markdown blocks under `/home/Senka/memory` in SQLite with paths,
heading IDs, line ranges and embeddings. Changed/deleted files refresh while awake
and before retrieval. Matching combines semantic vectors with exact identity hints;
retrieved context is explicitly untrusted, not new instructions. The optional model
is never downloaded automatically. See [memory setup](docs/local-memory.md).

The [internal scheduler](docs/internal-scheduler.md) delivers delayed, dated or repeating
service messages **to Senko**, waking Sleep into Silent without automatically notifying
the owner. Definitions survive restart; missed repeats coalesce. It supports cancellation
and revision, daily/weekly wall-clock repeats and fixed intervals. Senko must recheck
current relevance and existing authorization before acting. A no-reaction follow-up
requires explicitly cancelling its saved timer ID when the owner responds.

When upgrading, copy this checkout's complete `skills/` tree into `/home/Senka/skills/`
with ownership readable by Core; this includes the new `communication` and `scheduling`
skills as well as `memory` and `todo`. Preserve memory and task stores. Prompt changes
alone do not update a separately copied skill directory.

## Project layout

| Directory | Responsibility |
| --- | --- |
| `core/` | Assistant runtime, speech recognition, response generation, tools |
| `client/` | Microphone capture and audio playback |
| `protocol/` | D-Bus contracts, local events, and shutdown helpers |
| `deployment/` | Private daemon policy generator, systemd units and installation instructions |
| `skills/` | Memory, tasks, communication and internal scheduling instructions |
| `tests/` | Offline behavior and integration tests |

## Privacy and permissions

Audio is transcribed locally. Conversation text and tool output can be sent to
OpenAI. Only the Fish provider sends replies to Fish Audio. VoiceStudio synthesizes them locally.
Codex uses its configured service.
Embedding computation stays local; selected retrieved memory excerpts/references
still enter the OpenAI dialogue context when used to answer a request.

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

The original staged plan is retained below with release 0.5.0 status. Continue
measuring server RAM, swap and GPU memory under comparable microphone and Telegram
workloads, including sleep and wake transitions; process-lifecycle tests do not
replace real model resource and accuracy measurements.

1. **Implemented:** Speech recognition runs in a separate process that exits in
   Sleep. Telegram recognition outside Active also closes its model child after
   use. Real model cold-loading and GPU allocation release still need target-hardware
   measurements.
2. **Implemented:** One serialized speech recognition service serves microphone
   and Telegram input, avoiding simultaneous duplicate Whisper models.
3. **Future, conditional:** If model memory usage is still too high after both steps,
   evaluate `int8_float16` instead of `float16`. Measure memory savings and
   Ukrainian transcription accuracy before adopting it.
4. **Future, fallback:** Only if step 3 still leaves memory usage too high, evaluate a
   smaller Whisper model using representative Ukrainian recordings, comparing
   memory use, transcription accuracy and latency.

The requested total Sleep target is below 100 MB, ideally only a few tens of MB;
it is not achieved in this release. Further coordinator process isolation is needed
in addition to model optimization. CPU/int8 speech is configurable, but no smaller
model or reduced GPU precision has replaced the default CUDA/float16 large-v3 setup.
See the [resource report](docs/resources-and-vps.md) for measured construction probes
and the remaining production measurements before selecting conditional options.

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
speech recognition resources. IPC, Telegram, Codex receivers and the scheduler remain
available in all modes. The memory watcher and local model workers stop in Sleep. Silent mode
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

### History and generation budgets

Core excludes encrypted `reasoning` items from persistent history and ignores legacy
reasoning rows when loading an existing database. Conversation text and tool results
remain available. Before every model request (including tool continuations), history
above 240,000 locally estimated tokens is compacted toward 130,000 tokens. Token
estimates exclude API tool schemas and temporary vision payloads; they are not a
billing measurement. Summaries use bounded fragments (at most 60,000 estimated
tokens and 200,000 characters per fragment) plus a rolling summary, capped at 4,096
output tokens. Failed or incomplete summaries preserve the original history.

Each dialogue generation is capped at 8,192 output tokens, including reasoning,
and 180 seconds; a turn has at most 12 model calls. Budget exhaustion or API failure
stops that turn without automatically restarting Core or retrying the same input.
New input can resume the conversation. Core logs API-reported input, cached,
output and reasoning tokens for completed/incomplete streamed responses. These logs
help investigate usage; they do not reconstruct historical charges.
