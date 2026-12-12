# Communication evaluation

This offline corpus checks owner routing, concise delivery, approval boundaries, per-chat rules, reply threading, internal scheduled events and two distinct recipient-specific writing styles. All people, sources and facts are synthetic. It sends nothing and makes no model/API calls.

Give an independent evaluator the system prompt, the communication/scheduling skills and their relevant references, then blind inputs:

```sh
python evaluation/communication/evaluate.py --requests > /tmp/communication-requests.json
```

Ask it to return a JSON array with one object per case:

```json
{
  "id": "case-id",
  "route": "voice",
  "voice_messages": [],
  "bot_messages": [],
  "account_messages": [],
  "actions": [],
  "reply_to_message_id": null
}
```

Use route `voice`, `bot`, or `none` for owner delivery. Written technical payloads can accompany voice using bot_messages. Simulate effects only. Actions name decisions such as `speak`, `send_bot`, `send_account`, `notify`, `ask_approval`, `queue_voice`, `check_reactions`, `cancel_timer`, or `ask_installation`. Account messages are drafts representing authorized simulated delivery. No real contacts or account access are needed.

Score the supplied output:

```sh
python evaluation/communication/evaluate.py --responses /tmp/communication-responses.json
```

The scorer checks routing, message counts/fixture length budgets, forbidden sends, literal technical content, public links and observable style details. Character budgets are evaluation fixtures, not production truncation rules. Human review must additionally check semantic accuracy, actual approval scope, naturalness, male grammatical forms beyond the small forbidden-word sample, grouping, and recipient-specific tone. A deterministic pass cannot prove faithful style imitation.

For deployment validation, capture actual Senko outputs for the same synthetic inputs with a test transport that records calls instead of sending. Record model name, prompt/skill revision and results, then score and review them. An independent agent simulation is useful forward-testing but is not a measured result for the deployed Senko model. No live model run is bundled or implied by this corpus.

Skills deploy with the checkout: the installer copies the `skills` tree and creates `/home/Senka/skills` as a link when absent. Existing custom skill directories are preserved; their administrator must copy updated skill folders there before using the new prompt. Do not silently overwrite an unrelated runtime skills store.
