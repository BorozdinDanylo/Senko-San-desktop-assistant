#!/usr/bin/env bash

# Додаємо бібліотеки CUDA з віртуального середовища до шляхів пошуку.
export LD_LIBRARY_PATH="$PWD/.venv/lib/python3.14/site-packages/nvidia/cublas/lib:$PWD/.venv/lib/python3.14/site-packages/nvidia/cudnn/lib:$LD_LIBRARY_PATH"

uv run src/whisper/main.py