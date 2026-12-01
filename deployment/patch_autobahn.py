"""Guard late invocation errors after disconnection in Autobahn 26.11.2.

Run with the application interpreter after uv sync. Autobahn already skips
late successful results; this applies the same guard to its error path.
"""

from importlib.metadata import Distribution, distribution
from pathlib import Path
import os
import sys
import tempfile
from typing import TextIO


ORIGINAL: str = '''                            def error(err):
                                del self._invocations[msg.request]

                                errmsg = txaio.failure_message(err)
'''
FIXED: str = '''                            def error(err):
                                del self._invocations[msg.request]

                                if self._transport is None:
                                    return

                                errmsg = txaio.failure_message(err)
'''


def main() -> None:
    package: Distribution = distribution("autobahn")
    if package.version != "26.11.2":
        raise RuntimeError("Re-evaluate the invocation patch for this Autobahn version")
    path: Path = Path(package.locate_file("autobahn/wamp/protocol.py"))
    if not path.resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("Dependency is symlinked outside this environment; install it with --link-mode copy first")
    source: str = path.read_text()
    if FIXED in source:
        return
    if source.count(ORIGINAL) != 1:
        raise RuntimeError("Unexpected Autobahn protocol source; refusing to patch")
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
    print("Applied Autobahn 26.11.2 disconnected invocation guard")


if __name__ == "__main__":
    main()
