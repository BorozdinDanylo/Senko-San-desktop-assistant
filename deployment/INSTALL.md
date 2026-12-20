# System installer

Install or update `/opt/senko` on a Linux desktop with systemd. Core runs as
`Senka`; the microphone client runs in the selected desktop user's session.
Existing accounts, directories, memory and model caches are reused. Locked
Python dependencies are synchronized on every run, including existing virtual
environments. Application files and service definitions are updated.

## Run

From the trusted repository checkout, preview or apply:

```bash
python3 -m deployment.install --desktop-user "$USER"
sudo python3 -m deployment.install --desktop-user "$USER" --apply
```

Through sudo, `--desktop-user` defaults to `SUDO_USER`, so the short form is:

```bash
sudo python3 -m deployment.install --apply
```

The preview checks prerequisites without writing files, reading credentials,
changing accounts or stopping services. Use sudo for a complete preview if
existing directories are not readable by your desktop account.

## Upgrading an existing installation

Run from the extracted 0.6.0.dev0 directory or the updated develop checkout.
Use the protected settings already installed in `/etc/senka/core.env` and set
Berlin time explicitly with the following command.

```bash
sudo python3 -m deployment.install --apply --keep-credentials --timezone Europe/Berlin
```

This preserves the current routing mode, voice provider and disabled Telegram
accounts. Omit `--keep-credentials` for interactive credential setup. The owner
timezone setting leaves existing calendar entries in their original timezones.

To enable Qwen with local read access, use the following command instead.

```bash
sudo python3 -m deployment.install --apply --keep-credentials --timezone Europe/Berlin --hybrid --local-tools read
```

Use `--local-tools write` for owner-requested changes including timers, notes
and tasks. The local model has no unrestricted shell. The installer leaves
existing tool permissions intact when the flag is omitted. New hybrid setups
use read access and keep local automatic Telegram sending, task delegation
from Telegram and Codex editing disabled.

The hybrid option requires CUDA, `/usr/lib/ollama/llama-server` and a readable
`/opt/senko-models/Qwen3.5-9B-Q4_K_M.gguf`. Supply alternate absolute paths in
`/etc/senka/qwen.env` using SENKO_SERVER and SENKO_GGUF. The installer checks
existing Senka access before shutting down Core. It creates a private random
key at `/etc/senka-qwen/qwen.key` on first use and reuses it on upgrade.
The server binds to loopback on port 18089 by default. Its startup waits for
the health endpoint before the installer starts Core.

If the server fails, restore API routing and disable the local server with

```bash
sudo python3 -m deployment.install --apply --keep-credentials --api-only
```

This retains the model, key and data. Check `systemctl status senka-core.service`,
`systemctl --user status senka-client.service` and, for hybrid mode,
`systemctl status senka-qwen.service`.

## Credentials and models

For upgrades from 0.5.x, use the new installer throughout. Normal
`--apply` installs the local-memory extra, prepares missing models, updates bundled
skills and starts the services only after preparation succeeds. Model downloads may
be large; valid models already available to `Senka` are reused.

During installation each Core credential and the optional Telegram bot token,
owner ID, API ID and API hash are requested separately and privately:

```text
OPENAI_API_KEY (key detected in existing environment; press Enter to keep):
```

Press Enter to keep that key, or type a replacement. Values are never displayed.
Defaults come from `/etc/senka/core.env`, then `/opt/senko/.env`, then the source
checkout's `.env`, in that priority order. Files support single-line quoted or
unquoted values and comments; variables and shell commands are never expanded.
Unsupported syntax stops installation without displaying values.

The three API/voice settings, Telegram configuration and supported runtime settings
are imported from dotenv files. Runtime settings include `SENKO_WHISPER_MODEL`,
`SENKO_WHISPER_DEVICE`, `SENKO_WHISPER_COMPUTE_TYPE`, `SENKO_WHISPER_CPU_THREADS`,
`SENKO_WHISPER_LANGUAGE`, `SENKO_WHISPER_TIMEOUT`, `SENKO_MEMORY_ROOT`,
`SENKO_MEMORY_MODEL`, `SENKO_MEMORY_DATABASE`, `SENKO_TIMEZONE` and `SENKO_SCHEDULER_DB`.
Other options in an existing protected `/etc/senka/core.env` are preserved. Checkout development
options such as `LOG_DIR=logs` are not imported into the system service. The
result is written atomically to `/etc/senka/core.env` with mode `0600`; source
`.env` files remain unchanged. Core's service environment takes precedence over
its checkout `.env` for those keys.

Missing runtime settings receive the existing CUDA/large-v3 defaults and local
memory paths. Set `SENKO_WHISPER_DEVICE=cpu` before applying for a CPU installation;
when no compute type accompanies that higher-priority choice, the installer selects
`int8` rather than inheriting a lower-priority CUDA `float16`. Explicit incompatible
CPU/auto half-precision choices fail before service changes. `auto` defaults to `int8`.
Memory paths must be absolute; `~/` is normalized to `/home/Senka`, not the root user's
home. Database defaults follow the configured memory root. A missing or blank timezone uses `Europe/Berlin`.
An explicit `SENKO_TIMEZONE` must name a valid IANA zone.

## Telegram setup

Leave unconfigured Telegram fields blank to skip that integration. The bot needs
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_OWNER_ID`. For a personal account, also provide
`TELEGRAM_API_ID` and `TELEGRAM_API_HASH`; the installer enables
`TELEGRAM_ACCOUNT_ENABLED=true` when these account credentials are complete.
Existing keys are kept on Enter, including on repeat upgrades. Incomplete account
credentials or invalid numeric IDs stop installation before services are changed.

After dependencies are installed and Core is stopped, the installer checks the
personal-account session as `Senka`, using Core's configured state directory.
An authorized session belonging to `TELEGRAM_OWNER_ID` is reused without a QR
prompt. Otherwise a QR code appears in the current terminal: scan it from
Telegram's Settings > Devices > Link Desktop Device. Enter a Telegram 2FA password
in that terminal if requested. Core starts only after authorization succeeds.
A bot-only installation skips account login entirely. No account session is
copied from your desktop user's home.

## What the installer does

- Reuses or creates `Senka`, `senko-bus` and `senko-ipc`, and grants the selected
  desktop user access to the private bus. Existing Core must use `/home/Senka`.
- Stops installed Core/bus services and the selected user's managed audio client
  before updating application files. Stop any manually launched audio clients
  yourself before running the installer.
- Copies application files into `/opt/senko`, preserving `.env`, `.venv`, and
  persistent data. It also works when launched from `/opt/senko` itself.
- Runs `uv sync --locked --all-packages --extra memory --python 3.14`. Managed Python downloads
  go under `/opt/senko/python`, accessible to service accounts.
- Copies installed documentation along with application files. Preserves memory,
  Telegram sessions, home data and valid custom models.
- As `Senka`, checks access to configured memory/database storage, validates local
  embeddings with an offline CPU encode, and validates Whisper tokenizer/weights on
  CPU. This does not allocate GPU memory. It downloads missing public default model
  assets when allowed and refuses to start services after a failed model check.
- Creates a skills link when none exists. Before copying the application,
  changed bundled files under the default link to `/opt/senko/skills` are archived
  under `/var/backups/senko/<timestamp>/opt/senko/skills/`.
  An existing real skills directory receives
  the current bundled files; replaced files are saved under the private
  `/home/Senka/.local/state/senko/skill-backups/<timestamp>/`. Unrelated custom skills
  and extra files within bundled skills remain untouched. Reapply intentional edits
  from those backups after reviewing the updated bundled instructions. Symlink/path
  collisions are reported before installation starts. Updates run as `Senka`.
- Checks or authorizes a configured Telegram personal account before starting
  Core; reuses existing sessions and shows a QR code only when needed.
- Regenerates bus policy while retaining previously authorized desktop UIDs.
  The selected user becomes Core's default microphone-control target.
- Backs up replaced configuration and units below a private timestamped
  `/var/backups/senko/` directory, then replaces them atomically.
- Installs system units in `/etc/systemd/system`, runs daemon-reload, enables and
  starts `senko-bus.service` and `senka-core.service`, and restarts Core so it
  receives new code/configuration.
- Installs `senka-client.service` in `/etc/systemd/user`, enabling it only for
  the selected desktop user. If their user manager is available, runs
  `systemctl --user daemon-reload` and `enable --now` as that user. Otherwise,
  enables the unit with a user-owned link for their next login. It does not
  enable the client globally for every user or enable lingering.
- Links `~/.local/bin/senko` to `/opt/senko/scripts/senko`. Add `~/.local/bin` to
  PATH if your desktop does not already include it. An existing regular file at
  that launcher path is preserved and reported as a conflict.

If group membership was newly granted, **log out fully and back in** before
using the desktop client or CLI. An already-running user manager retains its
old supplementary groups. The installer cannot refresh those session groups.
Only one audio client per user should run; use the managed service afterwards.

## External prerequisites

Install `uv`, a supported `dbus-daemon`, PortAudio and libsndfile through your
distribution. CUDA speech needs a compatible NVIDIA driver/CUDA 12/cuDNN 9 setup;
CPU/int8 speech does not require an NVIDIA GPU. Model validation runs on CPU even
for a CUDA deployment, so allow temporary RAM for loading the selected model.
No VM software or distribution packages are downloaded by this installer.

The default embedding is
`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, saved under
`/home/Senka/models/memory-embedding`. Only its tokenizer/configuration and safetensors
assets are downloaded, avoiding duplicate pickle weights and unused inference formats.
Existing valid custom directories selected by `SENKO_MEMORY_MODEL` are reused unchanged.
Publishing a newly prepared embedding directory is atomic; interrupted downloads or
validation failures do not replace an existing model.

Whisper uses the configured local directory, supported Faster Whisper model name,
or explicit converted Hub repository ID. The default is `large-v3`. Named models are
cached under `Senka`'s home, so runtime `local_files_only=True` can reuse them. Existing
valid caches are checked first and need no download. An invalid custom model directory
is retained and reported, rather than overwritten. If a cached Whisper binary is
corrupt, repair/remove that model's cache or select a valid local directory; merely
retrying with the same corrupt cached file cannot repair it automatically.

To provision using only cached interpreter/dependencies/models:

```bash
sudo python3 -m deployment.install --apply --offline
```

This adds uv's `--offline --no-python-downloads` and cache-only model resolution.
Missing dependencies, Python or model assets stop installation; rerun without
`--offline` to download them. This flag covers provisioning downloads, not network
isolation: Telegram session verification still contacts Telegram, and started Core
services use their normal API connections. Models are downloaded/validated as `Senka`
without passing Core's API credentials or personal memory to the model helper. Only
the fixed readiness test text is encoded locally.

Install Codex where Core's system service can execute it, and authenticate it as
`Senka`. Existing model caches and authentication under your desktop account
are not automatically shared. Codex authentication and external service access are
not installed or verified by the installer. After preparing them:

```bash
sudo systemctl restart senka-core.service
```

## Check and control

In a regular desktop terminal after installation/login:

```bash
senko status
senko microphone
systemctl --user status senka-client.service
```

For diagnostics:

```bash
systemctl status senko-bus.service senka-core.service
sudo journalctl -u senko-bus.service -u senka-core.service -n 100
journalctl --user -u senka-client.service -n 100
```

To stop/start the microphone client:

```bash
systemctl --user stop senka-client.service
systemctl --user start senka-client.service
```

Installation is not transactional: a failed download or command can leave
services stopped and application files partially updated. Correct the cause and
rerun the same installer; it reuses existing resources. Backups cover replaced
configuration and units, not an entire application release. No history, models
or accounts are removed automatically. For older WAMP deployments, follow the
protocol cutover steps in [the manual guide](README.md) before installation;
this installer does not stop or disable a legacy router.

## Test coverage

Installer tests run in a temporary filesystem with simulated users/groups and
recorded system commands. They exercise fresh installation, repeat upgrades,
credential defaults/replacement, Telegram login environment and startup ordering,
backups, preserved data and offline desktop activation. Synthetic model tests cover
cache-only resolution, CPU/local loader flags, staging failures, damaged assets,
signature-compatible Whisper downloading, permission failures and custom skill backups.
Telegram authorization tests
cover existing sessions, QR login, expiry and 2FA without contacting Telegram.
They neither install host services nor download dependencies. This is not a
booted VM test; live systemd/audio/GPU acceptance remains a host check.
