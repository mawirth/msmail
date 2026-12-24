# Local outgoing mail policies

msmail can run trusted local programs before uploading changes and before
sending each saved draft. These checks cover msmail on this machine. Outlook,
other clients and other computers can still send mail independently.

In an interactive terminal, a check lasting longer than half a second prints
`Running policy checks...` once per step on stderr. Fast checks, `--json`
and redirected streams skip this status line.

For the prompts and what happens when you decline, see
[Warnings and corrections](DRAFTS.md#warnings-and-corrections).

## Configuration

Create `~/.config/msmail/policy.json` or use `$XDG_CONFIG_HOME/msmail/policy.json`
when XDG_CONFIG_HOME is set. A missing file or an empty policy list disables
checks. A malformed or unreadable configuration stops the operation. On POSIX,
the file must be a regular file owned by you or root. The same ownership
requirement applies to its directory. Keep both free of group and other write
permissions. Use directory mode 0700 and file mode 0600.

The [example program](../examples/recipient_policy.py) requires encryption for
addresses outside `example.invalid`. Copy the program to a trusted location,
change the internal domain, and use absolute paths for the interpreter and script.
Omit `account` to apply the rule to all accounts.

```json
{
  "policy": [
    {
      "name": "external-encryption",
      "event": "pre-send",
      "account": "sender@example.invalid",
      "argv": ["/usr/bin/python3", "/opt/mail-checks/recipient_policy.py"],
      "fields": ["recipients", "encrypted"],
      "required": true,
      "timeout_seconds": 10
    }
  ]
}
```

Each rule has a unique name, an event, an argument list and an explicit field
list. Account matching uses the authenticated mailbox address and ignores case.
The timeout defaults to 30 seconds and must be positive and at most 3600.
Rules are required by default. Optional rules (`"required": false`) can use
`"on_error": "warn"` or `"on_error": "ignore"` instead of the default `"block"`.
An explicit BLOCK always prevents the operation.

## What each event covers

- `pre-upload` runs after formatting and appending the account signature,
  before S/MIME processing and before the first Graph write. It sees the local
  body and all newly supplied files together. For edits, existing server
  attachments stay outside this event. Graph-generated replies and forwards
  can also include server-provided content. Use `pre-send` to inspect the result.
  With upload checks enabled, msmail keeps the attachment bytes in memory,
  aborts if the source changes during inspection and uploads the inspected bytes.
- `pre-send` reads the current draft including To, Cc and Bcc from Graph.
  Requests for content or S/MIME status also fetch the current MIME message.
  After approval msmail reads the draft metadata and `changeKey` again. One
  change triggers a fresh check. Another stops the send. Throttled send retries
  also require fresh approval. A concurrent change between the last read and
  the separate Graph send request remains possible.
- Direct send passes through both events. A pre-upload refusal leaves the
  proposed changes local. A pre-send refusal leaves the saved draft available.
  For a batch, msmail continues past policy refusals and reports individual
  results. A transport failure during the send stops the remaining batch.

## Checker protocol v1

msmail invokes the argument list directly with a private temporary working
directory and a minimal environment (`PATH` and `LANG`). A checker runs with
your user permissions. Install only trusted programs. msmail supplies a single
UTF-8 JSON object on stdin. The request always includes the following context
and adds only the requested fields.

```json
{
  "version": 1,
  "event": "pre-send",
  "operation": "send",
  "rule": "external-encryption",
  "account": "sender@example.invalid",
  "context_complete": true,
  "unavailable": [],
  "recipients": {"to": ["one@example.invalid"], "cc": [], "bcc": ["two@other.invalid"]},
  "encrypted": false
}
```

Upload operations are `create`, `edit`, `reply`, `reply-all` and `forward`.
S/MIME replies and forwards use `create` because msmail builds the entire MIME
draft locally. `context_complete` is false for partial changes, including edits
and Graph-generated responses. Missing requested fields are null and appear
in `unavailable`. Even an ALLOW cannot satisfy a required rule with missing data.

| Requested field | Data |
| --- | --- |
| `sender` | Account at upload, current From or sender address at send |
| `recipients` | Object with arrays `to`, `cc`, `bcc`. Graph-generated reply recipients are unknown at upload. |
| `subject` | Subject string, unknown for Graph-generated replies and forwards at upload |
| `body` | One object with `content` and `content_type`. Plain text uses `text` at upload and `plain` at send. HTML uses `html`. |
| `attachments` | List of objects with `name`, `content_type`, `size` in bytes and hex `sha256`, including inline files at send |
| `files` | Adds a private temporary `path` to each entry of `attachments`. Copies expire when the checker exits. |
| `encrypted` | Planned encryption at upload. At send, true requires OpenSSL to recognize a CMS enveloped-data message. |
| `signed` | Planned signing at upload. At send, true requires a valid S/MIME signature. Certificate trust and sender identity are separate checks. |

At send time, each rule requesting `body` runs once for **each** plain text
and HTML body in MIME order. A block in either version stops delivery.
Warnings from all versions share a single prompt. Other requested fields
accompany each version. Rules that omit `body` run once per draft check.
Text attachments and attached messages are excluded from body checks.

For an encrypted draft the inner signature, body and files are unavailable
at send. No automatic decryption or cached approval is used. Place plaintext
checks at upload and recipient encryption checks at send. A mandatory send-time
content check will stop an opaque draft, including one created externally.
Unsupported attached messages also make the attachment list unavailable.

Write one JSON response of at most 8192 bytes to stdout and exit with status
zero. Use the same rule name and a printable reason of at most 256 characters.
The reason is displayed to the user. Keep it free of sensitive data. Checker
stderr is discarded.

```json
{"version":1,"rule":"external-encryption","decision":"BLOCK","reason":"External recipients require S/MIME encryption."}
```

- ALLOW lets the remaining checks proceed.
- WARN requires a separate affirmative terminal response. Warnings are grouped
  per event and message. A block takes precedence. With `--json` or redirected
  streams warnings stop the operation. `--yes` covers the ordinary send prompt only.
  Each save in the draft editor triggers fresh checks. Declining a warning
  before sending keeps the saved draft in the mailbox.
- BLOCK stops the operation.
- ERROR applies the configured error behavior. Missing executables, timeouts,
  invalid output, nonzero exits and unknown required data are errors.

Outside the editor, policy refusals produce diagnostics on stderr and exit
status 1, including partial batch success. Successful commands retain exit status 0.
