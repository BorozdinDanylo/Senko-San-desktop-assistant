# Генеруємо конфігурацію приватної шини D-Bus і правила доступу до
# служб.

"""Generate private bus policy for explicitly authorized Unix principals.

This writes reviewable files only to the requested new output directory.
It neither modifies accounts nor installs/restarts any service.
"""

import argparse
import os
from pathlib import Path
import pwd
import xml.etree.ElementTree as ET
from urllib.parse import quote


CORE_NAME: str = "org.senko.Core"
CORE_INTERFACE: str = "org.senko.Core1"
DESKTOP_INTERFACE: str = "org.senko.Desktop1"
BUS_INTERFACE: str = "org.freedesktop.DBus"


def bus_config(core_uid: int, desktop_uids: list[int], path: Path) -> str:
    if not path.is_absolute():
        raise ValueError("Bus socket path must be absolute")
    root: ET.Element = ET.Element("busconfig")
    ET.SubElement(root, "type").text = "system"
    ET.SubElement(
        root, "listen"
    ).text = f"unix:path={quote(str(path), safe='/')}"
    ET.SubElement(root, "auth").text = "EXTERNAL"

    for key, value in {
        "max_message_size": 32 * 1024 * 1024,
        "max_incoming_bytes": 128 * 1024 * 1024,
        "max_outgoing_bytes": 128 * 1024 * 1024,
        "max_connections_per_user": 64,
        # Резервуємо місця для відповідей на скасування активних завдань
        # обох служб.
        "max_replies_per_connection": 1024,
    }.items():
        ET.SubElement(root, "limit", name=key).text = str(value)

    default: ET.Element = ET.SubElement(root, "policy", context="default")
    ET.SubElement(default, "deny", user="*")
    ET.SubElement(default, "deny", own="*")
    ET.SubElement(default, "deny", send_type="method_call")
    ET.SubElement(default, "deny", send_type="signal")
    ET.SubElement(default, "deny", receive_type="signal")
    ET.SubElement(default, "allow", receive_type="method_call")

    for kind in ("method_return", "error"):
        ET.SubElement(
            default, "allow", send_type=kind, send_requested_reply="true"
        )
        ET.SubElement(
            default, "allow", receive_type=kind, receive_requested_reply="true"
        )

    ET.SubElement(
        default, "allow", receive_sender=BUS_INTERFACE, receive_type="signal"
    )
    for member in (
        "Hello",
        "RequestName",
        "ReleaseName",
        "ListNames",
        "NameHasOwner",
        "GetNameOwner",
        "AddMatch",
        "RemoveMatch",
        "GetId",
        "GetConnectionUnixUser",
        "GetConnectionCredentials",
    ):
        ET.SubElement(
            default,
            "allow",
            send_destination=BUS_INTERFACE,
            send_interface=BUS_INTERFACE,
            send_member=member,
        )

    for uid in sorted({core_uid, *desktop_uids}):
        ET.SubElement(default, "allow", user=str(uid))
    core: ET.Element = ET.SubElement(root, "policy", user=str(core_uid))
    ET.SubElement(core, "allow", own=CORE_NAME)
    ET.SubElement(
        core, "allow", send_type="signal", send_interface=CORE_INTERFACE
    )

    for uid in sorted(set(desktop_uids)):
        name: str = f"org.senko.Desktop.u{uid}"
        desktop: ET.Element = ET.SubElement(root, "policy", user=str(uid))
        ET.SubElement(desktop, "allow", own=name)

        for destination, interface in (
            (name, DESKTOP_INTERFACE),
            (CORE_NAME, CORE_INTERFACE),
        ):
            ET.SubElement(
                desktop,
                "allow",
                send_destination=destination,
                send_interface=interface,
            )
            ET.SubElement(
                desktop,
                "allow",
                send_destination=destination,
                send_interface="org.freedesktop.DBus.Introspectable",
            )

        ET.SubElement(
            desktop,
            "allow",
            send_type="signal",
            send_interface=DESKTOP_INTERFACE,
        )
        ET.SubElement(
            desktop,
            "allow",
            receive_type="signal",
            receive_sender=name,
            receive_interface=DESKTOP_INTERFACE,
        )
        ET.SubElement(
            desktop,
            "allow",
            receive_type="signal",
            receive_sender=CORE_NAME,
            receive_interface=CORE_INTERFACE,
        )
        # Користувачі з переліку спільно використовують Core. Він може
        # керувати лише тими клієнтами Desktop, чиї UID явно дозволені.
        ET.SubElement(
            core,
            "allow",
            send_destination=name,
            send_interface=DESKTOP_INTERFACE,
        )
        ET.SubElement(
            core,
            "allow",
            send_destination=name,
            send_interface="org.freedesktop.DBus.Introspectable",
        )

    ET.indent(root)
    return (
        '<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )


def generate(
    destination: Path, core_user: str, desktop_users: list[str], path: Path
) -> None:
    if not desktop_users:
        raise ValueError("At least one desktop user must be authorized")
    core_uid: int = pwd.getpwnam(core_user).pw_uid
    uids: list[int] = [pwd.getpwnam(user).pw_uid for user in desktop_users]
    if core_uid in uids:
        raise ValueError(
            "Production Core and Desktop must use different Linux UIDs"
        )
    config: str = bus_config(core_uid, uids, path)
    destination.mkdir(mode=0o700)
    (destination / "bus.conf").write_text(config)
    (destination / "core.env").write_text(f"SENKO_SOCKET_PATH={path}\n")
    os.chmod(destination / "bus.conf", 0o600)
    os.chmod(destination / "core.env", 0o600)


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument("destination", type=Path)
    parser.add_argument("--core-user", default="Senka")
    parser.add_argument("--desktop-user", action="append", required=True)
    parser.add_argument(
        "--socket", type=Path, default=Path("/run/senko/senko.sock")
    )
    args: argparse.Namespace = parser.parse_args()
    generate(args.destination, args.core_user, args.desktop_user, args.socket)


if __name__ == "__main__":
    main()
