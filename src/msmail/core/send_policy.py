"""Re-read and approve a specific revision of a server-side draft."""
from __future__ import annotations

from email.errors import MessageError
from email.message import Message
from email.parser import BytesHeaderParser
import os
import subprocess

from msmail.core import eml, graph, mime, policy


def _enveloped(message: Message) -> bool:
    # Let OpenSSL derive the content type from the CMS object, independently
    # of the untrusted MIME header or attachment name.
    result = subprocess.run(
        ["openssl", "cms", "-cmsout", "-inform", "DER", "-outform", "SMIME"],
        input=message.get_payload(decode=True) or b"", capture_output=True, timeout=30,
    )
    if result.returncode:
        return False
    headers = BytesHeaderParser().parsebytes(result.stdout[:1024])
    return headers.get_param("smime-type") == "enveloped-data"


def _content(raw: bytes, fields: set[str], has_attachments: bool) -> tuple[dict, list[policy.File] | None]:
    message = eml.parse(raw)
    if len(message.get_all("Content-Type", [])) > 1:
        return {}, None

    signed, encrypted = mime.smime_flags(message)
    if encrypted:
        return ({"encrypted": True} if _enveloped(message) else {}), None
    data = {"encrypted": False}
    if signed:
        if "signed" in fields:
            result = subprocess.run(
                ["openssl", "smime", "-verify", "-noverify", "-out", os.devnull],
                input=raw, capture_output=True, timeout=30,
            )
            if result.returncode == 0:
                data["signed"] = True
        if message.get_content_type() != "multipart/signed":
            return data, None
        parts = message.get_payload()
        if not isinstance(parts, list) or len(parts) != 2 or parts[1].get_content_type() not in (
            "application/pkcs7-signature", "application/x-pkcs7-signature",
        ):
            return {}, None
        message = parts[0]
    else:
        data["signed"] = False

    if "body" in fields:
        data["bodies"] = [
            {"content": body, "content_type": kind}
            for body, kind in mime.body_variants(message)
        ]
    if not fields.intersection({"attachments", "files"}):
        return data, None
    return data, _files(message, has_attachments and not signed)


def _files(message: Message, expected: bool) -> list[policy.File] | None:
    files = []
    for part in message.walk():
        if part.get_content_maintype() == "message":
            return None
        if part.is_multipart():
            if part.get_filename() or part.get_content_disposition() == "attachment":
                return None
            continue
        if part.get_filename() or part.get_content_disposition() or part.get_content_maintype() != "text":
            content = part.get_payload(decode=True)
            if content is None:
                return None
            files.append(policy.File(part.get_filename() or "", part.get_content_type(), content))
    if expected and not files:
        return None
    return files


def _recipients(message: dict) -> dict | None:
    result = {}
    for key in ("to", "cc", "bcc"):
        entries = message.get(key + "Recipients")
        if not isinstance(entries, list):
            return None
        addresses = []
        for entry in entries:
            address = (entry.get("emailAddress") or {}).get("address")
            if not isinstance(address, str) or not address.strip():
                return None
            addresses.append(address)
        result[key] = addresses
    return result


def _revision(path: str, token: str) -> dict:
    message = graph.get_json(path, token, params={
        "$select": "id,changeKey,isDraft,from,sender,subject,toRecipients,ccRecipients,bccRecipients,hasAttachments",
    })
    key = message.get("changeKey")
    if message.get("isDraft") is not True or not isinstance(key, str) or not key:
        raise policy.PolicyError("ERROR: cannot establish the current draft revision.")
    return message


def approve(entries: list[policy.Rule], path: str, account: str, token: str) -> None:
    fields = {field for rule in entries for field in rule.fields}
    for _ in range(2):
        message = _revision(path, token)
        data = {
            "sender": (message.get("from") or message.get("sender") or {}).get("emailAddress", {}).get("address"),
            "subject": message.get("subject"),
            "recipients": _recipients(message),
        }
        files = None
        if fields.intersection({"body", "attachments", "files", "encrypted", "signed"}):
            try:
                raw = graph.get_bytes(path + "/$value", token, accept="message/rfc822")
                content, files = _content(raw, fields, message.get("hasAttachments", True))
                data.update(content)
            except (graph.GraphError, OSError, subprocess.SubprocessError, MessageError,
                    ValueError, RecursionError, IndexError, TypeError):
                # Requested but unavailable fields can never satisfy a required check.
                pass
        policy.check(entries, account, "send", data, files, prompt_label=path.rsplit("/", 1)[-1])
        if _revision(path, token) == message:
            return
    raise policy.PolicyError("ERROR: draft changed repeatedly during approval. Review it again.")
