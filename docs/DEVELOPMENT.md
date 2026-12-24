# Development

## Setup

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
```

Run the CLI from the checkout:

```sh
python -m msmail --help
msmail --help
```

## Test Commands

```sh
.venv/bin/python -m pytest
.venv/bin/python -m compileall -q src
```

All tests isolate account state in temporary directories and block live Graph
and MSAL initialization unless explicitly stubbed. S/MIME regression tests use
real OpenSSL with freshly generated synthetic certificates; these tests are
skipped when OpenSSL is unavailable. Never replace these fixtures with live keys
or token caches.

Live Microsoft Graph tests are manual for now. Use a test account or a small
set of clearly named smoke-test messages. Do not send or delete real mail while
testing unless that is the explicit purpose of the test.

## Architecture

`src/msmail/cli.py` registers Typer commands. `commands/` contains command
handlers, prompts and presentation. `core/` contains logic that can be tested
without Typer.

The root CLI group translates expected `MsmailError`, `OSError` and `ValueError`
failures into stderr diagnostics with exit status 1. Argument parsing still uses
Typer's usage errors (status 2). Keep unexpected programming errors visible.
Command handlers do not need their own copies of this error translation.

`auth.token_session()` scopes credential reuse to one CLI invocation. Accounts
are cached separately, tokens nearing expiry are reacquired, and credentials
are discarded from this in-memory scope even when a command fails. Local
reference resolution uses profile state without authenticating.

`commands/common.py` reports completed IDs when a batch stops on an error.
Successful Graph mutations are not rolled back or reported as failed merely
because local list-cache maintenance failed; refresh the list after its warning.

`commands/draft.py` runs the [interactive draft loop](DRAFTS.md)
inside `compose.draft_buffer()`. Parse the saved file on every attempt and
apply signatures to the outgoing copy. `graph.manual_writes()` disables
automatic write retries. `core/draft_upload.py` tracks the draft ID, revision,
original attachment IDs and uploaded file fingerprints within one session.
Stop on `UncertainDraft` when the result cannot be established.

One-shot editor workflows, including replies and forwards, carry a
`recovery_file`. Wrap the server operation in `compose.pending_edit()` to
remove the file on success or report it on failure. Caller-provided files
never become owned recovery files.

`core/policy.py` groups warnings and passes the operation to the CLI.
`core/drafts.py` checks outgoing content before upload. `core/send_policy.py`
checks the current saved draft before sending. See [policy events](POLICY.md#what-each-event-covers).
The draft editor tests simulate Graph, policy decisions and editor exits.

CLI `--id` options use `mail.MessageId`, a string type that bypasses local
index/range interpretation throughout nested calls. Resolved numeric references
also return opaque IDs. Keep this distinction when adding commands.

`list/search --page-json` uses `page_mode=True` and `continue_page()` to return
one complete server page without touching the last-list cache. `core/cursors.py`
owns the versioned cursor schema and strict Graph URL validation. Page requests
disable HTTP redirects. Keep the message mapping shared with interactive
commands; see [PAGINATION.md](PAGINATION.md) for the public JSON contract.

`core/attachments.py` owns shared S/MIME classification, inline filtering,
filename selection and file output. Graph adapters provide base64 text, MIME
adapters provide bytes, and unsupported attachments have `data=None`; empty
strings and empty bytes are valid files.

`core/eml.py` adapts local files to `MessageDetail`, with explicit source/date
metadata and nullable mailbox IDs/account/receipt time. `commands/read.py` then
uses the shared rendering and S/MIME output path. Do not resolve a mailbox
reference or acquire credentials for this source. Local `rendered_body` is
printable plain text even with `--html`; `body_content` retains selected markup.
`VerifyResult.signature_valid` and `certificate_trusted` supplement the existing
combined `verified`/`trusted` checks; never weaken attachment-saving trust rules.

## State Model

Runtime state is intentionally outside the repository:

```text
~/.local/share/msmail/
  auth-state.json
  accounts/<email>/
    msal-token-cache.json
    profile.json
    last-list.json
    signature.txt
    signature.html
    smime/
```

`last-list.json` is the cache used for numeric references such as `msmail read
1`. It also carries the Graph continuation cursor for `list --more`, the number
of messages before the current page, and which command produced it. Each
ordinary listing replaces the file and starts numbering at 1. `--page-json`
leaves this file alone. `draft send`, `mark`, `move` and `delete` support ranges
such as `1-4` or `15-20,1-5,7,10-12`; commands with confirmation print every
affected item before continuing. Scripts should use Graph IDs from `--json`
instead.

## Coding Notes

- Keep Graph HTTP details in `core/graph.py`.
- Keep message and folder operations in `core/mail.py`.
- Keep draft creation and outgoing MIME handling in `core/drafts.py`.
- Keep S/MIME OpenSSL calls in `core/smime.py`.
- Keep MIME parsing helpers in `core/mime.py`.
- Do not add repository-local key or token fixtures.

## Manual Smoke Tests

After authenticating:

```sh
msmail auth --whoami
msmail list --fetch 5
msmail read 1
msmail search "msmail" --fetch 3
msmail folders
```

Draft workflow:

```sh
msmail draft create \
  --to you@example.com \
  --subject "msmail smoke" \
  --body "Draft smoke." \
  --json

msmail list --folder drafts
msmail read 1
```

S/MIME workflow:

```sh
msmail smime status
msmail smime test-sign
msmail draft create \
  --to you@example.com \
  --subject "msmail signed encrypted smoke" \
  --body "S/MIME smoke." \
  --sign \
  --encrypt \
  --json
```

Send only from a reviewed draft:

```sh
msmail draft send --id AAMk... --yes
```
