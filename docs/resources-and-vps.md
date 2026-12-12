# Resources, sleep and server deployment

## Implementation and limits

Microphone and Telegram recognition use one serialized `SpeechService` child process.
Only that child imports faster-whisper/CTranslate2 and creates a CUDA context. Mode
transitions and shutdown kill and reap it; cancelled recognition cannot continue in
an abandoned Python thread. Queued old-generation requests are invalidated. Bot voice
may be decoded before waking Core; outside Active its child is closed in `finally`,
including failures. Active reuses the loaded model until a mode transition.

The embedding model runs on CPU in its own one-shot child. Its awake-only watcher stops
in Sleep. The tokenizer is loaded only for token counting and its history/registry
references are released in Sleep. D-Bus, Telegram and Codex receivers remain available;
existing remote Codex turns continue. Desktop already stops microphone input, clears
recording buffers, stops output streams and drains queued playback outside Active.

**The requested total Sleep RSS below 100 MB is not achieved by this implementation.**
OpenAI/Codex SDK modules, NumPy, API client objects, loaded conversation history and native
allocator high-water marks remain in the coordinator/desktop process. Fully removing
those requires a further process boundary around dialogue and tool execution, with a
bridge preserving long-running Codex monitoring. Removing imports from `sys.modules`
would not safely unload these libraries. The release guarantees ownership/termination
of its model child, not that no unrelated application uses the GPU.

The terminal shell is now lazy: importing tools or starting in Sleep does not spawn
bash. Sleep/shutdown closes the owned PTY and clears the emulation buffers. Shell working
directory, variables and interactive programs reset across Sleep; normal Active/Silent
use preserves the same session. Codex remote turns are independent and are not cancelled.

## Measurements from this checkout

These probes were recorded before the final lazy-terminal patch (which removes the
eager bash child); rerun the process-tree sampler for current combined figures. They are
offline construction probes on the development machine, not a live connected
server, actual Sleep acceptance test or maximum workload benchmark:

| Probe | RSS KiB |
| --- | ---: |
| Core imports plus Speaker/Fish client construction, tokenizer still lazy | 122304 |
| Same process after first tokenizer use | 199352 |
| Same process after tokenizer release and Python GC | 154196 |
| Desktop Client constructor, no devices or D-Bus connections started | 68984 |

Core probe imported `pipeline.main`, created `Speaker()` and `SenkoVoice()` using dummy
credentials, counted startup prompt tokens and released the tokenizer. It made no API
calls. The desktop probe constructed `Client()` inside an asyncio loop. No real Whisper
or embedding inference, Telegram account, production history database was used. NVIDIA model inference, VRAM and full-load
latency remain unmeasured.
RSS values depend on SDK versions, allocator, loaded history and platform; do not sum
these probes and call the result a production Sleep measurement.

Use the read-only Linux sampler against actual process IDs (it includes descendants):

```sh
python scripts/measure_resources.py --pid CORE_PID --pid DESKTOP_PID --samples 30 --label sleep > sleep-resources.json
python scripts/measure_resources.py --pid CORE_PID --pid DESKTOP_PID --samples 30 --label peak-work > peak-resources.json
```

Compare aggregate PSS to avoid double-counting shared pages; RSS sums are also emitted.
Per-process CPU tick counts support comparing idle CPU use across samples. NVIDIA VRAM
is reported when `nvidia-smi` is available; `null` means unavailable, not zero. Run once
after real audio/embedding work and entry to Sleep, and once during simultaneous incoming
audio, memory indexing, Telegram traffic and remote Codex work. Verify speech/embedding
children disappear after Sleep and no model process owns VRAM. Keep the lightweight
receivers running during measurement so results include their real cost.

## Configuration and installation

Existing model/cache and CUDA installation remain supported. Runtime never downloads
speech or embedding models. Set `SENKO_WHISPER_MODEL` to a cached model name/local directory,
`SENKO_WHISPER_DEVICE` to `cpu` or `cuda`, `SENKO_WHISPER_COMPUTE_TYPE` to a supported dtype
(default CPU `int8`, CUDA `float16`), `SENKO_WHISPER_CPU_THREADS` (default 2),
`SENKO_WHISPER_LANGUAGE` (default `uk`) and `SENKO_WHISPER_TIMEOUT` (default 180 seconds).
Set both device and dtype when changing the `.env.example` CUDA configuration to CPU.

For CPU deployment, install the normal project environment and cache a multilingual
Whisper model chosen for acceptable Ukrainian accuracy/latency; `small`/`int8` is a
starting point to benchmark, not an automatic quality-equivalent replacement for large-v3.
For CUDA deployment, additionally install matching NVIDIA driver, CUDA runtime/cuBLAS
and cuDNN required by the installed CTranslate2. See
[upstream faster-whisper installation and benchmarks](https://github.com/SYSTRAN/faster-whisper/blob/master/README.md).
CPU embeddings are optional: follow [local memory setup](local-memory.md).

## VPS sizing estimates (not measured minimums)

| Server workload | Starting configuration to validate | Comfortable starting configuration |
| --- | --- | --- |
| Coordination, Telegram/SQLite, API LLM/TTS/Codex; no local inference | 1–2 vCPU, 1 GiB RAM, 10–20 GiB SSD | 2 vCPU, 2 GiB RAM, 20–40 GiB SSD |
| Above plus CPU small/int8 Whisper and local multilingual embeddings | 2–4 vCPU, 4 GiB RAM, 20–40 GiB SSD | 4 vCPU, 8 GiB RAM, 40+ GiB SSD |
| Existing CUDA large-v3 plus CPU embeddings | 4 vCPU, 8 GiB host RAM, GPU with 6+ GiB free VRAM (estimate) | 4–8 vCPU, 16 GiB RAM, GPU with 8+ GiB VRAM |

Allow extra disk for downloaded model variants, Python environment, memory/history growth,
logs and backups. These estimates are admission candidates for testing; they do not prove
minimum requirements or real-time performance on a cheap shared CPU. Embeddings do not
require CUDA. GPU large-v3 operation is the main difference from a basic CPU-only VPS.
Upstream GPU figures benchmark large-v2; the large-v3 sizing above is an estimate
with margin, not a measured guarantee. Actual prices and a particular provider have not
been evaluated.

Core owns dialogue/history, model workers, Telegram, scheduler, tools and server-side
filesystem access. Desktop owns microphone capture, playback, tray and desktop vision.
Current transport is a private **same-host D-Bus daemon**; moving Core to a remote VPS
will require an authenticated remote transport/gateway before phone/browser clients can
connect. This release does not expose D-Bus on the network or implement those clients.
