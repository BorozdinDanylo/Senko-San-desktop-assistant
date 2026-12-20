# Обчислюємо споживання пам’яті процесом і його нащадками, включно з
# пам’яттю GPU.

"""Read-only Linux process-tree RSS/PSS/CPU and NVIDIA VRAM sampling.

Example: python scripts/measure_resources.py --pid CORE_PID --pid DESKTOP_PID --samples 10
Run once in Sleep and once during real maximum workload; compare the JSON artifacts.
"""

import argparse
import json
from pathlib import Path
import subprocess
import time
from typing import Any


def process_tree(roots: list[int]) -> list[int]:
    parents: dict[int, int] = {}
    entry: Path
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                status: str = (entry / "status").read_text()
                parent: str = next(
                    line.split()[1]
                    for line in status.splitlines()
                    if line.startswith("PPid:")
                )
                parents[int(entry.name)] = int(parent)
            except OSError, StopIteration:
                pass

    selected: set[int] = set(roots)
    while True:
        expanded: set[int] = selected | {
            pid for pid, parent in parents.items() if parent in selected
        }
        if expanded == selected:
            return sorted(selected)
        selected = expanded


def memory(pid: int) -> dict[str, Any]:
    root: Path = Path(f"/proc/{pid}")
    result: dict[str, Any] = {"pid": pid}
    try:
        result["name"] = (root / "comm").read_text().strip()
        values: dict[str, int] = {}
        line: str

        for line in (root / "smaps_rollup").read_text().splitlines():
            parts: list[str] = line.split()
            if len(parts) == 3 and parts[2] == "kB":
                values[parts[0].rstrip(":")] = int(parts[1])

        result.update(
            rss_kib=values.get("Rss"),
            pss_kib=values.get("Pss"),
            private_kib=values.get("Private_Clean", 0)
            + values.get("Private_Dirty", 0),
        )
        fields: list[str] = (
            (root / "stat").read_text().rsplit(")", 1)[1].split()
        )
        result["cpu_ticks"] = int(fields[11]) + int(fields[12])
    except OSError, ValueError:
        result["unavailable"] = True

    return result


def gpu_memory() -> dict[int, int] | None:
    try:
        result: subprocess.CompletedProcess[str] = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return {
            int(parts[0]): int(parts[1])
            for line in result.stdout.splitlines()
            if len(parts := line.split(",")) == 2
        }
    except OSError, ValueError, subprocess.SubprocessError:
        return None


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument("--pid", type=int, action="append", required=True)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--label", default="unspecified")
    args: argparse.Namespace = parser.parse_args()
    if args.samples < 1 or args.interval < 0:
        parser.error("samples must be positive and interval nonnegative")
    samples: list[dict[str, Any]] = []
    index: int

    for index in range(args.samples):
        gpu: dict[int, int] | None = gpu_memory()
        processes: list[dict[str, Any]] = [
            memory(pid) for pid in process_tree(args.pid)
        ]
        process: dict[str, Any]

        for process in processes:
            process["vram_mib"] = (
                gpu.get(process["pid"], 0) if gpu is not None else None
            )
        samples.append(
            {
                "time_unix": time.time(),
                "processes": processes,
                "rss_kib_sum": sum(
                    item.get("rss_kib") or 0 for item in processes
                ),
                "pss_kib_sum": sum(
                    item.get("pss_kib") or 0 for item in processes
                ),
            }
        )
        if index + 1 < args.samples:
            time.sleep(args.interval)

    print(
        json.dumps(
            {
                "label": args.label,
                "samples": samples,
                "peak_rss_kib_sum": max(
                    item["rss_kib_sum"] for item in samples
                ),
                "peak_pss_kib_sum": max(
                    item["pss_kib_sum"] for item in samples
                ),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
