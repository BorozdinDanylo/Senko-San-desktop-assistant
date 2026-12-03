# System installer (fresh installations)

This installer prepares `/opt/senko` and the existing systemd deployment on a
Linux desktop. Core runs as `Senka`; the microphone client runs as your normal
desktop user. Run it from a trusted source checkout. Keep that checkout until
installation succeeds.

Existing `/opt/senko`, Core accounts, service units or bus configuration are
rejected **before any changes**. This first version does not upgrade or migrate
an existing installation. For existing machines, including the original
developer's installation, use [the deployment guide](README.md). Never delete
an existing installation or `/home/Senka` to get past this check.

## Install

Install `uv`, a supported `dbus-daemon`, and the system audio libraries
(PortAudio and libsndfile) using your distribution's package manager. You need
systemd, an NVIDIA GPU with a working CUDA 12/cuDNN 9 setup, and Internet access
for Python and dependency downloads. Package installation is deliberately left
to the distribution; the installer does not run remote shell scripts.

From the repository root, preview the checks and then install:

```bash
python3 -m deployment.install --desktop-user "$USER"
sudo python3 -m deployment.install --desktop-user "$USER" --apply
```

The installer asks privately for the OpenAI API key, Fish Audio API key
(`SENKO_SAN_API_KEY`), and Fish Audio voice ID (`SENKO_SAN_VOICE_ID`). They are
written only to `/etc/senka/core.env` with mode `0600`; your checkout's `.env`
is neither copied nor changed. No services or microphone are started.

Python 3.14 and locked workspace dependencies are prepared with `uv`;
downloaded Python installations live inside `/opt/senko/python` so the Core
account can access them. Prompts and skills are copied with the application;
history is stored separately in `/home/Senka/memory`.

## After installation

1. Prepare the locally cached speech model **as Core's user**:

   ```bash
   sudo -H -u Senka /opt/senko/.venv/bin/python -c 'from huggingface_hub import snapshot_download; snapshot_download("Systran/faster-whisper-large-v3")'
   ```

2. Install/start Ollama and download `qwen3:14b` with `ollama pull qwen3:14b`.
   Install Codex where the system service can execute it and authenticate it as
   `Senka`. An existing login or model cache under your desktop account is not
   automatically shared with Core. These external prerequisites are not checked
   by the installer and must be ready before starting Core.

3. Log out and back in so your desktop session receives the `senko-ipc` group.
   Then start the system services:

   ```bash
   sudo systemctl enable --now senko-bus.service senka-core.service
   ```

4. In your regular desktop terminal, start audio:

   ```bash
   /opt/senko/.venv/bin/python -m senko_client
   ```

   In another terminal, check the connection:

   ```bash
   /opt/senko/.venv/bin/senko status
   ```

After reboot, the services start automatically. Start the audio client in your
desktop session; stop it with Ctrl+C. A tray/autostart client is not included.

## Troubleshooting

```bash
systemctl status senko-bus.service senka-core.service
sudo journalctl -u senko-bus.service -u senka-core.service -n 100
```

Installation is not transactional: a failed dependency download or system
command can leave a partial installation. Services remain stopped unless you
start them yourself. The installer refuses a retry over those files; inspect
the failure and use the manual deployment guide to finish setup. It does not
remove users, credentials, history or existing files on failure.
