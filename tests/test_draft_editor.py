"""Interactive draft creation and editing with a simulated editor, mailbox and local checks."""
import base64
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from msmail import cli
from msmail.cli import app
from msmail.commands import draft as command
from msmail.core import auth, compose, drafts, graph, policy


ACCOUNT = "sender@example.invalid"
TEXT = compose.compose_template(to="to@example.invalid", subject="Example", body="Synthetic body")


@pytest.fixture
def session(monkeypatch, tmp_path):
    state = SimpleNamespace(edits=[], paths=[], contents=[], writes=[], files=[], checks=[], revision="r1")
    state.decision = "ALLOW"
    monkeypatch.setattr(command, "interactive_terminal", lambda: True)
    monkeypatch.setattr(cli, "interactive_terminal", lambda: True)
    monkeypatch.setattr(auth, "active_email", lambda: ACCOUNT)
    monkeypatch.setattr(compose.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(auth, "get_access_token", lambda account: ("test", auth.Account(ACCOUNT)))

    def check(rule, request, files):
        state.checks.append(request)
        return state.decision, "Example send and upload warning"

    monkeypatch.setattr(policy, "rules", lambda event, account: [policy.Rule("example", event, [], ["subject"])])
    monkeypatch.setattr(policy, "_invoke", check)
    monkeypatch.setattr(graph, "delete_empty", lambda *a, **kw: pytest.fail("unexpected delete"))
    monkeypatch.setattr(graph, "post_empty", lambda *a, **kw: pytest.fail("unexpected send"))

    def edit(argv, check):
        path = Path(argv[-1])
        assert path.stat().st_mode & 0o777 == 0o600
        state.paths.append(path)
        state.contents.append(path.read_text())
        change = state.edits.pop(0)
        if isinstance(change, int):
            return SimpleNamespace(returncode=change)
        if callable(change):
            change(path)
        elif change is not None:
            path.write_text(change)
        return SimpleNamespace(returncode=0)

    def post(path, token, body):
        state.writes.append((path, body))
        if path == "/me/messages":
            return {"id": "draft/id"}
        assert path == "/me/messages/draft%2Fid/attachments"
        state.files.append(body)
        return {"id": "attachment"}

    def get(path, token, params=None):
        if path == "/me/messages/draft%2Fid":
            return {
                "id": "draft/id", "isDraft": True, "changeKey": state.revision,
                "subject": "Original", "body": {"contentType": "html", "content": "<p>Original</p>"},
                "toRecipients": [{"emailAddress": {"address": "to@example.invalid"}}],
            }
        assert path == "/me/messages/draft%2Fid/attachments"
        return {"value": state.files}

    monkeypatch.setattr(compose.subprocess, "run", edit)
    monkeypatch.setattr(graph, "post_json", post)
    monkeypatch.setattr(graph, "get_json", get)
    monkeypatch.setattr(graph, "patch_json", lambda path, token, body: state.writes.append((path, body)))
    return state


def invoke(*args, answers=""):
    return CliRunner().invoke(app, ["draft", "create", *args], input=answers)


def test_multiple_corrections_preserve_raw_template_and_attachments(session, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("one.txt").write_text("one")
    partial = ("To:\nCc: cc@example.invalid\nSubject: Example\nAttach: one.txt\n"
               "Attach: two.txt\nSign: no\nEncrypt: no\n---\n<p>Synthetic</p>")
    fixed = partial.replace("To:", "To: to@example.invalid")
    malformed = partial.replace("To:", "Missing colon")

    def add_missing_file(path):
        Path("two.txt").write_text("two")
        path.chmod(0o644)

    session.edits = [malformed, partial, fixed, add_missing_file]
    result = invoke("--html", "--edit", "--subject", "Initial", answers="\n\n\n")
    assert result.exit_code == 0, result.output
    assert "Invalid compose header" in result.output and "Missing colon" not in result.output
    assert "To recipient" in result.output and "Attachment not found" in result.output
    assert "Subject: Initial" in session.contents[0]
    assert session.contents[1:] == [malformed, partial, fixed]
    assert len(set(session.paths)) == 1 and not session.paths[0].parent.exists()
    assert [item["name"] for item in session.files] == ["one.txt", "two.txt"]
    assert session.writes[0][1]["body"]["contentType"] == "HTML"
    assert Path("one.txt").read_text() == "one" and Path("two.txt").read_text() == "two"


def test_policy_then_rejected_write_rechecks_without_duplicate_signature(session, monkeypatch):
    def check(entries, account, op, data, files, **kwargs):
        session.checks.append(data["bodies"][0]["content"])
        if len(session.checks) == 1:
            raise policy.PolicyError("BLOCK [example] Please revise")

    post = graph.post_json
    attempts = []

    def upload(path, token, body):
        attempts.append(body)
        if len(attempts) == 1:
            raise graph.RequestRejected("connection refused")
        return post(path, token, body)

    monkeypatch.setattr(drafts.signature, "append_signature", lambda body, **kwargs: body + " [signature]")
    monkeypatch.setattr(policy, "check", check)
    monkeypatch.setattr(graph, "post_json", upload)
    revised = TEXT.replace("Synthetic body", "Revised")
    session.edits = [TEXT, revised, None]
    result = invoke(answers="e\n\n")
    assert result.exit_code == 0, result.output
    assert "Please revise" in result.output and "connection refused" in result.output
    assert session.contents[1:] == [TEXT, revised]
    assert session.checks == ["Synthetic body [signature]", "Revised [signature]", "Revised [signature]"]
    assert len(attempts) == 2 and len(session.writes) == 1
    assert not session.paths[0].exists()


def test_encryption_and_signing_preserved_during_correction(session, monkeypatch):
    raw = TEXT.replace("Sign: no", "Sign: yes").replace("Encrypt: no", "Encrypt: yes")
    session.edits = [raw.replace("to@example.invalid", ""), raw]
    saved = []

    def post(draft, **kwargs):
        saved.append(draft)
        return drafts.DraftResult(ACCOUNT, "draft", draft.subject, draft.to, [])

    monkeypatch.setattr(drafts, "_post_smime_draft", post)
    result = invoke(answers="\n")
    assert result.exit_code == 0, result.output
    assert saved[0].sign and saved[0].encrypt
    assert "Encrypt: yes" in session.contents[1]
    assert not session.paths[0].exists()


def test_discard_needs_confirmation_and_removes_only_the_buffer(session, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("original.txt").write_bytes(b"keep")
    session.edits = [TEXT.replace("To: to@example.invalid", "To:").replace("Attach:", "Attach: original.txt")]
    result = invoke(answers="d\nn\nd\ny\n")
    assert result.exit_code == 0, result.output
    assert result.output.count("Discard local changes?") == 2
    assert not session.paths[0].parent.exists() and not session.writes
    assert Path("original.txt").read_bytes() == b"keep"


@pytest.mark.parametrize("interrupt", [False, True])
def test_interrupt_or_eof_keeps_only_private_input(session, interrupt, caplog):
    def unfinished(path):
        path.write_text("Synthetic unfinished body")
        path.chmod(0o644)
        if interrupt:
            raise KeyboardInterrupt

    session.edits = [unfinished]
    result = invoke()
    assert result.exit_code != 0 and not session.writes
    path = session.paths[0]
    assert path.read_text() == "Synthetic unfinished body"
    assert path.stat().st_mode & 0o777 == 0o600
    assert list(path.parent.iterdir()) == [path]
    assert "Compose file kept" in caplog.text and "Synthetic unfinished body" not in caplog.text


@pytest.mark.parametrize("mode", ["json", "pipe", "file"])
def test_noninteractive_failure_never_prompts(session, mode, tmp_path, monkeypatch):
    monkeypatch.setattr(command, "interactive_terminal", lambda: mode != "pipe")
    invalid = TEXT.replace("to@example.invalid", "")
    original = tmp_path / "input.txt"
    original.write_text(invalid)
    session.edits = [invalid]
    args = {"json": ["--edit", "--json"], "pipe": [], "file": ["--file", str(original)]}
    result = invoke(*args[mode])
    assert result.exit_code == 1 and "To recipient" in result.output
    assert "iscard" not in result.output and not session.writes
    assert original.read_text() == invalid


@pytest.mark.parametrize("action", ["resume", "discard", "changed", "lost-response", "unknown"])
def test_partial_attachment_upload(session, tmp_path, monkeypatch, action):
    monkeypatch.chdir(tmp_path)
    Path("one.txt").write_bytes(b"one")
    Path("two.txt").write_bytes(b"two")
    first = TEXT.replace("Attach:", "Attach: one.txt\nAttach: two.txt")
    second = first.replace("Synthetic body", "Revised body")
    post = graph.post_json
    attempts = []

    def upload(path, token, body):
        if path.endswith("/attachments"):
            attempts.append(body["name"])
            if len(attempts) == 2:
                if action == "lost-response":
                    post(path, token, body)
                    raise graph.GraphError("reply lost")
                if action == "unknown":
                    raise graph.GraphError("reply lost")
                raise graph.RequestRejected("attachment rejected")
        return post(path, token, body)

    def retry(path):
        if action == "changed":
            session.revision = "r2"
        path.write_text(second)

    monkeypatch.setattr(graph, "post_json", upload)
    session.edits = [first, retry]
    result = invoke(answers="d\ny\n" if action == "discard" else "\n")
    assert sum(path == "/me/messages" for path, _ in session.writes) == 1
    assert attempts.count("one.txt") == 1
    assert "draft/id" in result.output
    if action in ("changed", "unknown"):
        assert result.exit_code == 1
        assert session.paths[0].exists() and len(session.files) == 1
        assert "Draft created" not in result.output
    else:
        assert result.exit_code == 0, result.output
        assert not session.paths[0].exists()
        assert len(session.files) == (1 if action == "discard" else 2)
    if action == "resume":
        assert len(session.checks) == 2
        assert session.writes[2][0] == "/me/messages/draft%2Fid"
        assert session.writes[2][1]["body"]["content"] == "Revised body"
        assert [base64.b64decode(item["contentBytes"]) for item in session.files] == [b"one", b"two"]


@pytest.mark.parametrize("matches", [0, 1, 2])
def test_uncertain_create_reconciles_without_second_post(session, monkeypatch, matches):
    def lost(path, token, body):
        session.writes.append((path, body))
        raise graph.GraphError("lost response")

    def find(path, token, params):
        marker = session.writes[0][1]["singleValueExtendedProperties"][0]["value"]
        assert marker in params["$filter"] and path == "/me/mailFolders/drafts/messages"
        return {"value": [{"id": str(i), "isDraft": True} for i in range(matches)]}

    monkeypatch.setattr(graph, "post_json", lost)
    monkeypatch.setattr(graph, "get_json", find)
    session.edits = [TEXT]
    result = invoke(answers="\n")
    assert len(session.writes) == len(session.paths) == 1
    assert result.exit_code == (0 if matches == 1 else 1)
    assert session.paths[0].exists() == (matches != 1)
    assert ("Check online drafts" in result.output) == (matches != 1)


def test_initial_unchanged_cancels_and_cleans_up(session):
    session.edits = [None]
    result = invoke("--edit", "--sign", "--encrypt")
    assert result.exit_code == 0
    assert "Sign: yes" in session.contents[0] and "Encrypt: yes" in session.contents[0]
    assert not session.paths[0].exists() and not session.writes


def test_large_file_interrupted_before_final_chunk(session, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Path("large.bin").write_bytes(b"abcdef")
    session.edits = [TEXT.replace("Attach:", "Attach: large.bin"), None]
    monkeypatch.setattr(drafts, "MAX_SIMPLE_ATTACHMENT_BYTES", 1)
    monkeypatch.setattr(drafts, "UPLOAD_CHUNK_BYTES", 3)
    monkeypatch.setattr(drafts, "_create_upload_session", lambda *args: "synthetic-session")
    chunks = []

    def upload(url, data, headers):
        chunks.append(data)
        if len(chunks) == 1:
            raise graph.GraphError("connection interrupted")
        return {}

    monkeypatch.setattr(graph, "put_bytes", upload)
    result = invoke(answers="\n")
    assert result.exit_code == 0, result.output
    assert chunks == [b"abc", b"abc", b"def"]
    assert len(session.writes) == 1 and len(session.checks) == 2


def test_same_name_changed_file_cannot_duplicate_an_uploaded_attachment(session, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Path("one.txt").write_text("one")
    Path("two.txt").write_text("two")
    post = graph.post_json

    def change_file(path):
        Path("one.txt").write_text("new")

    def upload(path, token, body):
        if body.get("name") == "two.txt":
            raise graph.RequestRejected("rejected")
        return post(path, token, body)

    monkeypatch.setattr(graph, "post_json", upload)
    session.edits = [TEXT.replace("Attach:", "Attach: one.txt,two.txt"), change_file]
    result = invoke(answers="\nd\ny\n")
    assert result.exit_code == 0, result.output
    assert "Keep the already uploaded attachments" in result.output
    assert len(session.files) == 1 and len(session.writes) == 2
    assert Path("one.txt").read_text() == "new"


def test_graph_rejection_never_automatically_replays_editor_writes(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    attempts = []

    def reject(request, timeout):
        attempts.append(request.full_url)
        raise HTTPError(request.full_url, 429, "Throttled", {}, BytesIO(b"private echoed body"))

    monkeypatch.setattr(graph.request, "urlopen", reject)
    with graph.manual_writes(), pytest.raises(graph.RequestRejected) as caught:
        graph.post_json("/me/messages", "synthetic", {})
    assert "private echoed body" not in str(caught.value)
    assert len(attempts) == 1


def test_mime_upload_with_lost_response_reconciles_using_message_id(session, monkeypatch, tmp_path):
    from email import message_from_bytes

    def sign(data, account_email):
        source = tmp_path / "synthetic-entity"
        source.write_bytes(data)
        return "", str(source)

    def upload(path, token, content):
        session.writes.append(message_from_bytes(content))
        raise graph.GraphError("connection interrupted")

    def find(path, token, params):
        message_id = session.writes[0]["Message-ID"]
        assert message_id and message_id in params["$filter"]
        return {"value": [{"id": "existing", "isDraft": True}]}

    monkeypatch.setattr(drafts.smime, "sign_mime", sign)
    monkeypatch.setattr(graph, "post_mime_json", upload)
    monkeypatch.setattr(graph, "get_json", find)
    session.edits = [TEXT]
    result = invoke("--sign")
    assert result.exit_code == 0, result.output
    assert "Draft created: existing" in result.output
    assert len(session.writes) == 1 and not session.paths[0].exists()


def edit_existing(answers="", *args):
    return CliRunner().invoke(app, ["draft", "edit", "--id", "draft/id", *args], input=answers)


@pytest.mark.parametrize("answer", ["y", "N", ""])
@pytest.mark.parametrize("operation,question", [
    ("create", "Upload draft anyway? (y/N)"),
    ("edit", "Upload changes to this draft anyway? (y/N)"),
    ("send", "Send message anyway? (y/N)"),
])
def test_warning_prompts(session, monkeypatch, operation, question, answer):
    session.decision = "WARN"
    approved = answer == "y"
    if operation == "send":
        monkeypatch.setattr(graph, "post_empty", lambda path, token, **kw: session.writes.append((path, None)))
        result = CliRunner().invoke(app, ["draft", "send", "--id", "draft/id", "--yes"], input=answer + "\n")
        assert not session.paths
        assert session.writes == ([("/me/messages/draft%2Fid/send", None)] if approved else [])
        assert result.exit_code == (0 if approved else 1), result.output
        if not approved:
            assert "retained, not sent" in result.output
    else:
        def reopened(path):
            assert not session.writes
            assert path.read_text() == TEXT
            assert path == session.paths[0]

        session.edits = [TEXT] if approved else [TEXT, reopened]
        answers = answer + "\n" + ("" if approved else "y\n")
        result = invoke(answers=answers) if operation == "create" else edit_existing(answers)
        assert result.exit_code == 0, result.output
        assert len(session.writes) == 1
        assert session.writes[0][0] == ("/me/messages" if operation == "create" else "/me/messages/draft%2Fid")
        assert len(session.paths) == (1 if approved else 2)
        assert not session.paths[0].parent.exists()
        assert ("Nothing uploaded" in result.output) == (not approved)
        assert "[E]dit" not in result.output
    assert "WARN [example] Example send and upload warning" in result.output
    assert result.output.count(question) == len(session.checks) == (1 if approved or operation == "send" else 2)
    assert all(check["operation"] == operation for check in session.checks)


@pytest.mark.parametrize("answer", ["y", "N", ""])
@pytest.mark.parametrize("editing", [True, False])
def test_editor_nonzero_exit_requires_explicit_discard(session, editing, answer):
    session.decision = "WARN"
    session.edits = [TEXT, 1, None]
    answers = "n\n" + answer + "\ny\n"
    result = edit_existing(answers) if editing else invoke(answers=answers)
    assert result.exit_code == 0, result.output
    assert "Discard local changes? (y/N)" in result.output
    assert session.contents[1:] == ([TEXT] if answer == "y" else [TEXT, TEXT])
    assert len(session.writes) == (0 if answer == "y" else 1)
    assert not session.paths[0].parent.exists()


@pytest.mark.parametrize("decision", ["ERROR", "BLOCK"])
def test_edit_block_cannot_be_approved(session, decision):
    session.edits = [TEXT]
    session.decision = decision
    result = edit_existing("y\nd\ny\n")
    assert result.exit_code == 0, result.output
    assert f"{decision} [example]" in result.output and "anyway?" not in result.output
    assert not session.writes and not session.paths[0].exists()


def test_edit_retains_html_and_retries_rejected_patch(session, monkeypatch):
    partial = TEXT.replace("to@example.invalid", "")
    session.edits = [partial, TEXT, None]
    attempts = []

    def patch(path, token, body):
        attempts.append(body)
        if len(attempts) == 1:
            raise graph.RequestRejected("rejected update")
        session.writes.append((path, body))

    monkeypatch.setattr(graph, "patch_json", patch)
    result = edit_existing("\n\n")
    assert result.exit_code == 0, result.output
    assert "To recipient" in result.output and "rejected update" in result.output
    assert session.contents[1:] == [partial, TEXT]
    assert len(session.checks) == len(attempts) == 2 and attempts[0] == attempts[1]
    assert len(session.writes) == 1 and attempts[0]["body"]["contentType"] == "HTML"
    assert not session.paths[0].exists()


def test_edit_partial_upload_keeps_original_and_skips_uploaded_file(session, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("one.txt").write_bytes(b"one")
    Path("two.txt").write_bytes(b"two")
    session.files.append({"id": "original", "name": "one.txt", "size": 3})
    session.edits = [TEXT.replace("Attach:", "Attach: one.txt,two.txt"), None]
    post = graph.post_json
    attempts = []

    def upload(path, token, body):
        attempts.append(body["name"])
        if len(attempts) == 2:
            raise graph.RequestRejected("rejected attachment")
        return post(path, token, body)

    monkeypatch.setattr(graph, "post_json", upload)
    result = edit_existing("\n")
    assert result.exit_code == 0, result.output
    assert "# 1. one.txt" in session.contents[0]
    assert attempts == ["one.txt", "two.txt", "two.txt"]
    assert [item["name"] for item in session.files] == ["one.txt", "one.txt", "two.txt"]
    assert len(session.checks) == 2 and len(session.writes) == 3
    assert not session.paths[0].exists()


def test_edit_lost_patch_response_stops_without_retry(session, monkeypatch):
    def patch(path, token, body):
        session.writes.append((path, body))
        session.revision = "r2"
        raise graph.GraphError("reply lost")

    monkeypatch.setattr(graph, "patch_json", patch)
    session.edits = [TEXT]
    result = edit_existing("\n")
    assert result.exit_code == 1 and "changed online" in result.output
    assert len(session.writes) == len(session.paths) == 1
    assert session.paths[0].exists()


def test_direct_send_approval_only_applies_to_one_step(session):
    session.decision = "WARN"
    result = CliRunner().invoke(app, [
        "send", "--yes", "--to", "to@example.invalid", "--subject", "Example", "--body", "Hello",
    ], input="y\n\n")
    assert result.exit_code == 1, result.output
    assert "Upload draft anyway? (y/N)" in result.output and "Send message anyway? (y/N)" in result.output
    assert "retained, not sent" in result.output
    assert len(session.writes) == 1 and not session.paths


def test_edit_stops_if_draft_changes_during_correction(session):
    def concurrent_update(path):
        session.revision = "r2"

    session.decision = "WARN"
    session.edits = [TEXT, concurrent_update]
    result = edit_existing("n\ny\n")
    assert result.exit_code == 1 and "changed online" in result.output
    assert len(session.checks) == 2 and not session.writes
    assert session.paths[0].read_text() == TEXT


@pytest.mark.parametrize("exit_code", [0, 1])
def test_eof_during_warning_or_discard_preserves_private_buffer(session, exit_code, caplog):
    session.decision = "WARN"
    session.edits = [TEXT, 1] if exit_code else [TEXT]
    result = edit_existing("n\n" if exit_code else "")
    assert result.exit_code != 0 and not session.writes
    assert session.paths[0].read_text() == TEXT
    assert session.paths[0].stat().st_mode & 0o777 == 0o600
    assert "Synthetic body" not in caplog.text


@pytest.mark.parametrize("json_output", [True, False])
def test_edit_warning_without_terminal_approval_stops_once(session, monkeypatch, json_output):
    monkeypatch.setattr(cli, "interactive_terminal", lambda: json_output)
    monkeypatch.setattr(command, "interactive_terminal", lambda: json_output)
    session.decision = "WARN"
    session.edits = [TEXT]
    result = edit_existing("y\n", *(["--json"] if json_output else []))
    assert result.exit_code == 1 and "Explicit policy confirmation" in result.output
    assert "anyway?" not in result.output and "iscard" not in result.output
    assert len(session.paths) == 1 and not session.writes
