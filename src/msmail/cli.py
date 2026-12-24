from __future__ import annotations

from contextlib import contextmanager, nullcontext
from threading import Timer

import typer
from click import ClickException
from typer.core import TyperGroup

from msmail import __version__
from msmail.console import interactive_terminal
from msmail.core import auth as auth_core, policy
from msmail.core.errors import MsmailError

from msmail.commands import auth
from msmail.commands import delete as delete_command
from msmail.commands import doctor as doctor_command
from msmail.commands import export as export_command
from msmail.commands import draft as draft_command
from msmail.commands import list as list_command
from msmail.commands import mark as mark_command
from msmail.commands import move as move_command
from msmail.commands import read as read_command
from msmail.commands import save_attachments as save_attachments_command
from msmail.commands import search as search_command
from msmail.commands import send as send_command
from msmail.commands import respond as respond_command
from msmail.commands import smime as smime_command


@contextmanager
def _policy_status():
    timer = Timer(0.5, typer.echo, args=("Running policy checks...",), kwargs={"err": True})
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()


def _confirm_policy(report: str, operation: str) -> bool | None:
    if not interactive_terminal():
        return None
    question = {
        "send": "Send message anyway?",
        "edit": "Upload changes to this draft anyway?",
    }.get(operation, "Upload draft anyway?")
    typer.echo(report, err=True)
    return typer.confirm(f"{question} (y/N)", default=False, show_default=False, prompt_suffix=" ", err=True)


class MailGroup(TyperGroup):
    def invoke(self, ctx):
        json_output = "--json" in ctx.args

        def confirm(report: str, operation: str) -> bool | None:
            return None if json_output else _confirm_policy(report, operation)

        status = _policy_status if not json_output and interactive_terminal() else nullcontext
        with auth_core.token_session(), policy.interactive(confirm, status=status):
            try:
                return super().invoke(ctx)
            except (MsmailError, OSError, ValueError) as exc:
                raise ClickException(str(exc)) from exc


app = typer.Typer(
    cls=MailGroup,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
    help="Microsoft Graph mail CLI.",
    no_args_is_help=True,
)

def _print_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(False, "--version", is_eager=True, callback=_print_version,
                                 help="Print the installed msmail version and exit."),
) -> None:
    pass


app.add_typer(auth.app, name="auth")
app.add_typer(draft_command.app, name="draft")
app.add_typer(smime_command.app, name="smime")
app.command("list")(list_command.list_messages)
app.command("read")(read_command.read_message)
app.command("export")(export_command.export_message)
app.command("delete")(delete_command.delete_message)
app.command("doctor")(doctor_command.doctor)
app.command("move")(move_command.move_message)
app.command("mark")(mark_command.mark_message)
app.command("save-attachments")(save_attachments_command.save_attachments)
app.command("search")(search_command.search_messages)
app.command("send")(send_command.send_message)
app.command("folders")(search_command.list_folders)
app.command("reply")(respond_command.reply_message)
app.command("forward")(respond_command.forward_message)
