# Senko 0.6.0

- Optional Qwen3.5-9B routing handles simple requests locally. Whisper still transcribes speech.
- Shorter prompts load specialist skills on demand. Voice input takes priority over background analysis.
- VoiceStudio can reuse recent phrases and start the RVC converter during warm-up.
- Telegram groups unread messages per chat from the oldest unread receipt. The usual wait is five minutes.
- The owner timezone defaults to Europe/Berlin. Existing calendar entries retain their original zones.
- The assistant can restart a stalled terminal. Interrupted tool calls retain completed results and record uncertain outcomes without automatic replay.

## Upgrade from 0.5.3 or 0.6.0.dev0

Follow the [installer guide](../deployment/INSTALL.md#upgrading-an-existing-installation).
Use `--keep-credentials` to reuse the installed configuration. Routing stays unchanged
unless explicitly selected. Use `--hybrid` to enable Qwen with the model already
provisioned, or `--api-only` to disable it.

The application code matches 0.6.0.dev0. This release updates version metadata
and documentation.
