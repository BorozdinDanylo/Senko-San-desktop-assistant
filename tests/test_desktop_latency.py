# Звіряємо часові мітки мовлення та шлях повернення PCM до клієнта.

"""Verify the speech timestamps and PCM return path on a private D-Bus without hardware."""

import os
from pathlib import Path
import re
import subprocess
import sys
import unittest


class DesktopLatencyTests(unittest.TestCase):
    def test_synthetic_tone_reaches_desktop_with_correlated_timestamps(
        self,
    ) -> None:
        measurement: subprocess.CompletedProcess[str] = subprocess.run(
            [
                sys.executable,
                "-m",
                "evaluation.routing.desktop_latency",
                "--check",
            ],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=30,
            env={
                **os.environ,
                "SENKO_ENDPOINT_SECONDS": "0.6",
                "HF_HUB_OFFLINE": "1",
            },
        )
        self.assertEqual(measurement.returncode, 0, measurement.stderr)
        self.assertIn("Signal > -45 dBFS, n 1", measurement.stdout)
        self.assertNotIn("bound method", measurement.stdout)
        values: dict[str, float] = {
            stage: float(ms)
            for stage, ms in re.findall(
                r"voice active (\w+) n median p95 \(ms\) 1 ([\d.]+)",
                measurement.stdout,
            )
        }
        self.assertGreaterEqual(values["endpoint"], 500)
        self.assertGreaterEqual(values["audio"], values["endpoint"])
        self.assertLess(values["first_phrase"], values["audio"])
