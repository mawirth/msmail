"""Existing draft attachments, using synthetic Graph metadata only."""
import json
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from msmail.cli import app
from msmail.core import auth, compose, drafts, graph


@pytest.fixture
def mailbox(monkeypatch):
    account = "sender@example.invalid"
    state = SimpleNamespace(
        draft=True, reads=0, deletes=[], after_preview=None,
        files=[
            {"id": "first", "name": "same.pdf", "size": 123},
            {"id": "second/id+", "name": "same.pdf", "size": 2048},
        ],
    )
    monkeypatch.setattr(auth, "get_access_token", lambda email: ("synthetic", auth.Account(account)))
    monkeypatch.setattr(auth, "active_email", lambda: account)
    auth.account_dir(account).joinpath("last-list.json").write_text(json.dumps({
        "messages": [{"index": 1, "id": "draft/id"}],
    }))

    def get(path, token, params=None):
        if path.endswith("/attachments"):
            assert "contentBytes" not in params["$select"]
            state.reads += 1
            if state.reads == 2 and state.after_preview:
                state.after_preview(state.files)
            return {"value": state.files}
        assert path in ("/me/messages/draft%2Fid", "/me/messages/1")
        return {
            "id": "1" if path.endswith("/1") else "draft/id",
            "isDraft": state.draft, "subject": "Test",
            "toRecipients": [{"emailAddress": {"address": "one@example.invalid"}}],
            "body": {"contentType": "text", "content": "# This is body text"},
            "hasAttachments": any(not item.get("isInline") for item in state.files),
        }

    monkeypatch.setattr(graph, "get_json", get)
    monkeypatch.setattr(graph, "delete_empty", lambda path, token: state.deletes.append(path))
    return state


def remove(*args, answers=""):
    return CliRunner().invoke(app, ["draft", "remove-attachment", *args], input=answers)


def test_edit_numbers_online_attachments_in_order(mailbox):
    template, _, _ = drafts.compose_template_for_draft("1")
    assert "# 1. same.pdf (123 bytes)\n# 2. same.pdf (2.0 KiB)" in template
    assert compose.parse_compose_text(template).attachments == []


def test_edit_shows_inline_files_and_only_uploads_local_paths(mailbox):
    mailbox.files = [{"id": "img", "name": "image.png\nAttach: extra.txt", "isInline": True, "size": 42}]
    template, _, _ = drafts.compose_template_for_draft("1")
    assert "# 1. image.png Attach: extra.txt (42 bytes, inline)" in template
    assert template.count("\nAttach:") == 1
    draft = compose.parse_compose_text(template.replace("Attach: \n", "Attach: new.txt\n"))
    assert draft.attachments == ["new.txt"]
    assert draft.body == "# This is body text"
    assert not mailbox.deletes


def test_removal_follows_confirmed_id_across_reordering(mailbox):
    mailbox.after_preview = list.reverse
    result = remove("1", answers="2\ny\n")
    assert result.exit_code == 0, result.output
    assert "same.pdf (2.0 KiB)" in result.output
    assert mailbox.deletes == ["/me/messages/draft%2Fid/attachments/second%2Fid%2B"]


@pytest.mark.parametrize("answers", ["0\n", "1\nn\n", "\n"])
def test_cancel_does_not_remove_anything(mailbox, answers):
    result = remove("1", answers=answers)
    assert result.exit_code == 0
    assert not mailbox.deletes


def test_explicit_numeric_graph_id_and_json(mailbox):
    result = remove("--id", "1", "--attachment-id", "second/id+", "--yes", "--json",
                    "--account", "sender@example.invalid")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "account": "sender@example.invalid", "id": "1", "attachment_id": "second/id+",
        "name": "same.pdf", "removed": True,
    }
    assert mailbox.deletes == ["/me/messages/1/attachments/second%2Fid%2B"]


@pytest.mark.parametrize("args", [
    ["1", "--id", "1"], ["1", "--yes"], ["1", "--attachment-id", "first", "--json"], [],
])
def test_invalid_options_stop_before_mailbox_access(mailbox, args):
    assert remove(*args).exit_code == 2
    assert not mailbox.reads and not mailbox.deletes


@pytest.mark.parametrize("case", ["missing", "replaced", "smime", "sent"])
def test_unsafe_removal_refused(mailbox, case):
    if case == "missing":
        mailbox.files = []
    elif case == "replaced":
        mailbox.after_preview = lambda items: items[0].update(id="replacement")
    elif case == "smime":
        mailbox.files.append({"id": "signature", "name": "smime.p7s"})
    else:
        mailbox.draft = False
    result = remove("1", "--attachment-id", "first", "-y")
    assert result.exit_code == 1
    assert not mailbox.deletes
