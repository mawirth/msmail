# Writing and managing drafts

[Quickstart](../README.md#quickstart) · [Attachments](#attachments) · [Warnings](#warnings-and-corrections) · [Recovery](#interrupted-uploads-and-recovery) · [Automation](#automation)

`msmail draft create`, `reply` and `forward` save an online draft. You can
review it in msmail or Outlook before sending. Use `msmail auth --whoami` to
check the active account. To work in another mailbox, pass the same
`--account` to each command.

## Create and review a draft

Open a blank message with `msmail draft create`. To start with some fields
filled in, pass `--edit` along with the initial values.

```sh
msmail draft create --edit --to reader@example.invalid --subject "Report"
```

Save the file and exit the editor to upload. Once the draft is saved, list
the drafts folder and find the subject you just entered.

```sh
msmail list --folder drafts
msmail read 1 --attachment-details
msmail draft edit 1
```

Here `1` is the draft's row in the latest listing for this account. Replace
it with the row you checked. Listing or searching again changes the numbering.
You can also use `--id "<draft-id>"` instead of a number.

`draft edit` preserves the body format. An HTML draft opens as raw HTML.
Existing [S/MIME drafts](SMIME.md#outgoing-mail) cannot be edited or have
attachments removed. Choose `--sign` or `--encrypt` when creating the final
message. Encrypted messages require an empty Bcc list.

## Compose files

The editor uses `$EDITOR`, defaulting to `nvim`. The same UTF-8 format works
with `msmail draft create --file message.txt` and `msmail send --file message.txt`.
These are compose files. For an archived MIME message, use
[`read --file message.eml`](LOCAL_EML.md).

```text
To: reader@example.invalid
Cc:
Bcc:
Subject: Monthly report
Attach: report.pdf
Sign: no
Encrypt: no

---
Here is the report for this month.
```

- Include at least one `To:` address, a subject, the `---` separator and a
  nonempty body. Separate multiple addresses with commas or semicolons.
- Set `Cc:` and `Bcc:` in the editor or compose file. Only direct `send` and
  `forward` also accept `--cc` and `--bcc` as options.
- Use `--html` for an HTML body. The command-line flags `--sign` and `--encrypt`
  enable the corresponding protection even if the header says `no`.
- `--file` supplies the entire message. Do not combine it with `--edit`,
  recipient, subject, body or attachment options. `--body-file` supplies
  just the body and replaces `--body`.
- Account signatures come from `signature.txt` or `signature.html` in the
  [account directory](DEVELOPMENT.md#state-model). For HTML, msmail converts
  the text signature if the HTML signature is missing. Use `--no-signature`
  to omit it. Creation adds the signature to the outgoing copy. Editing an
  existing draft leaves its signature in the body.

## Attachments

For new files, repeat `--attach` (short form `-a`) or add `Attach:` lines
in the editor. Relative paths start at the directory where you ran msmail.

```sh
msmail draft create --to reader@example.invalid --subject "Report" \
  --body "Both files are attached." -a report.pdf -a data.csv
```

In a compose file, use a JSON array to preserve commas and semicolons in
filenames. The editor template uses this format for prefilled paths.

```text
Attach: ["report,final.pdf", "data;2026.csv"]
```

Ordinary drafts use upload sessions for files larger than 3 MiB. msmail
accepts files up to 150 MiB each. Signed or encrypted drafts embed all
files in a single MIME message, so the server's message size limit also
applies.

### Files already online

`draft edit` lists existing attachments as comments above the body.

```text
Attach:
# Already attached online (use msmail draft remove-attachment to remove):
# 1. report.pdf (2.0 KiB)
# 2. logo.png (814 bytes, inline)
```

Changing the comments has no effect on the online files. Leave `Attach:`
empty to keep the current files without adding new ones.

To remove a file from **draft 1**, run `msmail draft remove-attachment 1`.
Choose the **attachment number** from the fresh list and confirm the filename
and size. Enter or `0` cancels selection. The order can change between commands.

For incoming files, see [saving attachments](../README.md#attachments).

## Warnings and corrections

The correction loop is available in a terminal for `draft create`,
`draft create --edit` and `draft edit` when using the editor. Closing the
initial template unchanged cancels the operation. After a failed attempt,
saving unchanged retries it. Every attempt runs the checks again.

- **Missing fields, unavailable files, blocked checks or a rejected upload**
  show the reason. Press Enter to edit the same file or `d` and confirm to
  discard local changes. A block cannot be approved.
- **Warnings** ask for approval of the current step only. The table below
  shows what happens on `N` or Enter. A declined upload returns straight to
  the draft editor without an extra prompt.
- **Neovim cancellation** with `:cq` returns a nonzero exit status. msmail
  asks `Discard local changes? (y/N)` for any such exit. Type `y` to discard
  or press Enter to reopen the last saved file. Unsaved editor changes cannot
  be recovered by msmail.

| Warning | On `N` or Enter |
| --- | --- |
| `Upload draft anyway? (y/N)` | Reopen the editor without uploading. |
| `Upload changes to this draft anyway? (y/N)` | Reopen the editor without changing the saved draft. |
| `Send message anyway? (y/N)` | Keep the saved draft and cancel sending. |

Outside the correction loop a refusal stops that operation. `--yes` skips
ordinary confirmation prompts. With `--json` or redirected streams,
warnings stop the operation without asking. See [policy configuration](POLICY.md).

## Interrupted uploads and recovery

A draft can already exist online when an attachment upload fails. Discarding
local changes leaves that draft and any uploaded files in place. It does
not undo an earlier successful save.

1. If offered a retry, keep previously uploaded files unchanged in the
   `Attach:` lines. msmail checks the online draft and skips files already
   uploaded in this session.
2. If msmail cannot confirm the result or the online draft changed, check
   `msmail list --folder drafts` and inspect the draft and attachments before
   trying again. Reuse an existing draft with `draft edit` where possible.
3. After an interruption or uncertain result, msmail may report a private
   plaintext file. Review it before reuse. `draft create --file` creates a
   **new** draft. Check the original account, HTML, signature and S/MIME
   options and remove the recovery file when finished.

msmail removes its editor file after success, an unchanged initial template
or confirmed discard. Files supplied by the user, including `--file` and
local attachments, stay in place. See [temporary files](SECURITY.md#editor-files).

## Reply and forward

```sh
msmail reply 1 --body "Thanks."
msmail reply 1 --all --body-file reply.txt
msmail forward 1 --to reader@example.invalid --body "FYI"
```

These commands create drafts. They use a separate editor without the draft
correction loop. A retained file can be reused with the same command and
`--file`. A forward needs a `To:` address. Signed or encrypted replies and
forwards omit the original text and attachments.

## Send or delete

After checking the selected draft, choose one action.

| Action | Command |
| --- | --- |
| Send one draft | `msmail draft send 1` |
| Send a range | `msmail draft send 1-3` |
| Delete one draft | `msmail draft delete 1` |

All three ask for confirmation unless you pass `--yes`. For a batch, a
policy refusal leaves that draft unsent and processing continues. A transport
failure stops the remaining sends. Check the reported IDs before retrying.

## Automation

Use direct options or a compose file for unattended creation. Capture the
Graph ID from `--json`. Use the same mailbox for subsequent commands.

```sh
msmail draft create --to reader@example.invalid --subject "Status" --body-file body.txt --json
msmail read --id "<draft-id>" --attachment-details --json
```

For removal, use the attachment's `id` in `attachments`. If a draft contains
only inline images, the mailbox reader may omit them. Use interactive removal
to see the current list. Unattended removal needs both IDs and `--yes`.

```sh
msmail draft remove-attachment --id "<draft-id>" --attachment-id "<attachment-id>" --yes --json
```

`msmail draft send --id "<draft-id>" --yes` sends a saved draft. For an
immediate create-and-send operation, see [direct sending](../README.md#automation).
