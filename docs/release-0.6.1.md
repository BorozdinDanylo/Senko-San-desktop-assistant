# Senko 0.6.1

- Senka saves new automatic Telegram notices and adds them to the shared conversation history before the next input.
- Telegram replies include up to 600 characters of quoted text. Qwen uses the quote first, then the latest notice or assistant reply.
- With local read tools enabled, Qwen can retrieve the saved original channel post linked to a notice, even after a restart.
- Telegram summaries now request Ukrainian regardless of the source language. Short requests such as “А якщо українською?” translate the referenced text directly.
- Contextual routing can send indirect requests and sarcasm to a stronger model. See the [32 synthetic dialogue checks](../evaluation/routing/followups.md) for results and limitations.

## Upgrade from 0.6.0

Follow the [installer guide](../deployment/INSTALL.md#upgrading-an-existing-installation).
Use `--keep-credentials` to reuse your configuration. The Telegram inbox creates the
new tables on startup. Notices sent before the upgrade are not backfilled.
