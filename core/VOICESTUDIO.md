# Local Ukrainian speech with VoiceStudio

Fish Audio remains the default. To use the prepared local voice, set
`SENKO_TTS_PROVIDER=voicestudio` in Core's environment and restart Core.
Upgrade Desktop and Core together. No Fish credentials are required in local
mode. To return to Fish, set `SENKO_TTS_PROVIDER=fish`, supply
`SENKO_SAN_API_KEY` and `SENKO_SAN_VOICE_ID`, and restart Core. There is no
automatic cloud fallback. The choice affects speech synthesis only. The
dialogue model and tools keep their existing network behavior.

## Switch an existing installation

The checkout and the system service have separate configuration files.
For development, change the single `SENKO_TTS_PROVIDER` line in the checkout's
private `.env` and restart the development Core. For the installed service,
use `sudoedit /etc/senka/core.env`. Keep both Fish credentials in place
and change only the provider line.

| Provider line | Speech path |
| --- | --- |
| `SENKO_TTS_PROVIDER=voicestudio` | Local runtime under the Core account |
| `SENKO_TTS_PROVIDER=fish` | Fish Audio receives reply text for synthesis |

Wait for an idle session, check `senko mode`, then run
`sudo systemctl restart senka-core.service` and `senko status`.
Core starts in Sleep. Use `senko mode active` when ready to resume.
Once both components support streaming, switching providers requires no
Desktop reinstall, profile import or model removal.

## Local prerequisites

This integration targets Arch Linux, bubblewrap, CUDA and the prepared lab
layout. Run as the Core account. The default private directory is
`~/senko-lab-tts/voice-runtime`. Override it via `SENKO_VS_RUNTIME_DIR`.
Its parent must contain the following resources.

- `vs-test/vs` holds VoiceStudio 0.6.1 at `a9855fc026b9344b87f33d2ed39dc3a520329451`.
- `omni` holds the local k2-fsa/OmniVoice weights and audio_tokenizer
  (lab revision `3fc979d1cd72492cd679c5ac2611e0d7ac047ba1`).
- `env` holds the lab's Python 3.12 GPU base with PyTorch and torchaudio 2.11.
- `vs-test/prepared-evening` holds the four clips joined in timestamp order
  with their original pauses (8.88 s, mono PCM16, 24 kHz) as selected.wav
  and the Japanese transcript as selected.txt. The importer checks both SHA-256 digests before upload.
- `vs-test/report` contains the separate package inventories and original
  benchmark notes. No lab assets or environments are distributed here.

The production service normally runs as Senka. A private runtime owned by a
different desktop user cannot serve that unit. Provision the layout under the
actual Core account with access to CUDA and unprivileged user namespaces.
Keep permissions private. The installer preserves these settings but does not
install VoiceStudio, transfer a voice, or change service sandbox permissions.

For a **new** runtime only, from the checkout with the lab base and uv cache
already prepared, run the following in Bash. Stop if versions differ or
offline dependencies are missing.

```bash
set -eu
umask 077
run="${SENKO_VS_RUNTIME_DIR:-$HOME/senko-lab-tts/voice-runtime}"
lab="$(dirname "$run")"
report="$lab/vs-test/report"
test "$(git -C "$lab/vs-test/vs" rev-parse HEAD)" = a9855fc026b9344b87f33d2ed39dc3a520329451
test -z "$(git -C "$lab/vs-test/vs" status --porcelain)"
uv pip freeze --offline --python "$lab/env/bin/python" | diff -u "$report/gpu-base.txt" -
mkdir -m 700 "$run"
uv venv --offline --python 3.12.16 "$run/server"
uv pip install --offline --python "$run/server/bin/python" --only-binary :all: \
    --no-deps --link-mode copy -r "$report/server-overlay.txt"
uv pip freeze --offline --python "$run/server/bin/python" | diff -u "$report/server-overlay.txt" -
```

With Core stopped, run `.venv/bin/python -m voice.model.studio` once from
the configured checkout. Export any path overrides in this shell. The setup
command displays VoiceStudio's own model disclosure and asks for explicit
acceptance if needed. Review the [model terms](https://huggingface.co/k2-fsa/OmniVoice)
including the noncommercial weights and separate tokenizer terms.
Model acceptance does not document consent from a speaker. The importer
makes no own-voice or speaker-consent attestation.

The command creates a clone only in a fresh database (the built-in demo is
allowed). It saves the verified ID and checksums to private `selected.json`.
For a pre-existing profile supply `SENKO_VS_PROFILE_ID` explicitly. The ID,
name, type, reference bytes and unmodified Japanese transcript are checked
on every start. Keep the database, reference, generated files and caches
outside the checkout. Never copy a licence receipt from another database.

## Operation

### Clean B2 voice

For a prepared Core account, create an empty file named `clean-rvc` inside
the private VoiceStudio runtime to enable B2. Remove only this marker to
return to the PyAV processing described below. Restart Core after changing
the marker. The choice is local to that account and does not affect Fish.

B2 requires the verified evening profile and the following private assets
in `rvc-five` beside `voice-runtime`, readable by the Core account.

- `2.zip` contains NeuroSenko RVC v2 weights and its FAISS index. The worker
  checks the archive digest before reading either file.
- `applio/rvc` comes from Applio revision `a8e5ad43c4c47f6251b696740bb4c1e64410a65d`.
- `config.json` and `pytorch_model.bin` are ContentVec. `rmvpe.pt` supplies pitch.
- `deps` contains the separate Python 3.12 RVC dependencies, including
  transformers 4.48.3, librosa, scipy and faiss-cpu. Keep this overlay
  separate from the VoiceStudio server environment.

The installer does not provision these assets. Use only trusted packages.
Core requests Ukrainian PCM with 32 steps, speed 1 and seed 106. A second
network-isolated GPU worker converts each complete phrase using ContentVec,
RMVPE and NeuroSenko (index weight 0.70, protection 0.33, no pitch offset).
It softens bright peaks, smooths pitch and reduces noise using each phrase's
own pauses. Both WAV and Desktop playback use the same output. Playback
starts after the entire phrase is processed. Cancelling during conversion
discards the worker and partial audio. The next phrase reloads the weights.
Missing assets or conversion failures do not cause a switch to cloud TTS.

### Standard voice

Without the marker, local speech targets 85% tempo and a pitch two semitones lower. Core requests
a compensated speed from OmniVoice and resamples each utterance to 24 kHz
with PyAV. Both streaming and WAV output use the same filter. The Japanese
reference stays unchanged. Adjust TEMPO and PITCH_SEMITONES in voice/model/studio.py.

Start the usual private bus and Desktop, then launch Core with
`SENKO_TTS_PROVIDER=voicestudio .venv/bin/python -m pipeline.main`.
Switch to Active. Core starts one isolated Uvicorn process alongside the
existing model workers. Only the server sees its private loopback port
18642. Core uses a private Unix socket, checks peer ownership and child PID,
and disables HTTP proxies and redirects. A health check precedes an inaudible
warm-up. Look for `VoiceStudio ready` in Core logs after CUDA FP16 verification.
Startup or synthesis failures leave text history intact. Check prerequisites,
profile checksums and licence status, then re-enter Active to restart.

In standard mode OmniVoice uses eager execution, 16 steps, language uk, default sampling,
and 24 kHz mono PCM16 LE. Each existing phrase gets one request. Desktop
starts a single output stream per phrase with up to one second of queued PCM.
Multi-sentence requests can play before later sentences finish rendering.
A long single sentence can still wait for a full render. Backpressure during
real playback can increase HTTP completion time.

`senko interrupt` immediately aborts playback, clears waiting audio and
cancels the in-flight request. GPU work may briefly continue after disconnect.
Normal mode requests retain Senko's existing finish-response and playback
drain. Interrupt first to skip the current reply. Leaving Active releases
VoiceStudio in Silent and Sleep. Shutdown waits for the server and escalates
only for the owned sandbox after six seconds. The profile persists.

## Standard mode checks, 2026-12-14

RTX 5060 Ti, local Whisper large-v3 CUDA and multilingual MiniLM CPU,
empty temporary memory, private D-Bus, PortAudio with ALSA null output.
Three Active → Silent → Sleep cycles used the real model lifecycle and
the lab's A/B/C texts. Whisper and embeddings remained warm during short
sleeps. Times in seconds, measured from launch for health and warm-up,
then from request for subsequent first PCM. RSS and VRAM are samples in MiB.

| Cycle | Health | Warm-up PCM | Repeat A | First B | C | RSS | VRAM | Exit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 4.360 | 15.405 | .577 | .788 | .657 | 2072 | 2654 | .778 |
| 2 | 4.222 | 10.581 | .575 | .769 | .656 | 2189 | 2398 | .784 |
| 3 | 4.024 | 10.300 | .573 | .768 | .655 | 2191 | 2398 | .788 |

Each TTS PID disappeared from GPU accounting after shutdown. The control A
at seed 42 produced identical PCM with explicit 16 steps and with the server
default. For B twice in one request, the first client callback was around
0.77 s and streaming finished in 1.57–1.60 s. A separate ordinary request
returned its first 20 ms at 1.059 s and finished at 1.416 s. These are sample
measurements with a silent sink. Physical output latency, perceived voice
quality, concurrent local LLM load and long sessions remain unmeasured.

A separate test interrupted B + C + B twice during playback over the private
bus. Both queues drained in 10 ms in that run, the waiting fragment was
discarded, and the same worker delivered a new response. This measures client
cancellation and queue cleanup, not GPU computation stopping.
