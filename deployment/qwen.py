"""Single-slot server, supervised exclusively by systemd."""
import os
from pathlib import Path
import socket
import subprocess

if __name__ == "__main__":
    server: str = os.getenv("SENKO_SERVER", "/usr/lib/ollama/llama-server")
    model: Path = Path(os.getenv("SENKO_GGUF", "/opt/senko-models/Qwen3.5-9B-Q4_K_M.gguf"))
    key: Path = Path(os.environ["SENKO_KEY_FILE"])
    port: int = int(os.getenv("SENKO_PORT", "18089"))
    if not os.access(model, os.R_OK) or not key.read_text().strip():
        raise ValueError("Check Qwen model and key permissions")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))
    devices: str = subprocess.check_output([server, "--list-devices"], stderr=subprocess.STDOUT, text=True)
    if "CUDA0:" not in devices:
        raise RuntimeError("CUDA device unavailable")
    os.execv(server, [server, "--host", "127.0.0.1", "--port", str(port),
             "--api-key-file", str(key), "-m", str(model), "--alias", os.getenv("SENKO_ALIAS", "senka"),
             "-np", "1", "-c", os.getenv("SENKO_CONTEXT", "4096"), "--jinja", "-ngl", "all",
             "--device", "CUDA0", "--no-webui"])
