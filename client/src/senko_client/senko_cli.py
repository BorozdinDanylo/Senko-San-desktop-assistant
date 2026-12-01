import asyncio
from enum import Enum
from typing import Any

from autobahn.wamp.exception import ApplicationError, TransportLost
import typer

from senko_protocol.enum import MicrophoneActions
from senko_protocol.wamp import CORE_STATUS, MICROPHONE_GET, MICROPHONE_SET, WampClient


app: typer.Typer = typer.Typer(
    name="senko", help="Senko-San desktop assistant CLI", no_args_is_help=True,
)
microphone_app: typer.Typer = typer.Typer(help="Control microphone")
app.add_typer(microphone_app, name="microphone")


class MicrophoneState(str, Enum):
    ON = "on"
    OFF = "off"
    SWITCH = "switch"


async def invoke(uri: str, *args: Any) -> Any:
    connection: WampClient = WampClient("cli")
    try:
        connection.start()
        await connection.wait_ready(timeout=3)
        return await connection.call(uri, *args)
    finally:
        await connection.stop()


async def send_microphone_command(action: MicrophoneActions) -> dict[str, bool]:
    return await invoke(MICROPHONE_SET, action.name.lower())


@microphone_app.callback(invoke_without_command=True)
def microphone(
    ctx: typer.Context,
    state: MicrophoneState | None = typer.Argument(None),
) -> None:
    if state is None and ctx.invoked_subcommand is not None:
        return

    try:
        result: dict[str, bool] = asyncio.run(
            invoke(MICROPHONE_GET) if state is None
            else send_microphone_command(MicrophoneActions[state.name]),
        )
    except (OSError, RuntimeError, TimeoutError, ApplicationError, TransportLost) as error:
        typer.echo(f"Cannot control Senko microphone: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo(f"Microphone: {'on' if result['enabled'] else 'off'}")


@app.command()
def status() -> None:
    """Check Core's registered procedure through the local router."""
    try:
        asyncio.run(invoke(CORE_STATUS))
    except (OSError, RuntimeError, TimeoutError, ApplicationError, TransportLost) as error:
        typer.echo(f"Cannot connect to Senko Core: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo("Senko Core is ready")


if __name__ == "__main__":
    app()
