# Senko 0.5.3

- Whisper and memory embeddings warm up together and unload after two minutes asleep.
- Speech can start at natural pauses while keeping decimals and abbreviations intact.
- Dialogue context keeps complete turns. Usage tracking includes OpenAI retries,
  and background Telegram processing has daily token and monthly spending limits.
- The bundled nutrition skill keeps a private food diary in a local SQLite database.

## Upgrade from 0.5.2

Follow the [system installer instructions](../deployment/INSTALL.md) from this
checkout. Press Enter to retain each detected credential. The installer updates
the application, bundled skills and services and reuses existing memory and
valid cached models. Review any local edits to application files before applying
the upgrade because the installer overwrites matching files.
