from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import json
import logging
from pathlib import Path
import os
import subprocess
import tempfile
from typing import Iterator


SEPARATOR = "---"


class EditorExit(ValueError):
    """A nonzero editor status may signal cancellation or an error."""


class ComposeCancelled(Exception):
    pass


@dataclass(frozen=True)
class ComposeDraft:
    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str
    body: str
    body_content_type: str
    attachments: list[str]
    sign: bool
    encrypt: bool
    recovery_file: Path | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ResponseDraft:
    to: list[str]
    cc: list[str]
    bcc: list[str]
    body: str
    body_content_type: str
    recovery_file: Path | None = field(default=None, repr=False, compare=False)


@contextmanager
def pending_edit(draft: ComposeDraft | ResponseDraft) -> Iterator[None]:
    """Retain editor input until the server operation has succeeded."""
    path = draft.recovery_file
    try:
        yield
    except BaseException:
        if path is not None:
            logging.getLogger(__name__).warning("Compose file kept at %s", path)
        raise
    else:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logging.getLogger(__name__).warning(
                    "Draft saved, but compose file could not be removed: %s (%s)", path, exc,
                )


def parse_addresses(value: str) -> list[str]:
    parts = value.replace(";", ",").split(",")
    return [part.strip() for part in parts if part.strip()]


def parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_attachments(value: str) -> list[str]:
    if value.lstrip().startswith("["):
        try:
            paths = json.loads(value)
        except ValueError as exc:
            raise ValueError("Attach: must contain a valid JSON array of file paths.") from exc
        if not isinstance(paths, list) or any(not isinstance(path, str) or not path for path in paths):
            raise ValueError("Attach: must contain a JSON array of non-empty file paths.")
        return paths
    # Continue accepting hand-written legacy comma/semicolon-separated lists.
    return parse_addresses(value)


def parse_compose_text(content: str, *, html: bool = False) -> ComposeDraft:
    header_part, body = _split_compose_parts(content, require_separator=True)
    headers = _parse_headers(header_part)

    attachments = []
    for value in headers.get("attach", []) + headers.get("attachments", []):
        attachments.extend(_parse_attachments(value))

    draft = ComposeDraft(
        to=parse_addresses(",".join(headers.get("to", []))),
        cc=parse_addresses(",".join(headers.get("cc", []))),
        bcc=parse_addresses(",".join(headers.get("bcc", []))),
        subject=" ".join(headers.get("subject", [])).strip(),
        body=body,
        body_content_type="HTML" if html else "Text",
        attachments=attachments,
        sign=parse_bool((headers.get("sign", ["no"])[-1])),
        encrypt=parse_bool((headers.get("encrypt", ["no"])[-1])),
    )

    if not draft.to:
        raise ValueError("Compose draft needs at least one To recipient.")
    if not draft.subject:
        raise ValueError("Compose draft needs a Subject.")
    if not draft.body.strip():
        raise ValueError("Compose draft body is empty.")

    return draft


def read_compose_file(path: str, *, html: bool = False) -> ComposeDraft:
    return parse_compose_text(Path(path).read_text(encoding="utf-8"), html=html)


def _split_compose_parts(content: str, *, require_separator: bool = False) -> tuple[str, str]:
    """Split a compose text into its header block and its body.

    A compose file must announce the body with a '---' separator; a reply or
    forward may be body-only, in which case everything is body.
    """
    if not content.strip():
        raise ValueError("Compose content is empty.")

    if f"\n{SEPARATOR}" in content:
        header_part, body_part = content.split(f"\n{SEPARATOR}", 1)
    elif content.startswith(f"{SEPARATOR}\n"):
        header_part, body_part = "", content[len(SEPARATOR) + 1 :]
    elif require_separator:
        raise ValueError("Compose file must contain a '---' separator before the body.")
    else:
        return "", content

    return header_part, body_part.lstrip("\r\n")


def _parse_headers(header_part: str) -> dict[str, list[str]]:
    headers: dict[str, list[str]] = {}
    for raw_line in header_part.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            raise ValueError(f"Invalid compose header: {raw_line}")
        key, value = line.split(":", 1)
        headers.setdefault(key.strip().lower(), []).append(value.strip())
    return headers


def parse_response_text(
    content: str,
    *,
    require_to: bool = False,
    html: bool = False,
) -> ResponseDraft:
    header_part, body = _split_compose_parts(content)
    headers = _parse_headers(header_part)
    draft = ResponseDraft(
        to=parse_addresses(",".join(headers.get("to", []))),
        cc=parse_addresses(",".join(headers.get("cc", []))),
        bcc=parse_addresses(",".join(headers.get("bcc", []))),
        body=body,
        body_content_type="HTML" if html else "Text",
    )
    if require_to and not draft.to:
        raise ValueError("Forward draft needs at least one To recipient.")
    if not draft.body.strip():
        raise ValueError("Response body is empty.")
    return draft


def read_response_file(
    path: str,
    *,
    require_to: bool = False,
    html: bool = False,
) -> ResponseDraft:
    return parse_response_text(
        Path(path).read_text(encoding="utf-8"),
        require_to=require_to,
        html=html,
    )


def compose_template(
    *,
    to: str = "",
    cc: str = "",
    bcc: str = "",
    subject: str = "",
    attach: str = "",
    attachments: list[str] | None = None,
    online_attachments: list[str] | None = None,
    body: str = "",
    sign: bool = False,
    encrypt: bool = False,
) -> str:
    paths = attachments if attachments is not None else ([attach] if attach else [])
    attachment_header = json.dumps(paths, ensure_ascii=False) if paths else ""
    comments = []
    if online_attachments:
        comments.append("# Already attached online (use msmail draft remove-attachment to remove):")
        comments.extend(f"# {number}. {label}" for number, label in enumerate(online_attachments, start=1))
    return "\n".join(
        [
            f"To: {to}",
            f"Cc: {cc}",
            f"Bcc: {bcc}",
            f"Subject: {subject}",
            f"Attach: {attachment_header}",
            *comments,
            "Sign: yes" if sign else "Sign: no",
            "Encrypt: yes" if encrypt else "Encrypt: no",
            "",
            SEPARATOR,
            body,
        ]
    )


def response_template(
    *,
    to: str = "",
    cc: str = "",
    bcc: str = "",
    body: str = "",
    include_recipients: bool = False,
) -> str:
    lines = []
    if include_recipients:
        lines.extend(
            [
                f"To: {to}",
                f"Cc: {cc}",
                f"Bcc: {bcc}",
                "",
                SEPARATOR,
            ]
        )
    return "\n".join(lines + [body])


def editor_command() -> list[str]:
    editor = os.environ.get("EDITOR") or "nvim"
    return editor.split()


def run_editor(path: Path, *, private: bool = False) -> str:
    command = editor_command()
    if not command:
        raise ValueError("Set EDITOR to an editor command.")
    if private and Path(command[0]).name in {"vim", "nvim", "vi"}:
        command += ["-n", "-i", "NONE", "-c", "set nobackup nowritebackup noundofile noswapfile"]
    try:
        result = subprocess.run(command + [str(path)], check=False)
    except FileNotFoundError as exc:
        raise ValueError(f"Editor not found: {command[0]}") from exc
    finally:
        if private and path.is_file() and not path.is_symlink():
            path.chmod(0o600)
    if result.returncode != 0:
        raise EditorExit(f"Editor exited with status {result.returncode}.")
    if private and (path.is_symlink() or not path.is_file()):
        raise ValueError("The editor did not leave a regular compose file.")
    return path.read_text(encoding="utf-8")


@contextmanager
def draft_buffer(template: str) -> Iterator[Path]:
    # The directory also protects the buffer when an editor replaces the file.
    directory = Path(tempfile.mkdtemp(prefix="msmail-compose-"))
    path = directory / "draft.md"
    try:
        with path.open("x", encoding="utf-8") as handle:
            path.chmod(0o600)
            handle.write(template)
        yield path
    except BaseException:
        if path.is_file():
            logging.getLogger(__name__).warning("Compose file kept at %s", path)
        raise
    else:
        try:
            path.unlink(missing_ok=True)
            directory.rmdir()
        except OSError as exc:
            logging.getLogger(__name__).warning("Could not clean up compose directory %s (%s)", directory, exc)


def _edit_in_editor(template: str, *, prefix: str, parse):
    """Open the template in the configured editor and parse the result.

    Returns None when the file came back unchanged; the callers decide whether
    that counts as a cancelled compose or as "nothing to update". The temporary
    file is retained for pending_edit() to remove after successful storage.
    """
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".md",
        prefix=prefix,
        encoding="utf-8",
        delete=False,
    ) as handle:
        handle.write(template)
        path = handle.name

    try:
        content = run_editor(Path(path))
        if content == template:
            Path(path).unlink(missing_ok=True)
            return None
        return replace(parse(content), recovery_file=Path(path))
    except BaseException:
        logging.getLogger(__name__).warning("Compose file kept at %s", path)
        raise


def response_interactively(
    template: str,
    *,
    require_to: bool = False,
    html: bool = False,
) -> ResponseDraft:
    draft = _edit_in_editor(
        template,
        prefix="msmail-response-",
        parse=lambda content: parse_response_text(content, require_to=require_to, html=html),
    )
    if draft is None:
        raise ComposeCancelled("Compose cancelled; no draft created.")
    return draft


def compose_interactively(template: str, *, html: bool = False) -> ComposeDraft:
    draft = _edit_in_editor(
        template,
        prefix="msmail-",
        parse=lambda content: parse_compose_text(content, html=html),
    )
    if draft is None:
        raise ComposeCancelled("Compose cancelled; no draft created.")
    return draft


def edit_compose_interactively(template: str, *, html: bool = False) -> ComposeDraft | None:
    # An unchanged file means "leave the draft alone", not "cancel".
    return _edit_in_editor(
        template,
        prefix="msmail-draft-",
        parse=lambda content: parse_compose_text(content, html=html),
    )


def initial_template(
    *, to: str | None, subject: str | None, body: str | None, body_file: str | None,
    attachments: list[str] | None, cc: str | None = None, bcc: str | None = None,
    sign: bool = False, encrypt: bool = False,
) -> str:
    if body is not None and body_file is not None:
        raise ValueError("Use only one of --body or --body-file.")
    body_text = Path(body_file).read_text(encoding="utf-8") if body_file is not None else body or ""
    return compose_template(
        to=to or "", cc=cc or "", bcc=bcc or "", subject=subject or "",
        attachments=attachments or [], body=body_text, sign=sign, encrypt=encrypt,
    )


def draft_from_inputs(
    *,
    file: str | None = None,
    to: str | None = None,
    cc: str | None = None,
    bcc: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    body_file: str | None = None,
    attachments: list[str] | None = None,
    html: bool = False,
    sign: bool = False,
    encrypt: bool = False,
    edit: bool = False,
    interactive: bool = False,
) -> ComposeDraft:
    direct = any(value is not None for value in (to, cc, bcc, subject, body, body_file)) or bool(attachments)
    if file is not None:
        if direct or edit:
            raise ValueError("--file cannot be combined with recipient, subject, body, attachment options or --edit.")
        draft = read_compose_file(file, html=html)
    else:
        if not direct and not interactive:
            raise ValueError("Provide --file or direct message options; direct send never opens an editor.")
        template = initial_template(
            to=to, cc=cc, bcc=bcc, subject=subject, body=body, body_file=body_file, attachments=attachments,
        )
        draft = compose_interactively(template, html=html) if edit or not direct else parse_compose_text(template, html=html)
    return replace(draft, sign=sign or draft.sign, encrypt=encrypt or draft.encrypt)
