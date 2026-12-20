# Команди консолі передають запити запущеним службам через D-Bus.

import asyncio
from enum import Enum
from typing import Any

from dbus_fast.errors import AuthError, DBusError
import typer

from senko_protocol.enum import MicrophoneActions, RuntimeMode
from senko_protocol.dbus import (
    BusClient,
    CORE_NAME,
    CORE_PATH,
    CORE_INTERFACE,
    DESKTOP_PATH,
    DESKTOP_INTERFACE,
    desktop_name,
)


app: typer.Typer = typer.Typer(
    name="senko",
    help="Senko-San desktop assistant CLI",
    no_args_is_help=True,
)
microphone_app: typer.Typer = typer.Typer(help="Control microphone")
app.add_typer(microphone_app, name="microphone")


class MicrophoneState(str, Enum):
    ON = "on"
    OFF = "off"
    SWITCH = "switch"


async def invoke(member: str, *args: Any) -> Any:
    connection: BusClient = BusClient()
    try:
        connection.start()
        await connection.wait_ready(timeout=3)
        if member in ("Status", "GetMode", "SetMode"):
            return (
                await connection.call(
                    CORE_NAME,
                    CORE_PATH,
                    CORE_INTERFACE,
                    member,
                    "s" if args else "",
                    list(args),
                )
            )[0]

        if member == "SubmitText":
            return (
                await connection.call(
                    CORE_NAME,
                    CORE_PATH,
                    CORE_INTERFACE,
                    member,
                    "s",
                    list(args),
                    cancellable=True,
                )
            )[0]
        result: list[bool] = await connection.call(
            desktop_name(),
            DESKTOP_PATH,
            DESKTOP_INTERFACE,
            member,
            "s" if args else "",
            list(args),
            cancellable=member in ("SetMicrophone", "TogglePushToTalk"),
        )
        if member == "Interrupt":
            return None
        return dict(zip(("enabled", "active", "recording"), result))
    finally:
        await connection.stop()


async def send_microphone_command(
    action: MicrophoneActions,
) -> dict[str, bool]:
    return await invoke("SetMicrophone", action.name.lower())


@microphone_app.callback(invoke_without_command=True)
def microphone(
    ctx: typer.Context,
    state: MicrophoneState | None = typer.Argument(None),
) -> None:
    if state is None and ctx.invoked_subcommand is not None:
        return
    try:
        result: dict[str, bool] = asyncio.run(
            invoke("GetMicrophone")
            if state is None
            else send_microphone_command(MicrophoneActions[state.name]),
        )
    except (
        OSError,
        EOFError,
        RuntimeError,
        TimeoutError,
        AuthError,
        DBusError,
    ) as error:
        typer.echo(f"Cannot control Senko microphone: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo(f"Microphone: {'on' if result['enabled'] else 'off'}")


@app.command()
def push_to_talk() -> None:
    """Toggle manual recording; invoke again to submit and restore the microphone."""
    try:
        result: dict[str, bool] = asyncio.run(invoke("TogglePushToTalk"))
    except (
        OSError,
        EOFError,
        RuntimeError,
        TimeoutError,
        AuthError,
        DBusError,
    ) as error:
        typer.echo(f"Cannot toggle push-to-talk: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo(
        "Recording started" if result["recording"] else "Recording finished"
    )


@app.command()
def send(
    text: str = typer.Argument(..., help="Text to send to Senko Core."),
) -> None:
    """Send a text request for LLM processing."""
    if not text.strip():
        raise typer.BadParameter("Text must not be empty", param_hint="text")

    try:
        asyncio.run(invoke("SubmitText", text))
    except (
        OSError,
        EOFError,
        RuntimeError,
        TimeoutError,
        AuthError,
        DBusError,
    ) as error:
        typer.echo(f"Cannot send text to Senko Core: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo("Text sent to Senko Core")


@app.command()
def interrupt() -> None:
    """Stop desktop playback and discard the interrupted responses."""
    try:
        asyncio.run(invoke("Interrupt"))
    except (
        OSError,
        EOFError,
        RuntimeError,
        TimeoutError,
        AuthError,
        DBusError,
    ) as error:
        typer.echo(f"Cannot interrupt Senko: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo("Playback interrupted")


@app.command()
def mode(state: RuntimeMode | None = typer.Argument(None)) -> None:
    """Show or set active, silent, or sleep mode."""
    try:
        result: str = asyncio.run(
            invoke("GetMode")
            if state is None
            else invoke("SetMode", state.value)
        )
    except (
        OSError,
        EOFError,
        RuntimeError,
        TimeoutError,
        AuthError,
        DBusError,
    ) as error:
        typer.echo(f"Cannot change Senko mode: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo(f"Mode: {result}")


@app.command()
def status() -> None:
    """Check Core's named D-Bus service."""
    try:
        asyncio.run(invoke("Status"))
    except (
        OSError,
        EOFError,
        RuntimeError,
        TimeoutError,
        AuthError,
        DBusError,
    ) as error:
        typer.echo(f"Cannot connect to Senko Core: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo("Senko Core is ready")


if __name__ == "__main__":
    app()
