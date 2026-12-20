# У дочірньому процесі виконуємо операції з індексом пам’яті.

"""Persistent offline embedding worker. No memory data leaves this process/machine."""

import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any
from collections.abc import Sequence

from core.memory.index import MemoryIndex


def main() -> None:
    request: dict[str, Any] = json.loads(sys.stdin.readline())
    model_path: Path = Path(request["model"])
    if not model_path.is_dir():
        raise ValueError(
            "Local memory model not installed; see docs/local-memory.md"
        )
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from sentence_transformers import SentenceTransformer

    import torch

    device: str = (
        "cuda"
        if request.get("device") == "cuda" and torch.cuda.is_available()
        else "cpu"
    )

    def load(target: str) -> Any:
        return SentenceTransformer(
            str(model_path),
            device=target,
            local_files_only=True,
            trust_remote_code=False,
        )

    model: Any

    try:
        model = load(device)
    except torch.cuda.OutOfMemoryError:
        device = "cpu"
        model = load(device)
        torch.cuda.empty_cache()
    # Зміна файлів моделі робить збережені вектори застарілими навіть за
    # того самого шляху.
    fingerprint: Any = hashlib.sha256()
    model_file: Path

    for model_file in sorted(model_path.rglob("*")):
        if model_file.is_file():
            stat: os.stat_result = model_file.stat()
            fingerprint.update(
                f"{model_file.relative_to(model_path)}:{stat.st_size}:{stat.st_mtime_ns}".encode()
            )

    def embed(texts: Sequence[str]) -> list[list[float]]:
        nonlocal device
        try:
            return model.encode(
                list(texts),
                normalize_embeddings=True,
                show_progress_bar=False,
                batch_size=8,
            ).tolist()
        except torch.cuda.OutOfMemoryError:
            device = "cpu"
            model.to(device)
            torch.cuda.empty_cache()
            return model.encode(
                list(texts),
                normalize_embeddings=True,
                show_progress_bar=False,
                batch_size=8,
            ).tolist()

    index: MemoryIndex = MemoryIndex(
        Path(request["root"]),
        Path(request["database"]),
        embed,
        fingerprint.hexdigest(),
    )

    try:
        print(json.dumps({"ready": device}), flush=True)
        line: str
        for line in sys.stdin:
            query: str = json.loads(line)["query"]
            changed: int = 0 if query else index.refresh()
            matches: list[dict[str, object]] = (
                index.search(query) if query else []
            )
            print(
                json.dumps(
                    {"changed": changed, "matches": matches, "device": device},
                    ensure_ascii=False,
                ),
                flush=True,
            )
    finally:
        index.close()


if __name__ == "__main__":
    main()
