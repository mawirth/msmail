"""Local, opt-in checks for outgoing messages. No mailbox credentials cross the protocol."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from typing import Callable, ContextManager, Iterator

from msmail.core.errors import MsmailError

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "msmail" / "policy.json"
FIELDS = {"sender", "recipients", "subject", "body", "attachments", "files", "encrypted", "signed"}
_prompt: ContextVar[Callable[[str, str], bool | None] | None] = ContextVar("policy_prompt", default=None)
_status: ContextVar[Callable[[], ContextManager[None]]] = ContextVar("policy_status", default=nullcontext)


class PolicyError(MsmailError):
    """The operation stopped before a write or before sending a saved draft."""


class WarningDeclined(PolicyError):
    """The user explicitly declined an interactive warning."""


@contextmanager
def interactive(
    confirm: Callable[[str, str], bool | None], *, status: Callable[[], ContextManager[None]] = nullcontext,
) -> Iterator[None]:
    token = _prompt.set(confirm)
    status_token = _status.set(status)
    try:
        yield
    finally:
        _status.reset(status_token)
        _prompt.reset(token)


@dataclass(frozen=True)
class Rule:
    name: str
    event: str
    argv: list[str]
    fields: list[str]
    account: str | None = None
    required: bool = True
    timeout_seconds: float = 30
    on_error: str = "block"


@dataclass(frozen=True)
class File:
    name: str
    content_type: str
    data: bytes


def _text(value: object, limit: int = 256) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and bool(value.strip())


def _rule(entry: dict) -> Rule:
    rule = Rule(**entry)
    if not (
        _text(rule.name, 80) and rule.event in ("pre-upload", "pre-send")
        and isinstance(rule.argv, list) and rule.argv and all(_text(v, 4096) for v in rule.argv)
        and Path(rule.argv[0]).is_absolute()
        and isinstance(rule.fields, list) and set(rule.fields) <= FIELDS
        and (rule.account is None or _text(rule.account))
        and type(rule.required) is bool
        and type(rule.timeout_seconds) in (float, int) and math.isfinite(rule.timeout_seconds)
        and 0 < rule.timeout_seconds <= 3600
        and rule.on_error in ("block", "warn", "ignore")
        and (not rule.required or rule.on_error == "block")
    ):
        raise ValueError
    return rule


def _unique_pairs(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def rules(event: str, account: str) -> list[Rule]:
    try:
        try:
            info = CONFIG.lstat()
        except FileNotFoundError:
            return []
        if not CONFIG.is_absolute() or not stat.S_ISREG(info.st_mode):
            raise ValueError
        if os.name == "posix":
            for item in (info, CONFIG.parent.stat()):
                if item.st_uid not in (0, os.getuid()) or item.st_mode & 0o022:
                    raise ValueError
        config = json.loads(CONFIG.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
        if not isinstance(config, dict) or set(config) != {"policy"} or not isinstance(config["policy"], list):
            raise ValueError
        entries = [_rule(item) for item in config["policy"]]
        if len({r.name for r in entries}) != len(entries):
            raise ValueError
    except (OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise PolicyError("ERROR: invalid, unreadable or unsafe msmail policy.json.") from exc
    return [
        rule for rule in entries
        if rule.event == event and (rule.account is None or rule.account.casefold() == account.casefold())
    ]


def _attachments(files: list[File], directory: Path, contents: bool) -> list[dict]:
    result = []
    for file in files:
        item = {"name": file.name, "content_type": file.content_type, "size": len(file.data),
                "sha256": sha256(file.data).hexdigest()}
        if contents:
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as copy:
                copy.write(file.data)
                item["path"] = copy.name
        result.append(item)
    return result


def _invoke(rule: Rule, request: dict, files: list[File] | None) -> tuple[str, str]:
    with tempfile.TemporaryDirectory(prefix="msmail-policy-") as work:
        if files is not None and ("files" in rule.fields or "attachments" in rule.fields):
            request["attachments"] = _attachments(files, Path(work), "files" in rule.fields)
        with tempfile.TemporaryFile(dir=work) as output:
            result = subprocess.run(
                rule.argv, input=json.dumps(request).encode("utf-8"), stdout=output,
                stderr=subprocess.DEVNULL, timeout=rule.timeout_seconds, cwd=work,
                env={"PATH": os.defpath, "LANG": "C.UTF-8"}, check=False,
            )
            if result.returncode:
                raise ValueError
            output.seek(0)
            raw = output.read(8193)
            if len(raw) > 8192:
                raise ValueError
            reply = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    if not (
        isinstance(reply, dict) and type(reply.get("version")) is int and reply["version"] == 1
        and reply.get("rule") == rule.name and _text(reply.get("reason"))
        and reply.get("decision") in ("ALLOW", "WARN", "BLOCK", "ERROR")
    ):
        raise ValueError
    return reply["decision"], reply["reason"]


def _requests(entries: list[Rule], account: str, operation: str, data: dict,
              files: list[File] | None, context_complete: bool) -> Iterator[tuple[Rule, dict]]:
    for rule in entries:
        fields = {"attachments" if field == "files" else field for field in rule.fields}
        request = {"version": 1, "rule": rule.name, "event": rule.event, "account": account,
                   "operation": operation, "context_complete": context_complete}
        request.update({key: data.get(key) for key in fields - {"body", "attachments"}})
        if "attachments" in fields and files is None:
            request["attachments"] = None
        # Protocol v1 carries one body per invocation. A missing body must
        # still reach the checker as an unavailable field.
        bodies = data.get("bodies") if "body" in fields else None
        for body in bodies or [None]:
            if "body" in fields:
                request["body"] = body
            unknown = sorted(key for key, value in request.items() if value is None)
            yield rule, {**request, "unavailable": unknown}


def _evaluate(entries: list[Rule], account: str, operation: str, data: dict,
              files: list[File] | None, context_complete: bool) -> list[str]:
    warnings = []
    blocks = []
    for rule, request in _requests(entries, account, operation, data, files, context_complete):
        unknown = request["unavailable"]
        try:
            decision, reason = _invoke(rule, request, files)
        except subprocess.TimeoutExpired:
            decision, reason = "ERROR", "check timed out"
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            decision, reason = "ERROR", "check failed or returned an invalid response"
        if unknown and decision in ("ALLOW", "WARN"):
            decision, reason = "ERROR", "unavailable fields: " + ", ".join(unknown)
        label = rule.name
        if "body" in request and len(data.get("bodies", [])) > 1:
            label += " / " + request["body"]["content_type"]
        message = f"{decision} [{label}] {reason}"
        if decision == "BLOCK" or (decision == "ERROR" and rule.on_error == "block"):
            blocks.append(message)
        elif decision == "WARN" or (decision == "ERROR" and rule.on_error == "warn"):
            warnings.append(message)
        elif decision == "ERROR":
            print(message, file=sys.stderr)
    if blocks:
        raise PolicyError("\n".join(blocks))
    return warnings


def check(entries: list[Rule], account: str, operation: str, data: dict,
          files: list[File] | None, *, context_complete: bool = True, prompt_label: str = "") -> None:
    if not entries:
        return
    status = _status.get()
    with status():
        warnings = _evaluate(entries, account, operation, data, files, context_complete)
    if warnings:
        report = "\n".join(warnings)
        confirm = _prompt.get()
        prompt = f"Draft {prompt_label}\n{report}" if prompt_label else report
        answer = confirm(prompt, operation) if confirm else None
        if answer is False:
            raise WarningDeclined("Policy warning declined.")
        if answer is not True:
            raise PolicyError(f"{report}\nExplicit policy confirmation required.")
