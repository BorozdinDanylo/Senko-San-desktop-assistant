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

The three API/voice settings and Telegram configuration are imported from dotenv
files. Other options in an existing protected `/etc/senka/core.env` are preserved. Checkout development
options such as `LOG_DIR=logs` are not imported into the system service. The
result is written atomically to `/etc/senka/core.env` with mode `0600`; source
`.env` files remain unchanged. Core's service environment takes precedence over
its checkout `.env` for those keys.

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
- Runs `uv sync --locked --all-packages --python 3.14`. Managed Python downloads
  go under `/opt/senko/python`, accessible to service accounts.
- Preserves `/home/Senka/memory`, other existing home data, model caches and real
  skill directories. Creates a skills link only when none exists.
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
distribution. You need an NVIDIA GPU with a working CUDA 12/cuDNN 9 setup and
Internet access for Python/dependency downloads. No VM software or distribution
packages are downloaded by this installer.

Whisper's `large-v3` model must be cached for `Senka`. For a new installation:

```bash
sudo -H -u Senka /opt/senko/.venv/bin/python -c 'from huggingface_hub import snapshot_download; snapshot_download("Systran/faster-whisper-large-v3")'
```

Install Codex where Core's system service can execute it, and authenticate it as
`Senka`. Existing model caches and authentication under your desktop account
are not automatically shared. These prerequisites are not installed or verified
by the installer; Core may fail until they are ready. After preparing them:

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
backups, preserved data and offline desktop activation. Telegram authorization tests
cover existing sessions, QR login, expiry and 2FA without contacting Telegram.
They neither install host services nor download dependencies. This is not a
booted VM test; live systemd/audio/GPU acceptance remains a host check.
