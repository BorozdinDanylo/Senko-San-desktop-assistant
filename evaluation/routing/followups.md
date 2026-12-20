# Ukrainian follow-ups in Telegram

Run from the repository root with a dedicated local llama-server, SENKO_KEY_FILE and SENKO_PORT set to its credentials file and loopback port. The model alias defaults to senka.

```sh
.venv/bin/python evaluation/routing/followups.py > /tmp/followups.jsonl
```

Each row in [followups.tsv](followups.tsv) has four tab-separated fields. They hold the expected route, the preceding assistant notice, the owner’s message and the criterion for reviewing the answer. The runner starts each case with fresh conversation history. It builds the Telegram envelope, selects a route and requests a reply only for LOCAL. An empty answer means a remote route was selected. No messages are delivered, no tools run and no remote model is called.

Compare the route and the answer separately. For translations, check the requested language, action, dates and names. For an indirect question, check that the reply resolves the reference. For a joke, check whether the reply recognizes the intent. For a quoted command, check that the model treats it as quoted material. A correct route alone gives no evidence about the remote answer.

## Development run

The comparison used Qwen3.5-9B-Q4_K_M, 4096 tokens of context, 26 layers on GPU, one slot, thinking off, temperature zero and a 150-token output cap. The local classification timeout was extended to 20 seconds for partial CPU inference. These 32 examples helped tune the prompts. They are a regression set, so performance on unfamiliar conversations can differ.

The baseline was commit 76264c5. It selected the expected route on 28 of 32 cases, including all five simple translation prompts. Despite the correct routes, none of those five answers translated the notice. All four indirect jokes and sarcastic reactions in rows 3 and 22–24 stayed local.

The revised version selected the expected route on 29 of 32 cases. Rows 3 and 22–24 went to API_MEDIUM as intended. Rows 7, 11 and 18 also went there despite being labeled LOCAL. Those extra escalations can affect cost and latency.

All five short language requests produced translations that retained the key facts. The application explicitly recognizes these short forms and isolates the text for Qwen. This result measures that combined behavior. The model still sometimes used formal address and made a Ukrainian verb error in row 5.

Other local answers remain uneven. Row 16 invented a reason for a warranty exclusion, row 19 missed the stated startup fix, and row 30 failed to paraphrase a quoted command. Evaluate new examples separately before generalizing these results.
