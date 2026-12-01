"""Generate private deployment credentials in a new directory; never overwrite."""

import os
from pathlib import Path
import secrets
import sys


def generate(destination: Path) -> None:
    destination.mkdir(mode=0o700)
    tickets: dict[str, str] = {
        identity: secrets.token_hex(32) for identity in ("core", "desktop", "cli", "tray")
    }
    contents: dict[str, str] = {
        f"{identity}.ticket": f"{ticket}\n" for identity, ticket in tickets.items()
    }
    contents["tickets.env"] = "".join(
        f"SENKO_{identity.upper()}_TICKET={ticket}\n" for identity, ticket in tickets.items()
    )
    for name, content in contents.items():
        descriptor: int = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as output:
            output.write(content)


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
