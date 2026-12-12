# Release 0.5.2

## Desktop tray

A blue waveform appears during speech recognition. Hover over the tray icon
to see the latest transcription time in seconds. The timer runs between the
worker's start and finish notifications and excludes recording, queue time
and reply generation.

## Telegram personal account

Muted chats now deliver incoming messages only when they belong to the
`Senko` folder. To keep receiving messages from a muted chat, add it to that
folder in Telegram. The `TELEGRAM_ACCOUNT_CHAT_IDS` allowlist still applies.
If Core cannot check notification settings, it skips the message and logs
a warning.

## Installation and upgrades

Online model preparation clears the legacy `TRANSFORMERS_OFFLINE` flag so
Hugging Face downloads can proceed. Offline preparation keeps downloads
disabled. This release also includes the Whisper CUDA library lookup fix
and the installer repair for missing cuDNN libraries.

To upgrade from 0.5.0 or 0.5.1, follow the [installer instructions](../deployment/INSTALL.md)
from the 0.5.2 checkout. Preview the changes first, then use `--apply` to
update the installation.
