"""Apply the Unix-endpoint fix required by Crossbar 26.11.1.

Upstream's endpoint helper probes an unused TCP port for *all* endpoint types.
Limit that existing port-selection block to TCP. No routing logic is changed.
Run with the isolated router interpreter after each uv sync/reinstall.
"""

from importlib.metadata import Distribution, distribution
from pathlib import Path
import os
import sys
import tempfile
from typing import TextIO


ORIGINAL: str = '''    if "portrange" in config:
        # first free port in given range
        config["port"] = first_free_tcp_port(host=config.get("interface", ""), portrange=config["portrange"])
    else:
        if "port" not in config or config["port"] is None:
            # random free port
            config["port"] = get_free_tcp_port(host=config.get("interface", ""))
'''
FIXED: str = '    if config["type"] == "tcp":\n' + ''.join(
    '    ' + line if line.strip() else line for line in ORIGINAL.splitlines(keepends=True)
)


def main() -> None:
    package: Distribution = distribution("crossbar")
    if package.version != "26.11.1":
        raise RuntimeError("Re-evaluate the endpoint patch for this Crossbar version")
    path: Path = Path(package.locate_file("crossbar/common/twisted/endpoint.py"))
    if not path.resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("Dependency is symlinked outside this environment; install it with --link-mode copy first")
    source: str = path.read_text()
    if FIXED in source:
        return
    if source.count(ORIGINAL) != 1:
        raise RuntimeError("Unexpected Crossbar endpoint source; refusing to patch")
    # Replace atomically to break uv's cache hardlink rather than editing the
    # shared cached wheel (or another environment) in place.
    descriptor: int
    temporary_name: str
    descriptor, temporary_name = tempfile.mkstemp(dir=path.parent)
    temporary: Path = Path(temporary_name)
    output: TextIO
    try:
        with os.fdopen(descriptor, "w") as output:
            output.write(source.replace(ORIGINAL, FIXED))
        temporary.chmod(path.stat().st_mode & 0o777)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    print("Applied Crossbar 26.11.1 Unix-only endpoint fix")


if __name__ == "__main__":
    main()
