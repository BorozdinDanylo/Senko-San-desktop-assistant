# Перевірка аудіовходу Qwen3.5-9B

На RTX 5060 Ti запущено llama-server з Qwen3.5-9B-Q4_K_M.gguf, CUDA0, одним слотом на 4096 токенів без проєктора. Для повторення задай SENKO_PORT, SENKO_KEY_FILE та SENKO_ALIAS як у локального сервера і запусти `python evaluation/qwen_audio.py`. Тест використовує секунду синтетичної тиші PCM16 16 кГц, без мікрофона.

- GET /props повернув audio=false, vision=false, video=false.
- Контрольний POST /v1/chat/completions з текстом повернув OK.
- Додавання input_audio (WAV) до того ж запиту дало HTTP 500 з повідомленням «audio input is not supported».

[Конфігурація вихідної моделі](https://huggingface.co/Qwen/Qwen3.5-9B/raw/main/config.json) визначає текстовий і візуальний компоненти. Підказка сервера про mmproj загальна. Візуальний проєктор не додає аудіоенкодер. [Qwen3-ASR](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) є окремою моделлю розпізнавання. Залишаємо Whisper. Підстав зарахувати його VRAM як доступну для більшої мовної моделі немає.
