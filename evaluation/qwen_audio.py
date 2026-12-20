# Порівнюємо реакцію локального сервера на штучну тишу й контрольний
# текст.

"""Probe the local llama-server with synthetic silence and a text control."""

import base64
import io
import json
import os
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request
import wave


def probe() -> None:
    port: int = int(os.getenv("SENKO_PORT", "18089"))
    endpoint: str = f"http://127.0.0.1:{port}"
    headers: dict[str, str] = {
        "Authorization": "Bearer "
        + Path(os.environ["SENKO_KEY_FILE"]).read_text().strip(),
        "Content-Type": "application/json",
    }
    client: urllib.request.OpenerDirector = urllib.request.build_opener(
        urllib.request.ProxyHandler({})
    )

    def request(
        path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        data: bytes | None = json.dumps(payload).encode() if payload else None
        req: urllib.request.Request = urllib.request.Request(
            endpoint + path, data=data, headers=headers
        )
        with client.open(req, timeout=30) as response:
            return json.load(response)

    print("Modalities", request("/props").get("modalities"))
    wav: io.BytesIO = io.BytesIO()

    with wave.open(wav, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        stream.writeframes(bytes(32000))

    parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": "Transcribe audio if present, otherwise say OK.",
        }
    ]
    payload: dict[str, Any] = {
        "model": os.getenv("SENKO_ALIAS", "senka"),
        "messages": [{"role": "user", "content": parts}],
        "max_tokens": 16,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    print(
        "Text control",
        request("/v1/chat/completions", payload)["choices"][0]["message"][
            "content"
        ],
    )
    parts.append(
        {
            "type": "input_audio",
            "input_audio": {
                "data": base64.b64encode(wav.getvalue()).decode(),
                "format": "wav",
            },
        }
    )

    try:
        request("/v1/chat/completions", payload)
    except urllib.error.HTTPError as error:
        detail: str = error.read(400).decode(errors="replace")
        if "audio input is not supported" not in detail:
            raise
        print("Audio unsupported", error.code, detail)
        return

    print(
        "Audio request accepted. Verify transcription with known speech before replacing ASR."
    )


if __name__ == "__main__":
    probe()
