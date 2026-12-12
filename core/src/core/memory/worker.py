"""One-shot CPU embedding worker. No memory data leaves this process/machine."""
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any
from collections.abc import Sequence

from core.memory.index import MemoryIndex


def main() -> None:
    request: dict[str, Any] = json.loads(sys.stdin.read())
    model_path: Path = Path(request["model"])
    if not model_path.is_dir():
        raise ValueError("Local memory model not installed; see docs/local-memory.md")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from sentence_transformers import SentenceTransformer

    model: Any = SentenceTransformer(str(model_path), device="cpu", local_files_only=True, trust_remote_code=False)
    # Model file changes invalidate persisted vectors even when the path stays the same.
    fingerprint: Any = hashlib.sha256()
    model_file: Path
    for model_file in sorted(model_path.rglob("*")):
        if model_file.is_file():
            stat: os.stat_result = model_file.stat()
            fingerprint.update(f"{model_file.relative_to(model_path)}:{stat.st_size}:{stat.st_mtime_ns}".encode())

    def embed(texts: Sequence[str]) -> list[list[float]]:
        return model.encode(list(texts), normalize_embeddings=True, show_progress_bar=False, batch_size=8).tolist()

    index: MemoryIndex = MemoryIndex(Path(request["root"]), Path(request["database"]), embed, fingerprint.hexdigest())
    try:
        changed: int = index.refresh()
        matches: list[dict[str, object]] = index.search(request["query"]) if request.get("query") else []
        print(json.dumps({"changed": changed, "matches": matches}, ensure_ascii=False))
    finally:
        index.close()


if __name__ == "__main__":
    main()
