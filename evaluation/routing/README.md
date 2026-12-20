# Local routing for Senko

> See the [hybrid setup and rollback guide](hybrid.md) and [December 19–20 audit](audit.md) for the current implementation, latency measurements and limitations. The [original handoff](HANDOFF.md) and the experiments below document earlier decisions. The owner has since excluded automatic rejection and routing new turns back to the previous model.

This offline diagnostic uses one resident language model for classification and local replies. No production code, microphone input, API provider or tool execution is involved. Run from the repository root with a local llama-server on a free port, for example:

```sh
llama-server -m "$MODEL" --host 127.0.0.1 --port 18135 -c 2048 -np 1 -ngl all --jinja --reasoning off -b 256 -ub 128
python3 evaluation/routing/bench.py 18135 /tmp/senko-run
```

The two output files end in `.out` and `.guided.out`. Columns are one-based case number, expected class, predicted class and elapsed milliseconds. The second pass uses examples and named input fields. Six additional probes alternate between routing and answering on the same server. They always pass the original transcript into the answer prompt to measure the cost of switching tasks. Timings exclude loading, STT and TTS.

## Results on RTX 5060 Ti 16 GB and Ryzen 5 5600XT with 16 GB RAM

Each configuration saw the same 60 synthetic Ukrainian examples, ten per label. These are development cases, including similar phrases to the examples in the guided prompt. No held-out recordings were evaluated. Each prompt ran once per case. Classifications used a one-letter grammar and greedy decoding.

| Model | Exact baseline / guided | Guided local /20 | Guided API /20 | Ignore /10 | Uncertain /10 | Median guided ms | Median route + visible answer ms | VRAM MiB | Host RSS GiB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Ministral 3 3B Instruct 2512 Q4_K_M | 18 / 26 | 20 | 10 | 7 | 3 | 26 | 63 | 2422 | 0.99 |
| Qwen3.5 9B Q4_K_M | 36 / 47 | 20 | 18 | 8 | 3 | 93 | 209 | 5164 | 1.78 |
| Qwen4 35B-A3B UD-IQ2_XXS GPU | 42 / 52 | 20 | 20 | 8 | 5 | 105 | 302 | 10990 | 1.85 |
| Qwen4 with 12 CPU MoE layers and Whisper resident | 41 / 49 | 20 | 19 | 8 | 3 | 239 | 522 | 8596 | 9.49 |
| Qwen4 with 17 CPU MoE layers | 42 / 50 | 20 | 19 | 8 | 4 | 260 | 560 | 7568 | 10.25 |

Exact scores require all six classes. Local groups L/B and API groups A/H. Memory snapshots cover the server after the probes. RSS includes mapped pages and varies with use. Qwen4 used `--lazy-mode on` for the large embedding table. CPU configurations add `-ncmoe N`. System swap use rose from 1945 to 6114 MiB during the 17-layer run. The GPU run had no concurrent speech model. Whisper large-v3 FP16 consumed about 3929 MiB in an isolated synthetic audio test.

The 12-layer run also used `--no-repack`. Whisper was loaded and idle after processing synthetic silence, consuming 3916 MiB alongside the LLM. No TTS or RVC was loaded. The server had 620 MiB in swap at the snapshot. The 17-layer and GPU runs used different memory conditions. Differences of a few decisions are too small to rank model quality confidently.

## Proposed policy

Start with Qwen3.5 9B Q4_K_M for its lower memory footprint. Keep one model resident, thinking off, one slot and a small prompt. Route on the latest voice transcript and immediate conversational context. Preserve the original transcript and trusted metadata for the chosen handler. Never give the classifier credentials or tools.

- I and U are advisory only. Log aggregate disagreements in shadow mode before enabling automatic rejection. Require independent evidence of an active conversation, a wake event or push-to-talk before dispatching ambient speech externally. An ambiguous fragment should remain local and pending.
- L and B use the same local server for conversation and short self-contained tasks. Use deterministic arithmetic when exact values matter.
- A proposes API low for tools, private memory and live data. Follow-ups to a pending action stay with its handler. Both hybrid runs misread a recipient's name as a standalone local task.
- H proposes API medium for consequential requests or high for complex analysis. Authorization and confirmation checks remain independent. A label never authorizes sending data, deleting files or executing commands.
- Bypass voice routing for trusted internal events and Telegram. Preserve stop and cancel handling. A timeout or malformed label should not discard a confirmed owner request or forward unconfirmed ambient speech.

The prior Ollama module was removed in f2eb5ab. The current speech worker enqueues transcribed voice in core/src/listener/whisper/stt.py. The shared consumer in core/src/senko/models/speaker.py also handles background inputs. No routing changes have been applied there.
