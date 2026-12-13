# Local semantic memory

Whisper and the offline embedding worker start concurrently when Senko wakes.
They stay resident in Active and Silent. A single 120-second Sleep deadline
releases both workers. Returning earlier cancels that deadline. Shutdown releases
both immediately. Core never imports torch or sentence-transformers.

## Installation (owner action)

Install the optional dependency in the runtime environment:

```sh
uv sync --locked --all-packages --extra memory
```

Download a multilingual sentence-transformers model once on an internet-connected machine,
then copy its complete saved directory to the runtime (the runtime itself is offline):

```python
from sentence_transformers import SentenceTransformer
model: SentenceTransformer = SentenceTransformer("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", device="cpu")
model.save("/home/Senka/models/memory-embedding")
```

The runtime uses `local_files_only=True`, disables Hub/Transformers networking, defaults to CPU
and refuses custom remote model code. Release dependency metadata resolved successfully,
including CPython 3.14 Linux CPU PyTorch wheels in the lock. The complete optional stack
and real model have not been installed or inference-tested in this development session;
check the target platform and model with the [release installation checklist](release-0.5.0.md).
The lock uses the official CPU PyTorch index; existing CUDA 12 speech dependencies remain.
This release does not install or silently download model files. Missing dependencies/models disable retrieval with a log
warning; ordinary dialogue continues. There is no lexical substitute pretending to be
semantic search.

Embedding computation stays local. Selected retrieved matches can subsequently enter
the remote dialogue model's context when Senko uses them to answer a request.

Configuration: `SENKO_MEMORY_ROOT` (default `/home/Senka/memory`),
`SENKO_MEMORY_MODEL` (default `/home/Senka/models/memory-embedding`),
`SENKO_MEMORY_DATABASE` (default `<root>/semantic.sqlite3`).

## Index and retrieval

An awake background watcher indexes changes separately from retrieval.
`MemoryService.refresh()` is also available for an awake-mode polling task; do not run it
in Sleep. SHA-256 content hashes avoid re-embedding unchanged files; model file metadata
changes invalidate vectors. Store a versioned immutable model directory when deploying.
An embedding failure preserves the previous complete file record.

ATX/setext headings use the same identifiers as FileSystem. Blocks retain heading hierarchy,
heading ID, inclusive line ranges, file SHA-256 and excerpts; long sections are bounded
into smaller embedding inputs. Query inputs are bounded to 16,000 characters, and at most
five matching blocks are supplied as explicitly untrusted, ephemeral service references.
Exact @usernames and numeric Telegram identifiers boost matching alongside cosine similarity.
No embedding result creates permission or establishes the truth of recalled claims.

The service context is not saved into conversation history and is refreshed per input.
Always verify current file content using FileSystem before making persistent edits.
SQLite stores plaintext memory excerpts and vectors and inherits the filesystem permissions
of its runtime directory. Back up the Markdown source; the index is rebuildable.

## Resource limits

No GPU is needed. The worker uses batch size 8, two OpenMP CPU threads and a 120-second
startup timeout. Retrieval waits up to `SENKO_MEMORY_TIMEOUT` seconds (default 3) after startup. Set `SENKO_MEMORY_DEVICE=cuda` with a CUDA-enabled PyTorch environment selected via `SENKO_MEMORY_PYTHON` containing this Core package. Unavailable CUDA or exhausted VRAM falls back to CPU. Its actual peak RSS, cold-load latency and semantic quality have not been
measured here because the optional model has not been installed. Do not size a VPS from
unit-test RSS; measure this real model on the intended hardware. All vectors are scanned
for cosine matching, so large stores may require an ANN backend later.

Sources: [SentenceTransformer API](https://sbert.net/docs/package_reference/sentence_transformer/model.html),
[model files](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/tree/main).
