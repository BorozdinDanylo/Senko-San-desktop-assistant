# Release 0.5.0

## Changes

- `FileSystem` tools read/count/replace UTF-8 lines and inspect Markdown sections.
  Edits use SHA-256 revisions and reject detected concurrent changes; OS permissions
  define accessible paths.
- Optional local CPU embeddings index Markdown memory in SQLite. Heading/line references
  support verified retrieval, exact identity hints supplement semantic similarity,
  and changed files refresh while awake. Retrieval supplies untrusted service context.
- Owner bot media stays automatic; personal-account photos/audio initially expose
  metadata and are inspected only through explicit tools. Both transports can send
  local photos. Outgoing source references must contain real public URLs.
- Communication and scheduling skills define concise final Telegram results,
  voice-first Active interaction, per-chat rules, owner-approved account sends,
  recipient-specific writing style and ordinary unthreaded messages.
- Durable internal timers, dated events and interval/daily/weekly repeats wake Senko
  to reassess work. They do not automatically notify the owner or expand authorization.
- Microphone and Telegram transcription share a disposable Whisper subprocess.
  Native model workers stop in Sleep; receivers needed for waking remain available.
  CPU/int8 speech is configurable alongside the default CUDA/float16 setup.
- The terminal shell starts only on first use. Sleep/shutdown closes its owned PTY
  and clears terminal buffers; shell directory, variables and interactive programs
  reset across Sleep. Ordinary Active/Silent use retains the session.

All workspace package versions are 0.5.0. The optional `memory` dependency is
`sentence-transformers>=5,<6`; the lock resolves Sentence Transformers 5.7.0 and
Transformers 5.17.0. Existing unrelated locked versions are preserved rather than
upgraded across untested major releases. PyTorch is explicitly sourced from the
[official CPU index](https://download.pytorch.org/whl/cpu) to avoid its unused CUDA 13
toolkit: Linux resolves `torch==2.15.0+cpu`. CTranslate2 speech retains independent
CUDA 12 dependencies already required by the project. CPU PyTorch does not prevent
Whisper from using CUDA.

## Installation checklist — owner actions

These commands have **not** installed packages or downloaded models during development.
Use the Linux account/environment that runs Core; model directories must be readable
by that account. For production installation, first follow the existing
[installer/upgrade guide](../deployment/README.md); adapt the checkout below to
`/opt/senko` and preserve its documented ownership and environment configuration.

1. Provide Linux, Python 3.14+, `uv`, a supported private `dbus-daemon`, and desktop
   PortAudio/libsndfile libraries. GPU speech additionally needs a compatible NVIDIA
   driver; CPU speech does not. Keep existing API credentials and Telegram session.
2. From the release checkout, install the locked workspace and optional local memory:

   ```sh
   uv sync --locked --all-packages --extra memory
   uv pip check
   ```

   The lock contains CPython 3.14 Linux x86_64/aarch64 CPU PyTorch wheels using
   manylinux 2.28. Dependency metadata resolution and `uv lock --check` passed;
   installing/importing the complete new optional stack has not been tested here.
   Root CUDA 12 packages still consume disk even in CPU mode. No CUDA kernel/GPU is
   required for embeddings.

3. Download the multilingual embedding model once on an internet-connected machine,
   then keep the saved directory local. This downloads model files, not personal memory:

   ```sh
   uv run --locked --extra memory python - <<'PY'
   from sentence_transformers import SentenceTransformer

   model: SentenceTransformer = SentenceTransformer(
       "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
       device="cpu",
       trust_remote_code=False,
   )
   model.save("/home/Senka/models/memory-embedding")
   PY
   ```

   Runtime uses the saved directory with offline flags, CPU device and no remote code.
   Embedding computation stays local; selected matches can subsequently enter the
   remote dialogue model's context as part of answering a request.
   Configure `SENKO_MEMORY_MODEL` if using another path. The default memory directory
   is `/home/Senka/memory`; the index is rebuildable, so back up the Markdown sources.

4. Reuse an already cached Faster Whisper model, or explicitly download the chosen
   model. For the existing default `large-v3`:

   ```sh
   uv run --locked --extra memory python - <<'PY'
   from huggingface_hub import snapshot_download

   downloaded_path: str = snapshot_download(
       repo_id="Systran/faster-whisper-large-v3",
       local_dir="/home/Senka/models/whisper-large-v3",
       allow_patterns=["*.json", "*.bin", "*.txt"],
   )
   print(downloaded_path)
   PY
   ```

   Set `SENKO_WHISPER_MODEL=/home/Senka/models/whisper-large-v3`. The default GPU mode
   uses `SENKO_WHISPER_DEVICE=cuda` and `SENKO_WHISPER_COMPUTE_TYPE=float16`.
   For CPU use `SENKO_WHISPER_DEVICE=cpu`, `SENKO_WHISPER_COMPUTE_TYPE=int8`, and
   `SENKO_WHISPER_CPU_THREADS=2`. A smaller compatible model may reduce CPU latency;
   its recognition quality must be assessed separately. No speech model auto-downloads
   at runtime.

5. Update `/home/Senka/skills/` from this release's full `skills/` directory, including
   `communication` and `scheduling`; preserve owner memory/todo files. Update the
   deployed `senko_prompt.md` as well. Choose `SENKO_TIMEZONE` explicitly, for example
   `Europe/Berlin`, and optionally configure the scheduler database path. Restart Core
   and Desktop using the deployment procedure.
6. Verify one owner bot photo/voice, an account attachment inspected on demand,
   one ordinary authorized account send, memory retrieval, and an internal timer
   waking Sleep. Check real model latency, RAM and VRAM on the target hardware.
   No live correspondence should be sent just to exercise a test without your intent.

To run with local memory from a source checkout, keep the extra selected:
`uv run --locked --extra memory python -m pipeline.main`.

## Limits and further deployment work

This release retains the private local D-Bus architecture. A VPS with interchangeable
phone/browser/desktop clients needs a separately designed authenticated network
transport; merely moving Core to a remote host does not provide those clients.
Filesystem tools on such a host would access that host's files under Core's account.

Sleep releases the disposable model processes, but the always-running Python Core,
SDKs, Telegram, IPC and desktop libraries still have a measurable baseline. Do not treat
the desired sub-100 MB total as achieved: this implementation does not reach that goal.
The [resource report](resources-and-vps.md) records offline construction probes, including
122304 KiB for Core imports/client construction and 68984 KiB for the Desktop constructor;
these are not connected production Sleep measurements or maximum-load results. No real model
peak-memory or maximum-load throughput benchmark was run as part of dependency
resolution. Scheduled external effects are not guaranteed exactly once after a crash.
Those construction probes predate the final lazy-terminal patch; rerun the process-tree
sampler for current combined figures instead of treating them as post-patch measurements.

Release checks include `uv lock --check` (115 resolved packages), inspection of locked
CPython 3.14 CPU wheel metadata, and `uv pip check` against the pre-existing development
environment (122 installed packages, compatible). That environment has not been synced
to the new lock, so these checks do not claim a tested installation of the optional model
stack. No owner environment packages or model files were changed.

Final integrated validation passed all 284 offline unit/integration tests, including
private D-Bus tests, shielded receipt-store shutdown and terminal lifecycle regression
tests. All four bundled skills passed the skill frontmatter/scaffold validator. Workspace/lock versions,
CPU wheel metadata and local documentation links were checked. These checks do not
exercise a live Telegram account, paid API, real microphone/GPU, or downloaded model.

See [local memory](local-memory.md), [scheduler details](internal-scheduler.md), and
the [runtime resource report](resources-and-vps.md) for measurements and VPS sizing limits.

Sources: [Sentence Transformers installation](https://sbert.net/docs/installation.html),
[PyTorch installation](https://pytorch.org/get-started/locally/),
[embedding model](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2),
[Faster Whisper model](https://huggingface.co/Systran/faster-whisper-large-v3),
[Faster Whisper runtime requirements](https://github.com/SYSTRAN/faster-whisper#requirements).
