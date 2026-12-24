"""Reconcile interrupted interactive draft writes within one editor session."""
from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import uuid4

from msmail.core import graph
from msmail.core.errors import MsmailError


_PROPERTY = "String {530cd98f-f27f-4efb-9506-b2e69f4eab73} Name msmailDraftAttempt"
Fingerprint = tuple[str, bytes]


class UncertainDraft(MsmailError):
    """No further writes are safe in this session."""


def fingerprint(name: str, data: bytes) -> Fingerprint:
    return name, sha256(data).digest()


@dataclass
class DraftUpload:
    account: str | None = None
    draft_id: str | None = None
    payload: dict | None = field(default=None, repr=False)
    uploaded: Counter[Fingerprint] = field(default_factory=Counter)
    revision: str | None = None
    original_ids: set[str] = field(default_factory=set)

    def post(self, token: str, content: dict | bytes) -> dict:
        # A lost response must never turn into a second POST. Match only a
        # unique per-attempt identifier, never a subject, time or recipient.
        attempt = uuid4().hex
        if isinstance(content, bytes):
            message_id = f"<{attempt}@msmail.invalid>"
            query = f"internetMessageId eq '{message_id}'"
            content = f"Message-ID: {message_id}\r\n".encode("ascii") + content
        else:
            query = f"singleValueExtendedProperties/Any(ep: ep/id eq '{_PROPERTY}' and ep/value eq '{attempt}')"
            self.payload = content
            content = {**content, "singleValueExtendedProperties": [{"id": _PROPERTY, "value": attempt}]}
        try:
            if isinstance(content, bytes):
                response = graph.post_mime_json("/me/messages", token, content)
            else:
                response = graph.post_json("/me/messages", token, body=content)
        except (graph.RequestRejected, ConnectionRefusedError):
            raise
        except (KeyboardInterrupt, EOFError) as exc:
            raise UncertainDraft("Creation interrupted. Check online drafts before trying again.") from exc
        except (graph.GraphError, OSError):
            response = None
        if not isinstance(response, dict) or not isinstance(response.get("id"), str) or not response["id"]:
            try:
                result = graph.get_json("/me/mailFolders/drafts/messages", token, params={
                    "$filter": query, "$select": "id,isDraft", "$top": "2",
                })
                matches = result["value"]
                if len(matches) != 1 or result.get("@odata.nextLink"):
                    raise ValueError
                response = matches[0]
                if response["isDraft"] is not True or not isinstance(response["id"], str) or not response["id"]:
                    raise ValueError
            except (graph.GraphError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                raise UncertainDraft(
                    "Draft creation could not be confirmed. Check online drafts before trying again."
                ) from exc
        self.draft_id = response["id"]
        return response

    def _check_revision(self, token: str, path: str) -> None:
        message = graph.get_json(path, token, params={"$select": "id,isDraft,changeKey"})
        revision = message.get("changeKey") if isinstance(message, dict) else None
        if not revision or message.get("isDraft") is not True or message.get("id") != self.draft_id:
            raise UncertainDraft(f"Cannot verify online draft {self.draft_id}. Review it before continuing.")
        if self.revision and revision != self.revision:
            raise UncertainDraft(f"Draft {self.draft_id} changed online. Review it before continuing.")
        self.revision = revision

    def _inspect(self, token: str) -> Counter[Fingerprint]:
        path = "/me/messages/" + graph.quote_path_segment(self.draft_id)
        try:
            self._check_revision(token, path)
            files = Counter()
            # Existing attachments are independent of new Attach: lines, even
            # when a new file has exactly the same name and contents.
            remaining = self.original_ids.copy()
            for item in graph.get_all_pages(path + "/attachments", token):
                if item.get("id") in remaining:
                    remaining.remove(item["id"])
                    continue
                if item["@odata.type"] != "#microsoft.graph.fileAttachment":
                    raise ValueError
                if isinstance(item.get("contentBytes"), str):
                    data = base64.b64decode(item["contentBytes"], validate=True)
                else:
                    file_id = graph.quote_path_segment(item["id"])
                    data = graph.get_bytes(f"{path}/attachments/{file_id}/$value", token)
                files[fingerprint(item["name"], data)] += 1
            if remaining:
                raise ValueError
            return files
        except (graph.GraphError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise UncertainDraft(f"Cannot verify online draft {self.draft_id}. Check its attachments.") from exc

    def attachment_failed(self, token: str, current: Fingerprint, exc: Exception) -> None:
        self.revision = None
        actual = self._inspect(token)
        if actual == self.uploaded + Counter([current]):
            return  # The attachment arrived even though the response did not.
        if actual != self.uploaded or not isinstance(exc, (graph.RequestRejected, ConnectionRefusedError)):
            raise UncertainDraft(
                f"Attachment status unclear for draft {self.draft_id}. Check it online before retrying."
            ) from exc
        raise MsmailError(f"Attachment upload failed for {current[0]}: {exc}") from exc

    def resume(self, token: str, payload: dict, requested: Counter[Fingerprint]) -> None:
        path = "/me/messages/" + graph.quote_path_segment(self.draft_id)
        if self.payload is None:
            # First edit. A failed read is safe to retry before any write.
            self._check_revision(token, path)
        elif self._inspect(token) != self.uploaded:
            raise UncertainDraft(f"Attachments changed online for draft {self.draft_id}. Review the draft.")
        if self.uploaded - requested:
            raise ValueError("Keep the already uploaded attachments unchanged or edit the online draft separately.")
        if payload != self.payload:
            try:
                graph.patch_json(path, token, body=payload)
            except (graph.RequestRejected, ConnectionRefusedError):
                raise
            except (graph.GraphError, OSError) as exc:
                self._inspect(token)
                raise UncertainDraft(f"Update of draft {self.draft_id} could not be confirmed. Check it online.") from exc
            self.payload = payload
