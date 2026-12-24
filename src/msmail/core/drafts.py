from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass, replace
from io import BytesIO
import mimetypes
from pathlib import Path
from typing import Any, Optional

from msmail.core import auth, compose, graph, render, signature, smime
from msmail.core import mail, policy, send_policy
from msmail.core.draft_upload import DraftUpload, fingerprint
from msmail.core.errors import MsmailError


MAX_SIMPLE_ATTACHMENT_BYTES = 3 * 1024 * 1024
MAX_UPLOAD_SESSION_ATTACHMENT_BYTES = 150 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class DraftResult:
    account: str
    id: str
    subject: str
    to: list[str]
    attachments: list[str]


@dataclass(frozen=True)
class SentMessageResult:
    account: str
    id: str
    subject: str
    to: list[str]
    attachments: list[str]
    sent: bool


@dataclass(frozen=True)
class DraftInfo:
    account: str
    id: str
    subject: str
    from_address: str
    to: list[str]
    cc: list[str]
    bcc: list[str]
    has_attachments: bool
    is_draft: bool


@dataclass(frozen=True)
class DraftEditResult:
    account: str
    id: str
    subject: str
    to: list[str]
    attachments: list[str]


@dataclass(frozen=True)
class ResponseDraftResult:
    account: str
    id: str
    subject: str
    to: list[str]
    source_id: str
    response_type: str


@dataclass(frozen=True)
class AttachmentFile:
    path: Path
    name: str
    size: int
    content_type: str
    snapshot: bytes | None = None

    def read(self) -> bytes:
        return self.snapshot if self.snapshot is not None else self.path.read_bytes()


def _recipient(address: str) -> dict[str, Any]:
    return {"emailAddress": {"address": address}}


def _addresses(recipients: list[dict[str, Any]]) -> list[str]:
    addresses = []
    for recipient in recipients or []:
        address = (recipient.get("emailAddress") or {}).get("address")
        if address:
            addresses.append(address)
    return addresses


def _created_draft_id(response: dict[str, Any]) -> str:
    draft_id = response.get("id")
    if not isinstance(draft_id, str) or not draft_id:
        raise graph.GraphError("Graph returned no usable draft ID; draft creation could not be confirmed.")
    return draft_id


def _email_address(value: dict[str, Any] | None) -> str:
    return ((value or {}).get("emailAddress") or {}).get("address") or ""


def _reject_unsupported(draft: compose.ComposeDraft) -> None:
    if draft.sign or draft.encrypt:
        raise ValueError("Drafts created with --sign or --encrypt are MIME drafts and cannot be edited; create a new signed/encrypted draft instead.")


def _editable_body(body: dict[str, Any]) -> tuple[str, str]:
    """Return the body to put in the compose template and its content type.

    An HTML draft is handed over as raw HTML rather than as converted text, so
    that editing and saving it round-trips without losing markup and without
    silently turning the draft into a plain text message.
    """
    content = body.get("content") or ""
    if (body.get("contentType") or "").lower() == "html":
        return content, "HTML"
    return render.unwrap_safelinks_in_text(content), "Text"


def _draft_payload(draft: compose.ComposeDraft) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "subject": draft.subject,
        "body": {
            "contentType": draft.body_content_type,
            "content": draft.body,
        },
        "toRecipients": [_recipient(address) for address in draft.to],
        "ccRecipients": [_recipient(address) for address in draft.cc],
        "bccRecipients": [_recipient(address) for address in draft.bcc],
    }
    return payload


def _response_payload(response: compose.ResponseDraft) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    message: dict[str, Any] = {}
    if response.body_content_type.lower() == "html":
        message["body"] = {"contentType": "HTML", "content": response.body}
    else:
        payload["comment"] = response.body
    if response.to:
        message["toRecipients"] = [_recipient(address) for address in response.to]
    if response.cc:
        message["ccRecipients"] = [_recipient(address) for address in response.cc]
    if response.bcc:
        message["bccRecipients"] = [_recipient(address) for address in response.bcc]
    if message:
        payload["message"] = message
    return payload


def _prepare_body(
    body: str,
    *,
    account_email: str,
    content_type: str,
    include_signature: bool,
) -> str:
    if content_type.lower() == "html":
        body = signature.format_html_body(body)
    return signature.append_signature(
        body,
        account_email=account_email,
        content_type=content_type,
        enabled=include_signature,
    )


def _attachment_file(path_value: str) -> AttachmentFile:
    path = Path(path_value).expanduser()
    if not path.exists():
        raise ValueError(f"Attachment not found: {path_value}")
    if not path.is_file():
        raise ValueError(f"Attachment is not a file: {path_value}")

    size = path.stat().st_size
    if size > MAX_UPLOAD_SESSION_ATTACHMENT_BYTES:
        limit_mb = MAX_UPLOAD_SESSION_ATTACHMENT_BYTES // (1024 * 1024)
        raise ValueError(
            f"Attachment is too large: {path_value} "
            f"({size} bytes, limit {limit_mb} MB)."
        )

    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return AttachmentFile(
        path=path,
        name=path.name,
        size=size,
        content_type=content_type,
    )


def _attachment_mime_parts(attachments: list[AttachmentFile]) -> list[tuple[str, str, bytes]]:
    return [
        (attachment.name, attachment.content_type, attachment.read())
        for attachment in attachments
    ]


def _simple_attachment_payload(attachment: AttachmentFile) -> dict[str, Any]:
    content = base64.b64encode(attachment.read()).decode("ascii")
    return {
        "@odata.type": "#microsoft.graph.fileAttachment",
        "name": attachment.name,
        "contentType": attachment.content_type,
        "contentBytes": content,
    }


def _attachment_files(draft: compose.ComposeDraft) -> list[AttachmentFile]:
    return [_attachment_file(attachment) for attachment in draft.attachments]


def _before_upload(
    account: str, operation: str, draft: compose.ComposeDraft | compose.ResponseDraft,
    attachments: list[AttachmentFile],
) -> list[AttachmentFile]:
    try:
        entries = policy.rules("pre-upload", account)
        if not entries:
            return attachments
        # The upload uses immutable bytes, never a path that a checker or
        # another process could replace after approval.
        snapshots = []
        files = []
        for attachment in attachments:
            with attachment.path.open("rb") as source:
                content = source.read(attachment.size + 1)
            if len(content) != attachment.size:
                raise policy.PolicyError("Attachment changed before inspection.")
            snapshots.append(replace(attachment, snapshot=content))
            files.append(policy.File(attachment.name, attachment.content_type, content))
        full = isinstance(draft, compose.ComposeDraft)
        data = {
            "sender": account,
            "recipients": {"to": draft.to, "cc": draft.cc, "bcc": draft.bcc},
            "subject": draft.subject if full else None,
            "bodies": [{"content": draft.body, "content_type": draft.body_content_type.lower()}],
            "encrypted": draft.encrypt if full else False,
            "signed": draft.sign if full else False,
        }
        if operation in ("reply", "reply-all"):
            # Graph resolves addresses from the original message at creation.
            data["recipients"] = None
        policy.check(entries, account, operation, data, files, context_complete=operation == "create")
        for attachment in snapshots:
            with attachment.path.open("rb") as source:
                current = source.read(attachment.size + 1)
            if current != attachment.snapshot:
                raise policy.PolicyError("Attachment changed during inspection. Retry the operation.")
        return snapshots
    except policy.WarningDeclined:
        raise
    except (OSError, policy.PolicyError) as exc:
        raise policy.PolicyError(f"Not uploaded (pre-upload): {exc}") from exc


def _create_upload_session(
    draft_id: str,
    attachment: AttachmentFile,
    access_token: str,
) -> str:
    draft_path_id = graph.quote_path_segment(draft_id)
    response = graph.post_json(
        f"/me/messages/{draft_path_id}/attachments/createUploadSession",
        access_token,
        body={
            "AttachmentItem": {
                "attachmentType": "file",
                "name": attachment.name,
                "size": attachment.size,
                "contentType": attachment.content_type,
            }
        },
    )
    upload_url = response.get("uploadUrl")
    if not isinstance(upload_url, str) or not upload_url:
        raise graph.GraphError("Graph did not return an attachment upload URL.")
    return upload_url


def _upload_large_attachment(
    draft_id: str,
    attachment: AttachmentFile,
    access_token: str,
) -> None:
    # Until the last chunk is attempted, an interrupted session cannot have
    # published the attachment. A later manual retry can start a fresh session.
    final_chunk = False
    try:
        upload_url = _create_upload_session(draft_id, attachment, access_token)
        stream = BytesIO(attachment.snapshot) if attachment.snapshot is not None else attachment.path.open("rb")
        with stream as handle:
            offset = 0
            while True:
                chunk = handle.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                final_chunk = end + 1 == attachment.size
                graph.put_bytes(
                    upload_url,
                    chunk,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{attachment.size}",
                    },
                )
                offset = end + 1
    except graph.GraphError as exc:
        if final_chunk:
            raise
        raise graph.RequestRejected(str(exc)) from exc


def _upload_attachments(
    draft_id: str,
    attachments: list[AttachmentFile],
    access_token: str,
) -> list[str]:
    uploaded = []
    draft_path_id = graph.quote_path_segment(draft_id)
    for attachment in attachments:
        if attachment.size <= MAX_SIMPLE_ATTACHMENT_BYTES:
            graph.post_json(
                f"/me/messages/{draft_path_id}/attachments",
                access_token,
                body=_simple_attachment_payload(attachment),
            )
        else:
            _upload_large_attachment(draft_id, attachment, access_token)
        uploaded.append(attachment.name)
    return uploaded


def _post_smime_draft(
    draft: compose.ComposeDraft,
    *,
    account_email: str,
    access_token: str,
    attachments: list[AttachmentFile],
    progress: DraftUpload | None = None,
) -> DraftResult:
    mime_entity = smime.build_mime_entity(
        body=draft.body,
        content_type=draft.body_content_type,
        attachments=_attachment_mime_parts(attachments),
    )

    # sign_mime/encrypt_mime leave the outgoing cleartext (unsigned.eml,
    # clear.eml) in a working directory; discard it once the bytes are read.
    working_dirs: list[Path] = []
    try:
        if draft.sign:
            _unsigned_path, signed_path = smime.sign_mime(
                mime_entity,
                account_email=account_email,
            )
            working_dirs.append(Path(signed_path).parent)
            mime_entity = Path(signed_path).read_bytes()

        if draft.encrypt:
            recipients = draft.to + draft.cc
            _clear_path, encrypted_path = smime.encrypt_mime(
                mime_entity,
                recipients=recipients,
                account_email=account_email,
            )
            working_dirs.append(Path(encrypted_path).parent)
            mime_entity = Path(encrypted_path).read_bytes()
    finally:
        for working_dir in working_dirs:
            smime.discard_working_dir(working_dir)

    mime_message = smime.wrap_mime_entity(
        sender=account_email,
        to=draft.to,
        cc=draft.cc,
        bcc=draft.bcc,
        subject=draft.subject,
        entity=mime_entity,
    )
    if progress is None:
        response = graph.post_mime_json("/me/messages", access_token, mime_message)
    else:
        response = progress.post(access_token, mime_message)
    return DraftResult(
        account=account_email,
        id=_created_draft_id(response),
        subject=response.get("subject") or draft.subject,
        to=draft.to,
        attachments=[attachment.name for attachment in attachments],
    )


def _check_encrypted_recipients(encrypt: bool, bcc: list[str]) -> None:
    if encrypt and bcc:
        raise ValueError(
            "Cannot encrypt a message with Bcc recipients. S/MIME recipient identifiers "
            "can reveal their identities. Send a separate encrypted message to each blind recipient."
        )


def _save_interactive(
    progress: DraftUpload, token: str, draft: compose.ComposeDraft, attachments: list[AttachmentFile],
) -> DraftResult:
    payload = _draft_payload(draft)
    # Bind each fingerprint to the exact bytes used by both upload transports.
    pending = []
    for attachment in attachments:
        data = attachment.read()
        if len(data) != attachment.size:
            raise ValueError(f"Attachment changed: {attachment.name}")
        pending.append((fingerprint(attachment.name, data), replace(attachment, snapshot=data)))
    if progress.draft_id is None:
        progress.post(token, payload)
    else:
        progress.resume(token, payload, Counter(key for key, _ in pending))

    completed = progress.uploaded.copy()
    for key, attachment in pending:
        if completed[key]:
            completed[key] -= 1
            continue
        try:
            _upload_attachments(progress.draft_id, [attachment], token)
        except (OSError, graph.GraphError) as exc:
            progress.attachment_failed(token, key, exc)
        progress.uploaded[key] += 1

    return DraftResult(
        account=progress.account, id=progress.draft_id, subject=draft.subject,
        to=draft.to, attachments=[item.name for item in attachments],
    )


def create_draft(
    draft: compose.ComposeDraft,
    account_email: Optional[str] = None,
    include_signature: bool = True,
    *,
    progress: DraftUpload | None = None,
) -> DraftResult:
    _check_encrypted_recipients(draft.encrypt, draft.bcc)
    if progress and progress.draft_id and (draft.sign or draft.encrypt):
        raise ValueError("An existing plain draft cannot be converted to S/MIME. Review it online.")
    attachments = _attachment_files(draft)
    if progress and progress.account:
        account_email = progress.account
    access_token, account = auth.get_access_token(account_email)
    if progress:
        if progress.account and account.email.casefold() != progress.account.strip().casefold():
            raise ValueError("The mailbox changed during editing. Restore the original account.")
        progress.account = account.email
    draft = replace(
        draft,
        body=_prepare_body(
            draft.body,
            account_email=account.email,
            content_type=draft.body_content_type,
            include_signature=include_signature,
        ),
    )

    attachments = _before_upload(account.email, "create", draft, attachments)
    if draft.sign or draft.encrypt:
        return _post_smime_draft(
            draft,
            account_email=account.email,
            access_token=access_token,
            attachments=attachments,
            progress=progress,
        )
    if progress:
        return _save_interactive(progress, access_token, draft, attachments)

    response = graph.post_json("/me/messages", access_token, body=_draft_payload(draft))
    draft_id = _created_draft_id(response)
    try:
        uploaded = _upload_attachments(draft_id, attachments, access_token)
    except (OSError, graph.GraphError) as exc:
        raise graph.GraphError(
            f"Draft {draft_id} was created, but attachment upload failed: {exc}"
        ) from exc
    return DraftResult(
        account=account.email,
        id=draft_id,
        subject=response.get("subject") or draft.subject,
        to=draft.to,
        attachments=uploaded,
    )


def _draft_info(message: dict[str, Any], message_id: str, account_email: str) -> DraftInfo:
    return DraftInfo(
        account=account_email,
        id=message.get("id") or message_id,
        subject=message.get("subject") or "",
        from_address=_email_address(message.get("from")) or _email_address(message.get("sender")) or account_email,
        to=_addresses(message.get("toRecipients") or []),
        cc=_addresses(message.get("ccRecipients") or []),
        bcc=_addresses(message.get("bccRecipients") or []),
        has_attachments=bool(message.get("hasAttachments")),
        is_draft=bool(message.get("isDraft")),
    )


def get_draft_info(reference: str, account_email: Optional[str] = None) -> DraftInfo:
    message_id, resolved_account = mail.resolve_message_reference(reference, account_email)
    access_token, account = auth.get_access_token(resolved_account)
    message_path_id = graph.quote_path_segment(message_id)
    message = graph.get_json(
        f"/me/messages/{message_path_id}",
        access_token,
        params={
            "$select": "id,subject,from,sender,toRecipients,ccRecipients,bccRecipients,hasAttachments,isDraft"
        },
    )
    info = _draft_info(message, message_id, account.email)
    if not info.is_draft:
        raise ValueError("The selected message is not a draft.")
    return info


def editable_attachments(info: DraftInfo) -> list[mail.AttachmentInfo]:
    # Graph's hasAttachments flag excludes drafts with only inline images.
    attachments = mail.list_attachments(info.id, account_email=info.account, metadata_only=True)
    if any(item.is_smime_signature or item.is_smime_encrypted for item in attachments):
        raise ValueError("S/MIME drafts cannot be edited. Create a new signed or encrypted draft instead.")
    return attachments


def attachment_label(item: mail.AttachmentInfo) -> str:
    # Each remote name must occupy exactly one comment line in the template.
    name = "".join(char if char.isprintable() else " " for char in render.display_text(item.name))
    size = f"{item.size} bytes"
    if item.size >= 1024 * 1024:
        size = f"{item.size / (1024 * 1024):.1f} MiB"
    elif item.size >= 1024:
        size = f"{item.size / 1024:.1f} KiB"
    inline = ", inline" if item.is_inline else ""
    return f"{name} ({size}{inline})"


def remove_attachment(info: DraftInfo, selected: mail.AttachmentInfo) -> None:
    # The displayed position may have changed while waiting for confirmation.
    current = get_draft_info(mail.MessageId(info.id), account_email=info.account)
    if current.id != info.id or current.account != info.account or not selected.id:
        raise ValueError("Cannot confirm the selected draft or attachment.")
    if selected not in editable_attachments(current):
        raise ValueError("The attachment changed or disappeared. Review the current list and try again.")
    token, account = auth.get_access_token(current.account)
    if account.email != current.account:
        raise ValueError("The active mailbox changed.")
    message_id = graph.quote_path_segment(current.id)
    attachment_id = graph.quote_path_segment(selected.id)
    graph.delete_empty(f"/me/messages/{message_id}/attachments/{attachment_id}", token)


def compose_template_for_draft(
    reference: str,
    account_email: Optional[str] = None,
    *,
    progress: DraftUpload | None = None,
) -> tuple[str, DraftInfo, str]:
    """Return the compose template, the draft metadata and the body content type.

    The content type has to travel with the template: saving the edit without
    it would rewrite an HTML draft as a plain text message.
    """
    message_id, resolved_account = mail.resolve_message_reference(reference, account_email)
    access_token, account = auth.get_access_token(resolved_account)
    message_path_id = graph.quote_path_segment(message_id)
    message = graph.get_json(
        f"/me/messages/{message_path_id}",
        access_token,
        params={
            "$select": "id,subject,from,sender,toRecipients,ccRecipients,bccRecipients,body,hasAttachments,isDraft,changeKey"
        },
    )
    info = _draft_info(message, message_id, account.email)
    if not info.is_draft:
        raise ValueError("Refusing to edit: selected message is not a draft.")
    attachments = editable_attachments(info)
    if progress is not None:
        progress.draft_id = info.id
        progress.account = info.account
        progress.revision = message.get("changeKey")
        progress.original_ids = {item.id for item in attachments if item.id}
    body, body_content_type = _editable_body(message.get("body") or {})
    template = compose.compose_template(
        to=", ".join(info.to),
        cc=", ".join(info.cc),
        bcc=", ".join(info.bcc),
        subject=info.subject,
        online_attachments=[attachment_label(item) for item in attachments],
        body=body,
    )
    return template, info, body_content_type


def update_draft(
    draft_id: str,
    draft: compose.ComposeDraft,
    account_email: Optional[str] = None,
    include_signature: bool = True,
    *,
    progress: DraftUpload | None = None,
) -> DraftEditResult:
    _reject_unsupported(draft)
    attachments = _attachment_files(draft)
    access_token, account = auth.get_access_token(account_email)
    draft = replace(
        draft,
        body=_prepare_body(
            draft.body,
            account_email=account.email,
            content_type=draft.body_content_type,
            include_signature=include_signature,
        ),
    )
    if progress and (not draft_id or progress.draft_id != draft_id or progress.account != account.email):
        raise ValueError("The mailbox or draft changed during editing.")
    attachments = _before_upload(account.email, "edit", draft, attachments)
    if progress:
        saved = _save_interactive(progress, access_token, draft, attachments)
        return DraftEditResult(saved.account, saved.id, saved.subject, saved.to, saved.attachments)
    draft_path_id = graph.quote_path_segment(draft_id)
    graph.patch_json(
        f"/me/messages/{draft_path_id}",
        access_token,
        body=_draft_payload(draft),
    )
    uploaded = _upload_attachments(draft_id, attachments, access_token)
    return DraftEditResult(
        account=account.email,
        id=draft_id,
        subject=draft.subject,
        to=draft.to,
        attachments=uploaded,
    )


def delete_draft(reference: str, account_email: Optional[str] = None) -> DraftInfo:
    info = get_draft_info(reference, account_email=account_email)
    access_token, _account = auth.get_access_token(info.account)
    draft_path_id = graph.quote_path_segment(info.id)
    graph.delete_empty(f"/me/messages/{draft_path_id}", access_token)
    return info


def send_draft(draft_id: str, account_email: Optional[str] = None) -> bool:
    """Send the draft and report whether pre-send rules applied."""
    access_token, account = auth.get_access_token(account_email)
    path = f"/me/messages/{graph.quote_path_segment(draft_id)}"

    def approve() -> None:
        try:
            send_policy.approve(entries, path, account.email, access_token)
        except (graph.GraphError, OSError, ValueError, TypeError, AttributeError) as exc:
            raise policy.PolicyError("ERROR: cannot check the current draft.") from exc

    try:
        entries = policy.rules("pre-send", account.email)
        if entries:
            approve()
            graph.post_empty(f"{path}/send", access_token, before_retry=approve)
        else:
            graph.post_empty(f"{path}/send", access_token)
    except policy.PolicyError as exc:
        raise policy.PolicyError(f"Draft {draft_id} retained, not sent (pre-send): {exc}") from exc
    return bool(entries)


def create_and_send(
    draft: compose.ComposeDraft,
    account_email: Optional[str] = None,
    include_signature: bool = True,
) -> SentMessageResult:
    created = create_draft(
        draft,
        account_email=account_email,
        include_signature=include_signature,
    )
    if not created.id:
        raise MsmailError("Graph created no usable draft ID; message was not sent.")
    try:
        send_draft(created.id, account_email=created.account)
    except policy.PolicyError:
        raise
    except MsmailError as exc:
        raise MsmailError(
            f"Draft {created.id} was created but could not be sent: {exc}"
        ) from exc
    return SentMessageResult(
        account=created.account,
        id=created.id,
        subject=created.subject,
        to=created.to,
        attachments=created.attachments,
        sent=True,
    )


def create_reply_draft(
    reference: str,
    response: compose.ResponseDraft,
    *,
    reply_all: bool = False,
    sign: bool = False,
    encrypt: bool = False,
    account_email: Optional[str] = None,
    include_signature: bool = True,
) -> ResponseDraftResult:
    _check_encrypted_recipients(encrypt, response.bcc)
    message_id, resolved_account = mail.resolve_message_reference(reference, account_email)
    access_token, account = auth.get_access_token(resolved_account)
    if sign or encrypt:
        source = mail.get_message(message_id, account_email=account.email)
        to = response.to or [source.from_address]
        cc = response.cc
        if reply_all:
            own = account.email.lower()
            existing = {address.lower() for address in to}
            cc = list(response.cc)
            for address in source.to_addresses + source.cc_addresses:
                normalized = address.lower()
                if normalized != own and normalized not in existing:
                    cc.append(address)
                    existing.add(normalized)
        draft_result = create_draft(
            compose.ComposeDraft(
                to=to,
                cc=cc,
                bcc=response.bcc,
                subject=source.subject if source.subject.lower().startswith("re:") else f"Re: {source.subject}",
                body=response.body,
                body_content_type=response.body_content_type,
                attachments=[],
                sign=sign,
                encrypt=encrypt,
            ),
            account_email=account.email,
            include_signature=include_signature,
        )
        return ResponseDraftResult(
            account=account.email,
            id=draft_result.id,
            subject=draft_result.subject,
            to=draft_result.to,
            source_id=message_id,
            response_type="reply-all" if reply_all else "reply",
        )

    response = replace(
        response,
        body=_prepare_body(
            response.body,
            account_email=account.email,
            content_type=response.body_content_type,
            include_signature=include_signature,
        ),
    )
    message_path_id = graph.quote_path_segment(message_id)
    _before_upload(account.email, "reply-all" if reply_all else "reply", response, [])
    action = "createReplyAll" if reply_all else "createReply"
    draft = graph.post_json(
        f"/me/messages/{message_path_id}/{action}",
        access_token,
        body=_response_payload(response),
    )
    return ResponseDraftResult(
        account=account.email,
        id=_created_draft_id(draft),
        subject=draft.get("subject") or "",
        to=_addresses(draft.get("toRecipients") or []),
        source_id=message_id,
        response_type="reply-all" if reply_all else "reply",
    )


def create_forward_draft(
    reference: str,
    response: compose.ResponseDraft,
    *,
    sign: bool = False,
    encrypt: bool = False,
    account_email: Optional[str] = None,
    include_signature: bool = True,
) -> ResponseDraftResult:
    if not response.to:
        raise ValueError("Forward draft needs at least one To recipient.")
    _check_encrypted_recipients(encrypt, response.bcc)
    message_id, resolved_account = mail.resolve_message_reference(reference, account_email)
    access_token, account = auth.get_access_token(resolved_account)
    if sign or encrypt:
        source = mail.get_message(message_id, account_email=account.email)
        subject = source.subject if source.subject.lower().startswith("fwd:") else f"Fwd: {source.subject}"
        draft_result = create_draft(
            compose.ComposeDraft(
                to=response.to,
                cc=response.cc,
                bcc=response.bcc,
                subject=subject,
                body=response.body,
                body_content_type=response.body_content_type,
                attachments=[],
                sign=sign,
                encrypt=encrypt,
            ),
            account_email=account.email,
            include_signature=include_signature,
        )
        return ResponseDraftResult(
            account=account.email,
            id=draft_result.id,
            subject=draft_result.subject,
            to=draft_result.to,
            source_id=message_id,
            response_type="forward",
        )

    response = replace(
        response,
        body=_prepare_body(
            response.body,
            account_email=account.email,
            content_type=response.body_content_type,
            include_signature=include_signature,
        ),
    )
    message_path_id = graph.quote_path_segment(message_id)
    _before_upload(account.email, "forward", response, [])
    draft = graph.post_json(
        f"/me/messages/{message_path_id}/createForward",
        access_token,
        body=_response_payload(response),
    )
    return ResponseDraftResult(
        account=account.email,
        id=_created_draft_id(draft),
        subject=draft.get("subject") or "",
        to=_addresses(draft.get("toRecipients") or []) or response.to,
        source_id=message_id,
        response_type="forward",
    )
