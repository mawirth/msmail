from __future__ import annotations

import json
from dataclasses import asdict, replace
from typing import Optional

import typer
from rich.prompt import Confirm

from msmail.console import console, interactive_terminal
from msmail.core import compose
from msmail.core import drafts
from msmail.core import graph, mail, policy, render
from msmail.core.draft_upload import DraftUpload, UncertainDraft
from msmail.core.errors import MsmailError


app = typer.Typer(
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
    help="Create and manage drafts.",
    no_args_is_help=True,
)


def _recipient_summary(info: drafts.DraftInfo) -> str:
    parts = []
    if info.to:
        parts.append(f"To: {', '.join(info.to)}")
    if info.cc:
        parts.append(f"Cc: {', '.join(info.cc)}")
    if info.bcc:
        parts.append(f"Bcc: {', '.join(info.bcc)}")
    return " | ".join(parts) if parts else "(no recipients)"


def _print_draft_summary(info: drafts.DraftInfo) -> None:
    console.print(f"From: {info.from_address}", markup=False)
    console.print(f"To: {', '.join(info.to)}", markup=False)
    if info.cc:
        console.print(f"Cc: {', '.join(info.cc)}", markup=False)
    if info.bcc:
        console.print(f"Bcc: {', '.join(info.bcc)}", markup=False)
    console.print(f"Subject: {info.subject}", markup=False)
    if info.has_attachments:
        console.print("Attachments: yes")


def _confirm_discard() -> bool:
    return typer.confirm("Discard local changes? (y/N)", default=False, show_default=False, prompt_suffix=" ", err=True)


def _edit_again(error: Exception, progress: DraftUpload) -> bool:
    reason = str(error)
    if reason.startswith("Invalid compose header:"):
        reason = "Invalid compose header. Use a colon after the header name."
    typer.echo(render.display_text(reason), err=True)
    if progress.draft_id:
        typer.echo(f"Online draft {progress.draft_id} will be kept.", err=True)
    while True:
        choice = typer.prompt("[E]dit again or [D]iscard local input", default="e", err=True).strip().lower()
        if choice in ("e", "edit"):
            return True
        if choice in ("d", "discard") and _confirm_discard():
            return False


def _save_in_editor(
    template: str, *, html: bool, progress: DraftUpload, editing: bool = False,
    sign: bool = False, encrypt: bool = False, include_signature: bool = False,
) -> tuple[compose.ComposeDraft, drafts.DraftResult | drafts.DraftEditResult]:
    first = True
    unchanged = False
    with compose.draft_buffer(template) as path:
        while True:
            try:
                content = compose.run_editor(path, private=True)
                if first and content == template:
                    unchanged = True
                    break
                draft = compose.parse_compose_text(content, html=html)
                with graph.manual_writes():
                    if editing:
                        result = drafts.update_draft(
                            progress.draft_id, draft, account_email=progress.account,
                            include_signature=False, progress=progress,
                        )
                    else:
                        draft = replace(draft, sign=sign or draft.sign, encrypt=encrypt or draft.encrypt)
                        result = drafts.create_draft(
                            draft, account_email=progress.account, include_signature=include_signature,
                            progress=progress,
                        )
                return draft, result
            except compose.EditorExit as exc:
                typer.echo(str(exc), err=True)
                if _confirm_discard():
                    break
            except policy.WarningDeclined:
                typer.echo("Nothing uploaded. Returning to the editor.", err=True)
            except (KeyboardInterrupt, EOFError):
                if progress.draft_id:
                    typer.echo(f"Check online draft {progress.draft_id} before continuing.", err=True)
                raise
            except UncertainDraft:
                raise
            except (ValueError, MsmailError, OSError) as exc:
                if not _edit_again(exc, progress):
                    break
            first = False
    if editing and unchanged:
        raise compose.ComposeCancelled("Draft not modified.")
    if progress.draft_id:
        raise compose.ComposeCancelled(f"Local edits discarded. Online draft {progress.draft_id} kept.")
    raise compose.ComposeCancelled("Compose cancelled; no draft created.")


@app.command("create")
def create(
    file: Optional[str] = typer.Option(None, "--file", help="Create draft from compose file."),
    to: Optional[str] = typer.Option(None, "--to", help="Recipient address list."),
    subject: Optional[str] = typer.Option(None, "--subject", help="Draft subject."),
    body: Optional[str] = typer.Option(None, "--body", help="Plain text body."),
    body_file: Optional[str] = typer.Option(None, "--body-file", help="Read plain text body from file."),
    attach: Optional[list[str]] = typer.Option(
        None,
        "--attach",
        "-a",
        help="Attach a local file. Can be used more than once.",
    ),
    html: bool = typer.Option(False, "--html", help="Create an HTML draft; body input is treated as HTML."),
    sign: bool = typer.Option(False, "--sign", help="Create an S/MIME signed MIME draft."),
    encrypt: bool = typer.Option(False, "--encrypt", help="Create an S/MIME encrypted MIME draft."),
    no_signature: bool = typer.Option(False, "--no-signature", help="Do not append the account signature."),
    edit: bool = typer.Option(False, "--edit", help="Open the compose template in the configured editor before creating the draft."),
    json_output: bool = typer.Option(False, "--json", help="Print JSON output."),
    account: Optional[str] = typer.Option(None, "--account", help="Mail account email address."),
) -> None:
    try:
        direct = any(value is not None for value in (to, subject, body, body_file)) or bool(attach)
        if file is None and (edit or not direct) and not json_output and interactive_terminal():
            template = compose.initial_template(
                to=to, subject=subject, body=body, body_file=body_file, attachments=attach,
                sign=sign, encrypt=encrypt,
            )
            draft, result = _save_in_editor(
                template, html=html, sign=sign, encrypt=encrypt, progress=DraftUpload(account=account),
                include_signature=not no_signature,
            )
        else:
            draft = compose.draft_from_inputs(
                file=file, to=to, subject=subject, body=body, body_file=body_file,
                attachments=attach, html=html, sign=sign, encrypt=encrypt,
                edit=edit, interactive=True,
            )
            with compose.pending_edit(draft):
                result = drafts.create_draft(
                    draft, account_email=account, include_signature=not no_signature,
                )
    except compose.ComposeCancelled as exc:
        console.print(f"{exc}")
        raise typer.Exit()

    if json_output:
        console.print_json(json.dumps(asdict(result)))
        return

    console.print(f"Draft created: {result.id}")
    console.print(f"To: {', '.join(result.to)}", markup=False)
    console.print(f"Subject: {result.subject}", markup=False)
    if result.attachments:
        console.print(f"Attachments: {', '.join(result.attachments)}", markup=False)
    if draft.sign or draft.encrypt:
        console.print("This S/MIME MIME draft cannot be edited with draft edit; review before sending.")


@app.command("edit")
def edit(
    reference: Optional[str] = typer.Argument(
        None,
        metavar="INDEX_OR_ID",
        help="Draft number from last list or Graph draft ID.",
    ),
    draft_id: Optional[str] = typer.Option(None, "--id", help="Graph draft message ID."),
    json_output: bool = typer.Option(False, "--json", help="Print JSON output."),
    account: Optional[str] = typer.Option(None, "--account", help="Mail account email address."),
) -> None:
    if bool(reference) == bool(draft_id):
        raise typer.BadParameter("Use either INDEX_OR_ID or --id.")

    try:
        target = mail.MessageId(draft_id) if draft_id is not None else reference or ""
        if not json_output and interactive_terminal():
            progress = DraftUpload()
            template, info, content_type = drafts.compose_template_for_draft(
                target, account_email=account, progress=progress,
            )
            _, result = _save_in_editor(
                template, html=content_type.lower() == "html", progress=progress, editing=True,
            )
        else:
            template, info, content_type = drafts.compose_template_for_draft(target, account_email=account)
            updated = compose.edit_compose_interactively(template, html=content_type.lower() == "html")
            if updated is None:
                console.print("Draft not modified.")
                raise typer.Exit()
            with compose.pending_edit(updated):
                result = drafts.update_draft(info.id, updated, account_email=info.account, include_signature=False)
    except compose.ComposeCancelled as exc:
        console.print(f"{exc}")
        raise typer.Exit()

    if json_output:
        console.print_json(json.dumps(asdict(result)))
        return

    console.print(f"Draft updated: {result.id}")
    console.print(f"To: {', '.join(result.to)}", markup=False)
    console.print(f"Subject: {result.subject}", markup=False)


@app.command("remove-attachment")
def remove_attachment(
    reference: Optional[str] = typer.Argument(
        None, metavar="INDEX_OR_ID", help="Draft number from last list or Graph draft ID.",
    ),
    draft_id: Optional[str] = typer.Option(None, "--id", help="Graph draft message ID."),
    attachment_id: Optional[str] = typer.Option(None, "--attachment-id", help="Graph ID of the attachment to remove."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Remove without confirmation. Requires --attachment-id."),
    json_output: bool = typer.Option(False, "--json", help="Print JSON output. Requires --yes."),
    account: Optional[str] = typer.Option(None, "--account", help="Mail account email address."),
) -> None:
    """Remove one existing attachment from an online draft."""
    if bool(reference) == bool(draft_id):
        raise typer.BadParameter("Use either INDEX_OR_ID or --id.")
    if json_output and not yes:
        raise typer.BadParameter("--json requires --yes for attachment removal.")
    if yes and not attachment_id:
        raise typer.BadParameter("--yes requires --attachment-id.")
    target = mail.MessageId(draft_id) if draft_id is not None else reference or ""
    info = drafts.get_draft_info(target, account_email=account)
    items = drafts.editable_attachments(info)
    if not json_output:
        typer.echo(render.display_text(f"Draft: {info.subject} ({info.account})"))
    if attachment_id is not None:
        selected = next((item for item in items if item.id == attachment_id), None)
        if selected is None:
            raise ValueError("Attachment ID not found in this draft.")
    else:
        if not items:
            typer.echo("This draft has no attachments.")
            return
        for number, item in enumerate(items, start=1):
            typer.echo(f"  {number}. {drafts.attachment_label(item)}")
        number = typer.prompt("Attachment number (0 cancels)", type=int, default=0)
        if number == 0:
            return
        if not 1 <= number <= len(items):
            raise typer.BadParameter("Choose a number from the attachment list.")
        selected = items[number - 1]

    if not yes and not typer.confirm(f"Remove {drafts.attachment_label(selected)} from this draft?", default=False):
        typer.echo("Removal cancelled.")
        return
    drafts.remove_attachment(info, selected)
    if json_output:
        console.print_json(json.dumps({
            "account": info.account, "id": info.id, "attachment_id": selected.id,
            "name": selected.name, "removed": True,
        }))
    else:
        typer.echo(f"Removed {drafts.attachment_label(selected)}.")


@app.command("send")
def send(
    reference: Optional[str] = typer.Argument(
        None,
        metavar="INDEX_RANGE_OR_ID",
        help="Draft number/range from last list or Graph draft ID.",
    ),
    draft_id: Optional[str] = typer.Option(None, "--id", help="Graph draft message ID."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Send without interactive confirmation."),
    account: Optional[str] = typer.Option(None, "--account", help="Mail account email address."),
) -> None:
    if bool(reference) == bool(draft_id):
        raise typer.BadParameter("Use either INDEX_OR_ID or --id.")

    if draft_id:
        infos = [drafts.get_draft_info(mail.MessageId(draft_id), account_email=account)]
        labels = [draft_id]
    else:
        items, resolved_account = mail.resolve_message_reference_items(
            reference or "",
            account_email=account,
        )
        infos = [drafts.get_draft_info(mail.MessageId(item.id), account_email=resolved_account) for item in items]
        labels = [f"#{item.index}" if item.index else item.id for item in items]

    if len(infos) == 1:
        console.print("[bold]Draft ready to send[/bold]")
        _print_draft_summary(infos[0])
    else:
        console.print(f"[bold]{len(infos)} drafts ready to send[/bold]")
        for label, info in zip(labels, infos):
            recipients = _recipient_summary(info)
            console.print(f"{label}: {recipients} | Subject: {info.subject}", markup=False)

    prompt = "Send this draft?" if len(infos) == 1 else f"Send {len(infos)} drafts?"
    if not yes and not Confirm.ask(prompt, default=False, console=console):
        console.print("Send cancelled.")
        raise typer.Exit()

    sent = []
    denied = []
    checked = False
    for info in infos:
        try:
            applied = drafts.send_draft(info.id, account_email=info.account)
            checked = checked or applied
        except policy.PolicyError as exc:
            denied.append(str(exc))
        except (MsmailError, OSError, ValueError) as exc:
            progress = ", ".join(sent) or "none"
            raise MsmailError("\n".join(denied + [
                f"Operation failed for {info.id}: {exc}. Completed IDs: {progress}. "
                "Remaining items were not attempted."
            ])) from exc
        else:
            sent.append(info.id)
    if denied:
        raise policy.PolicyError("\n".join([f"Sent: {item}" for item in sent] + denied))
    if checked and len(infos) > 1:
        for item in sent:
            console.print(f"Sent: {item}", markup=False)
    console.print(f"{len(infos)} draft(s) sent.")


@app.command("delete")
def delete(
    reference: Optional[str] = typer.Argument(
        None,
        metavar="INDEX_OR_ID",
        help="Draft number from last list or Graph draft ID.",
    ),
    draft_id: Optional[str] = typer.Option(None, "--id", help="Graph draft message ID."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Delete without interactive confirmation."),
    json_output: bool = typer.Option(False, "--json", help="Print JSON output."),
    account: Optional[str] = typer.Option(None, "--account", help="Mail account email address."),
) -> None:
    if bool(reference) == bool(draft_id):
        raise typer.BadParameter("Use either INDEX_OR_ID or --id.")
    if json_output and not yes:
        raise typer.BadParameter("--json requires --yes for delete.")

    info = drafts.get_draft_info(mail.MessageId(draft_id) if draft_id is not None else reference or "", account_email=account)

    if not json_output:
        console.print("[bold]Draft ready to delete[/bold]")
        _print_draft_summary(info)

    if not yes and not Confirm.ask("Delete this draft?", default=False, console=console):
        console.print("Delete cancelled.")
        raise typer.Exit()

    deleted = drafts.delete_draft(mail.MessageId(info.id), account_email=info.account)

    if json_output:
        console.print_json(json.dumps(asdict(deleted)))
        return

    console.print("Draft deleted.")
