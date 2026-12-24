"""Synthetic Graph drafts and real, isolated policy subprocesses."""
import base64
from copy import deepcopy
from email.message import EmailMessage
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from msmail import cli
from msmail.core import auth, compose, drafts, graph, policy

ORIGINAL_POST_EMPTY = graph.post_empty
ACCOUNT = "sender@example.invalid"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "recipient_policy.py"
PLAIN = b"Subject: Test\r\nContent-Type: text/plain\r\n\r\nHello"
RECIPIENT = {"emailAddress": {"address": "one@example.invalid"}}
EXTERNAL = {"emailAddress": {"address": "outside@other.invalid"}}


def rule(event="pre-upload", fields=None, **options):
    return {"name": "check", "event": event, "fields": fields or ["recipients"],
            "argv": [sys.executable, str(EXAMPLE)], **options}


def configure(*rules):
    policy.CONFIG.write_text(json.dumps({"policy": rules}))


def checker(tmp_path, decision="ALLOW", code="", **options):
    program = tmp_path / (options.get("name", "check") + ".py")
    program.write_text(
        "import json, os, sys, time\nfrom pathlib import Path\n"
        "request = json.load(sys.stdin)\n"
        f"decision = {decision!r}\n{code}\n"
        "print(json.dumps(dict(version=1, rule=request['rule'], decision=decision, reason='test reason')))\n"
    )
    return rule(argv=[sys.executable, str(program)], **options)


@pytest.fixture
def server(monkeypatch):
    state = SimpleNamespace(writes=[], reads=[], raw=PLAIN, message={
        "id": "draft", "changeKey": "one", "isDraft": True, "subject": "Test",
        "from": {"emailAddress": {"address": ACCOUNT}}, "hasAttachments": False,
        "toRecipients": [RECIPIENT], "ccRecipients": [], "bccRecipients": [],
    })
    monkeypatch.setattr(auth, "get_access_token", lambda account=None: ("synthetic-token", auth.Account(ACCOUNT)))
    monkeypatch.setattr(auth, "active_email", lambda: ACCOUNT)

    def get(path, token, params=None):
        state.reads.append(path)
        message = deepcopy(state.message)
        message["id"] = path.rsplit("/", 1)[-1]
        return message

    def write(path, token, body=None, **kwargs):
        state.writes.append((path, body))
        return {"id": "draft"}

    monkeypatch.setattr(graph, "get_json", get)
    monkeypatch.setattr(graph, "get_bytes", lambda *a, **k: state.raw)
    for name in ("post_json", "post_empty", "patch_json", "post_mime_json"):
        monkeypatch.setattr(graph, name, write)
    return state


def draft(*paths, encrypt=False):
    return compose.ComposeDraft(["one@example.invalid"], [], [], "Test", "Hello", "Text",
                                [str(p) for p in paths], False, encrypt)


@pytest.mark.parametrize("operation", ["create", "edit", "send", "encrypt"])
def test_block_before_writes_and_encryption(server, tmp_path, monkeypatch, operation):
    attachment = tmp_path / "test.bin"
    attachment.write_bytes(b"blocked")
    monkeypatch.setenv("PRIVATE_TEST_TOKEN", "synthetic-token")
    monkeypatch.setattr(drafts.signature, "append_signature", lambda body, **kw: body + " signed")
    monkeypatch.setattr(drafts.smime, "encrypt_mime", lambda *a, **kw: pytest.fail("already encrypting"))
    log = tmp_path / "inspected"
    configure(checker(tmp_path, fields=["body", "files"], code=f"""
assert request['body']['content'] == 'Hello signed'
assert 'subject' not in request and 'recipients' not in request
assert 'PRIVATE_TEST_TOKEN' not in os.environ and 'synthetic-token' not in str(request)
copy = Path(request['attachments'][0]['path'])
Path({str(log)!r}).write_text(str(copy))
if copy.read_bytes() == b'blocked':
    decision = 'BLOCK'
"""))
    message = draft(attachment, encrypt=operation == "encrypt")
    with pytest.raises(policy.PolicyError, match="Not uploaded.*BLOCK"):
        if operation == "edit":
            drafts.update_draft("draft", message)
        elif operation == "send":
            drafts.create_and_send(message)
        else:
            drafts.create_draft(message)
    assert not server.writes
    assert not Path(log.read_text()).exists()


@pytest.mark.parametrize("operation", ["reply", "reply-all", "forward"])
def test_graph_responses_are_checked(server, tmp_path, operation):
    configure(checker(tmp_path, "BLOCK", fields=["body"], code=f"""
assert request['operation'] == {operation!r} and not request['context_complete']
assert request['body']['content'] == 'local comment'
"""))
    response = compose.ResponseDraft(["one@example.invalid"], [], [], "local comment", "Text")
    with pytest.raises(policy.PolicyError, match="BLOCK"):
        if operation == "forward":
            drafts.create_forward_draft("id", response, include_signature=False)
        else:
            drafts.create_reply_draft("id", response, reply_all=operation == "reply-all", include_signature=False)
    assert not server.writes


def test_changed_file_aborts_and_approved_bytes_survive_later_change(server, tmp_path, monkeypatch):
    path = tmp_path / "same.txt"
    path.write_bytes(b"old")
    configure(checker(tmp_path, fields=["attachments"], code=f"Path({str(path)!r}).write_bytes(b'new')"))
    with pytest.raises(policy.PolicyError, match="changed"):
        drafts.create_draft(draft(path))
    assert not server.writes
    configure(checker(tmp_path, fields=["files"], code="""
assert Path(request['attachments'][0]['path']).read_bytes() == b'new'
"""))
    post = graph.post_json

    def change_after_approval(*args, **kwargs):
        path.write_bytes(b"unapproved")
        return post(*args, **kwargs)

    monkeypatch.setattr(graph, "post_json", change_after_approval)
    drafts.create_draft(draft(path))
    assert base64.b64decode(server.writes[-1][1]["contentBytes"]) == b"new"


def test_current_bcc_and_encryption_required_on_direct_send(server):
    configure(rule("pre-send", ["recipients", "encrypted"]))
    server.message["bccRecipients"] = [EXTERNAL]
    with pytest.raises(policy.PolicyError, match="retained, not sent.*BLOCK"):
        drafts.create_and_send(draft())
    assert [path for path, _ in server.writes] == ["/me/messages"]


def test_no_proof_for_invalid_or_inaccessible_envelopes(server, tmp_path):
    configure(checker(tmp_path, event="pre-send", fields=["encrypted"]))
    for raw in [b"invalid", b"Content-Type: application/pkcs7-mime; smime-type=enveloped-data\r\n\r\nbogus"]:
        server.raw = raw
        with pytest.raises(policy.PolicyError, match="unavailable fields: encrypted"):
            drafts.send_draft("draft")
    assert not server.writes


def test_recheck_after_revision_change_including_bcc(server, monkeypatch):
    configure(rule("pre-send", ["recipients", "encrypted"]))
    get = graph.get_json

    def change(*args, **kwargs):
        if server.reads:
            server.message.update(changeKey="two", bccRecipients=[EXTERNAL])
        return get(*args, **kwargs)

    monkeypatch.setattr(graph, "get_json", change)
    with pytest.raises(policy.PolicyError, match="BLOCK"):
        drafts.send_draft("draft")
    assert len(server.reads) == 3
    assert not server.writes


def test_recheck_attachment_contents_on_send(server, tmp_path):
    configure(checker(tmp_path, fields=["files"], event="pre-send", code="""
item = request['attachments'][0]
assert item['name'] == 'same.txt'
if Path(item['path']).read_bytes() != b'good':
    decision = 'BLOCK'
"""))
    server.message["hasAttachments"] = True
    server.raw = (b'Content-Type: multipart/mixed; boundary="test"\r\n\r\n--test\r\n'
                  b'Content-Disposition: attachment; filename="same.txt"\r\n\r\ngood\r\n--test--\r\n')
    drafts.send_draft("draft")
    server.raw = server.raw.replace(b"good", b"evil")
    with pytest.raises(policy.PolicyError, match="BLOCK"):
        drafts.send_draft("draft")
    assert len(server.writes) == 1


@pytest.mark.parametrize("mode", ["WARN", "BLOCK", "ERROR", "missing", "invalid", "timeout"])
def test_noninteractive_yes_never_overrides_required_policy(server, tmp_path, mode):
    entry = checker(tmp_path, mode, event="pre-send")
    if mode == "missing":
        entry["argv"] = [str(tmp_path / "missing")]
    elif mode == "timeout":
        entry.update(argv=[sys.executable, "-c", "import time; time.sleep(2)"], timeout_seconds=0.1)
    configure(entry)
    result = CliRunner().invoke(cli.app, ["draft", "send", "--id", "draft", "--yes"])
    assert result.exit_code == 1
    assert "retained, not sent" in result.output
    assert ("ERROR" if mode.islower() else mode) in result.output
    assert not server.writes


def test_warnings_bundled_block_wins_and_optional_failure_is_configurable(server, tmp_path):
    warnings = [checker(tmp_path, "WARN", name=name) for name in ("one", "two")]
    prompts = []
    with policy.interactive(lambda prompt, operation: prompts.append(prompt) or True):
        configure(*warnings, checker(tmp_path, "BLOCK"))
        with pytest.raises(policy.PolicyError, match="BLOCK"):
            drafts.create_draft(draft())
        assert not prompts and not server.writes
        configure(*warnings, checker(tmp_path, "ERROR", required=False, on_error="ignore"))
        drafts.create_draft(draft())
    assert len(prompts) == 1 and "[one]" in prompts[0] and "[two]" in prompts[0]
    assert len(server.writes) == 1


def test_batch_continues_after_policy_refusal(server, monkeypatch):
    configure(rule("pre-send", ["recipients", "encrypted"]))
    get = graph.get_json

    def by_id(path, *args, **kwargs):
        message = get(path, *args, **kwargs)
        if path.endswith("draft2"):
            message["bccRecipients"] = [EXTERNAL]
        return message

    monkeypatch.setattr(graph, "get_json", by_id)
    auth.account_dir(ACCOUNT).joinpath("last-list.json").write_text(json.dumps({
        "messages": [{"index": n, "id": f"draft{n}"} for n in range(1, 4)]
    }))
    result = CliRunner().invoke(cli.app, ["draft", "send", "1-3", "--yes"])
    assert result.exit_code == 1
    assert "Sent: draft1" in result.output and "Sent: draft3" in result.output
    assert "Draft draft2 retained, not sent" in result.output
    assert [p for p, _ in server.writes] == ["/me/messages/draft1/send", "/me/messages/draft3/send"]


def test_account_matching_and_invalid_configuration(server, tmp_path):
    configure(checker(tmp_path, "BLOCK", account="other@example.invalid"))
    drafts.create_draft(draft())
    configure(checker(tmp_path, "BLOCK", account=ACCOUNT.upper()))
    with pytest.raises(policy.PolicyError, match="BLOCK"):
        drafts.create_draft(draft())
    policy.CONFIG.write_text('{"policy": [], "policy": []}')
    with pytest.raises(policy.PolicyError, match="invalid"):
        drafts.create_draft(draft())
    assert len(server.writes) == 1


def test_json_cannot_confirm_even_on_a_terminal(server, tmp_path, monkeypatch):
    configure(checker(tmp_path, "WARN"))
    monkeypatch.setattr(cli, "_confirm_policy", lambda report, operation: pytest.fail("unexpected prompt"))
    result = CliRunner().invoke(cli.app, ["send", "--yes", "--json", "--to", "one@example.invalid",
                                          "--subject", "Example", "--body", "Hello"])
    assert result.exit_code == 1
    assert "Explicit policy confirmation" in result.output
    assert not server.writes


def test_yes_still_requires_separate_interactive_approval(server, tmp_path, monkeypatch):
    configure(checker(tmp_path, "WARN", event="pre-send"))
    prompts = []
    monkeypatch.setattr(cli, "_confirm_policy", lambda report, operation: prompts.append(report) or True)
    result = CliRunner().invoke(cli.app, ["draft", "send", "--yes", "--id", "draft"])
    assert result.exit_code == 0
    assert len(prompts) == 1 and "test reason" in prompts[0]
    assert len(server.writes) == 1


def test_throttled_send_rechecks_before_retry(server, monkeypatch):
    from urllib.error import HTTPError

    configure(rule("pre-send", ["recipients", "encrypted"]))
    attempts = []

    def throttle(request, timeout):
        attempts.append(request.full_url)
        raise HTTPError(request.full_url, 429, "Throttled", {}, None)

    monkeypatch.setattr(graph, "post_empty", ORIGINAL_POST_EMPTY)
    monkeypatch.setattr(graph.request, "urlopen", throttle)
    def during_backoff(delay):
        server.message.update(changeKey="two", bccRecipients=[EXTERNAL])

    monkeypatch.setattr(graph, "time", SimpleNamespace(sleep=during_backoff))
    with pytest.raises(policy.PolicyError, match="BLOCK"):
        drafts.send_draft("draft")
    assert len(attempts) == 1


def test_incomplete_recipients_or_missing_change_key_never_pass(server, tmp_path):
    configure(checker(tmp_path, event="pre-send"))
    del server.message["bccRecipients"]
    with pytest.raises(policy.PolicyError, match="unavailable fields: recipients"):
        drafts.send_draft("draft")
    del server.message["changeKey"]
    with pytest.raises(policy.PolicyError, match="draft revision"):
        drafts.send_draft("draft")
    assert not server.writes


def test_policy_on_large_upload_uses_checked_content(server, tmp_path, monkeypatch):
    configure(checker(tmp_path, fields=["files"], code="""
assert Path(request['attachments'][0]['path']).read_bytes() == b'approved'
"""))
    path = tmp_path / "large.bin"
    path.write_bytes(b"approved")
    uploaded = []
    monkeypatch.setattr(drafts, "MAX_SIMPLE_ATTACHMENT_BYTES", 1)
    monkeypatch.setattr(drafts, "UPLOAD_CHUNK_BYTES", 3)
    def start_upload(*args):
        path.write_bytes(b"replaced")
        return "https://upload.example.invalid"

    monkeypatch.setattr(drafts, "_create_upload_session", start_upload)
    monkeypatch.setattr(graph, "put_bytes", lambda url, data, headers: uploaded.append(data))
    drafts.create_draft(draft(path))
    assert b"".join(uploaded) == b"approved"


@pytest.mark.parametrize("blocked", ["plain", "html"])
def test_each_body_variant_can_stop_delivery(server, tmp_path, blocked):
    message = EmailMessage()
    message.set_content("Prüfen" if blocked == "plain" else "OK", charset="iso-8859-1")
    message.add_alternative("<p>Prüfen</p>" if blocked == "html" else "<p>OK</p>", subtype="html")
    message.add_attachment("Other text", filename="notes.txt")
    attached = EmailMessage()
    attached.set_content("Other message")
    message.add_attachment(attached)
    server.raw = message.as_bytes()
    log = tmp_path / "checks"
    configure(
        checker(tmp_path, event="pre-send", fields=["body"], code=f"""
body = request['body']
with Path({str(log)!r}).open('a') as output:
    print(body['content_type'], file=output)
decision = 'BLOCK' if 'Prüfen' in body['content'] else 'WARN'
"""),
        checker(tmp_path, event="pre-send", name="addresses", fields=["recipients"], code=f"""
assert 'body' not in request and 'bodies' not in request
with Path({str(log)!r}).open('a') as output:
    print('addresses', file=output)
"""),
    )
    with policy.interactive(lambda prompt, operation: pytest.fail("A block takes precedence over warnings")):
        with pytest.raises(policy.PolicyError, match=f"BLOCK .* / {blocked}"):
            drafts.send_draft("draft")
    assert log.read_text().splitlines() == ["plain", "html", "addresses"]
    assert not server.writes


def test_all_body_warnings_share_one_prompt_and_one_send(server, tmp_path):
    message = EmailMessage()
    message.set_content("First")
    message.add_alternative("<p>Second</p>", subtype="html")
    server.raw = message.as_bytes()
    configure(checker(tmp_path, "WARN", event="pre-send", fields=["body"]))
    prompts = []
    with policy.interactive(lambda prompt, operation: prompts.append(prompt) or True):
        drafts.send_draft("draft")
    assert len(prompts) == 1
    assert "check / plain" in prompts[0] and "check / html" in prompts[0]
    assert len(server.writes) == 1


def test_missing_body_does_not_skip_required_rule(server, tmp_path):
    message = EmailMessage()
    message.add_attachment("Only an attachment", filename="notes.txt")
    server.raw = message.as_bytes()
    configure(checker(tmp_path, event="pre-send", fields=["body"]))
    with pytest.raises(policy.PolicyError, match="unavailable fields: body"):
        drafts.send_draft("draft")
    assert not server.writes


def test_slow_policy_status_once_per_check_before_prompt(server, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "interactive_terminal", lambda: True)
    configure(
        checker(tmp_path, "WARN", name="upload", code="time.sleep(0.65)"),
        checker(tmp_path, "ALLOW", name="extra"),
        checker(tmp_path, "WARN", name="delivery", event="pre-send", code="time.sleep(0.65)"),
    )
    result = CliRunner().invoke(cli.app, [
        "send", "--yes", "--to", "one@example.invalid", "--subject", "Example", "--body", "Hello",
    ], input="y\ny\n")
    assert result.exit_code == 0, result.output
    message = "Running policy checks..."
    _, upload, send = result.output.split(message)
    assert "WARN [upload]" in upload and "Upload draft anyway?" in upload
    assert "WARN [delivery]" in send and "Send message anyway?" in send
    assert len(server.writes) == 2


@pytest.mark.parametrize("mode", ["fast", "off", "redirected", "json"])
def test_quiet_policy_checks(server, monkeypatch, mode):
    monkeypatch.setattr(cli, "interactive_terminal", lambda: mode != "redirected")
    if mode != "off":
        configure(rule())
    monkeypatch.setattr(policy, "_invoke", lambda *args: ("ALLOW", "ok"))
    if mode != "fast":
        monkeypatch.setattr(cli, "_policy_status", lambda: pytest.fail("unexpected status timer"))
    args = ["draft", "create", "--to", "one@example.invalid", "--subject", "Example", "--body", "Hello"]
    if mode == "json":
        args.append("--json")
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Running policy checks..." not in result.output
    assert len(server.writes) == 1
