# msmail

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](https://www.python.org/)

A command-line mail client for Outlook.com and Microsoft 365. Read mail,
prepare drafts, save attachments and export messages through Microsoft
Graph. Read archived EML files offline. Use JSON for scripts and OpenSSL
for S/MIME.

[Install](#install) · [Quickstart](#quickstart) · [Read](#reading-mail) · [Write](#writing-mail) · [Automate](#automation) · [Troubleshoot](#troubleshooting) · [All guides](docs/README.md)

```console
$ msmail list --attachment-details
  # UASE Date             From               Subject
  1 **-- 2026-07-29 09:14 Alice              Monthly report
  2 *-*- 2026-07-29 08:02 Bob                Re: Meeting notes
  3 ---- 2026-07-28 22:41 CI Pipeline        Build passed
```

The four flags indicate **U**nread, **A**ttachments, S/MIME **S**igned and
S/MIME **E**ncrypted. A plain `msmail list` skips attachment inspection for
speed. In that case `A` reflects Graph's attachment flag and the S/MIME flags
are unknown. Use `msmail read 2 --verify-smime` to check the second message.

**New in [0.1.3](CHANGELOG.md#013---2026-12-24)** · [Correct a draft in the editor](docs/DRAFTS.md#warnings-and-corrections) · [Manage existing attachments](docs/DRAFTS.md#files-already-online)

## Install

```sh
pipx install git+https://github.com/mawirth/msmail.git
msmail --help
```

You need Python 3.9 or newer, `git` on your `PATH` (pipx clones the repository)
and, for S/MIME, `openssl`.

To pin the installation to a published release, specify its tag.

```sh
pipx install git+https://github.com/mawirth/msmail.git@v0.1.3
msmail --version
```

Use `pipx upgrade msmail` for an installation from the default branch.
An installation pinned to a tag stays on that tag. Remove either installation
with `pipx uninstall msmail`. For a local checkout, see the
[development setup](docs/DEVELOPMENT.md#setup).

## Quickstart

For an archived message, start with `msmail read --file message.eml`.
For mailbox access, sign in with a device code.

```sh
msmail auth --login you@example.invalid
msmail auth --whoami
msmail list
msmail read 1
```

Replace the example address with your mailbox. Open the URL printed by
`auth --login` on any device, enter the code and approve the sign-in.
msmail caches credentials locally. Use `--account` on mailbox commands to
select another configured account.

To write a message, run `msmail draft create`. Fill in `To:`, `Subject:`
and the body below `---`. Save and close your editor. The draft is now
available in the online drafts folder. Check the listing before choosing
the number to read or send.

```sh
msmail list --folder drafts
msmail read 1
msmail draft send 1
```

## How It Works

**Drafts and delivery are separate steps.** `draft create`, `reply` and
`forward` save online drafts. `draft send` sends a saved draft. The
[direct `send` command](#automation) creates and sends in one operation.

**Numbers belong to the latest listing for that account.** `list`, `search`
and `list --more` replace the cached numbering, including with `--json`.
Each page starts at 1. `draft send`, `mark`, `move` and `delete` accept
ranges such as `1-4` or `1-3,6,9`.

**Scripts can use Graph IDs.** `--id` bypasses the list cache. For independent
pagination, use [`--page-json`](docs/PAGINATION.md).

```sh
id=$(msmail search "invoice" --json | jq -er '.[0].id') &&
  msmail read --id "$id" --json
```

## Reading Mail

```sh
msmail list                                   # focused inbox
msmail list --other                           # other inbox
msmail list --all                             # both
msmail list --folder sent                     # inbox, drafts, sent, deleted, junk
msmail list --from alice@example.invalid
msmail list --after 2026-06-01 --before 2026-07-01
msmail list --fetch 50                        # a number, 'auto' or 'all'
msmail list --json
```

`--fetch auto` fits the terminal or returns up to 25 messages when piped.
A number requests that many messages across pages. `--fetch all` continues
until the query ends or msmail reaches its 50-page safety limit.

`msmail list --more` continues the last listing with its filters. Numbers
restart at 1. To start over, run `msmail list` again. Search results use
[separate cursor pagination](docs/PAGINATION.md).

By default `read` converts HTML to text and unwraps Outlook Safe Links.

```sh
msmail read 1
msmail read --id AAMkAG...
msmail read 1 --html                # raw HTML instead of rendered text
msmail read 1 --attachment-details  # list attachment names
msmail read 1 --json
```

Use `search` to find mail and `folders` to list the folder hierarchy.

```sh
msmail search "invoice"
msmail search "from:alice@example.invalid" --fetch 10 --json
msmail folders
```

For independent pages without changing the interactive list, start with
`msmail list --all --fetch 25 --page-json` or
`msmail search "invoice" --page-json`. Pass `next_cursor` unchanged to the
same command with `--cursor` and `--page-json`. See the
[pagination contract](docs/PAGINATION.md) for examples and response fields.

## Exporting Mail

```sh
msmail export 1 --to message.eml
msmail export --id AAMkAG... --to ~/Downloads/message.eml --account you@example.invalid
msmail export 1 --to message.eml --overwrite --json
```

Export saves the bytes returned by [Graph's MIME endpoint](https://learn.microsoft.com/en-us/graph/outlook-get-mime-message)
unchanged, including headers, attachments and S/MIME containers. Exporting
does not mark the message as read, verify signatures or decrypt it.
[Read the exported file offline](#reading-local-eml-files) to do those checks.

Use a filename in an existing directory. Export writes a private temporary
file beside the destination, syncs it and publishes it atomically. An existing
file is preserved unless you specify `--overwrite`. Without that option the
filesystem must support hard links. On POSIX, new and replaced files get
owner-only permissions. `--json` reports account, message ID, absolute path
and size in bytes.

## Reading Local EML Files

```sh
msmail read --file archived.eml
msmail read --file archived.eml --json
msmail read --file archived.eml --verify-smime
msmail read --file archived.eml --decrypt --verify-smime --account you@example.invalid
```

Local reading leaves the file unchanged and uses no Graph login or list
cache. `--account` selects local keys and certificates only. It is required
for decryption. Without it, verification uses the system trust store.

Local JSON sets `id`, `account` and `received_date_time` to `null`. The Date
header describes the sender's date. `rendered_body` contains printable text
even with `--html --json`. See [local EML fields and S/MIME states](docs/LOCAL_EML.md).

## Writing Mail

```sh
msmail draft create
msmail draft create --edit --to reader@example.invalid --subject "Report"
msmail draft create --to reader@example.invalid --subject "Status" --body "Done."
msmail draft create --file message.txt
msmail reply 1 --body "Thanks."
msmail forward 1 --to reader@example.invalid --body "FYI"
```

`draft create` opens `$EDITOR` (default `nvim`) when you provide no message
fields. Use `--edit` to open a prefilled message. For `Cc:` and `Bcc:`,
use the editor or a [compose file](docs/DRAFTS.md#compose-files).
`draft create --file` takes a UTF-8 compose file, distinct from an EML archive.

| For draft 1 in the latest listing | Command |
| --- | --- |
| Review the message and attachments | `msmail read 1 --attachment-details` |
| Edit the message or add files | `msmail draft edit 1` |
| Select an online attachment to remove | `msmail draft remove-attachment 1` |
| Send after confirmation | `msmail draft send 1` |
| Delete after confirmation | `msmail draft delete 1` |

In the draft editor, press Enter after a validation error to correct the
same file. After a declined upload warning, the editor reopens automatically.
Discarding local edits keeps any existing online draft.

See the [draft guide](docs/DRAFTS.md) for signatures, HTML, `:cq`,
[interrupted uploads](docs/DRAFTS.md#interrupted-uploads-and-recovery)
and unattended commands.

## Attachments

```sh
msmail draft create --to reader@example.invalid --subject "Report" --body "See files." -a a.pdf -a b.xlsx
msmail save-attachments 1 --to ~/Downloads
msmail save-attachments --id AAMkAG... --to ~/Downloads --inline
msmail save-attachments 1 --decrypt --verify-smime --to ~/Downloads
```

In `draft edit`, use `Attach:` for new local paths. Numbered comments show
files already online. Editing those comments leaves the files in place.
To remove one, use [`draft remove-attachment`](docs/DRAFTS.md#files-already-online).

Saving follows all attachment pages and includes empty files. Inline images
require `--inline`, including when using `--decrypt` or `--verify-smime`.
Existing files are preserved using numbered filenames unless `--overwrite` is
specified. Each file is published atomically with owner-only permissions on
POSIX, including decrypted attachments. Saving without `--overwrite` requires a
destination filesystem that supports hard links. S/MIME containers are skipped.

## Managing Messages

```sh
msmail mark 1 --read
msmail mark 1-5,8 --unread
msmail move 1 --folder junk
msmail move 15-20,1-5,7 --folder deleted
msmail move --id AAMkAG... --folder-id AQMk...
msmail delete 1
msmail delete 1-4 --yes
```

Folder aliases include `inbox`, `drafts`, `sent`, `deleted` and `junk`.
To move a message to another folder, pass `--folder-id` with an ID from
`msmail folders`. By default `move` and `delete` preview the selection and
ask for confirmation. `mark` applies directly.

## S/MIME

[Set up certificates](docs/SMIME.md#setup) before signing, encrypting or
decrypting. To verify a signature, you only need trust anchors.

```sh
msmail smime status
msmail draft create --to reader@example.invalid --subject "Report" --body "Hi" --sign --encrypt
msmail read 1 --verify-smime
msmail read 1 --decrypt --verify-smime --json
```

Encrypted messages include your own certificate so you can read sent copies.
Leave Bcc empty. A shared encrypted message can expose recipient identifiers.
Send a separate encrypted message to each blind recipient. Recreate any
unsent encrypted Bcc drafts made with older versions.

Verification checks the signature, certificate chain and sender address.
A sender mismatch prevents saving attachments with `--verify-smime`.
See [S/MIME setup, verification and JSON](docs/SMIME.md).

## Local outgoing mail policies

Optional local programs can check text and new attachments before upload,
then inspect the saved draft before sending. A warning needs separate approval
for each step, even with `--yes`. Declining a send warning keeps the draft.
Blocks cannot be approved. With `--json` or redirected streams, warnings
stop the operation without prompting.

See [warning prompts](docs/DRAFTS.md#warnings-and-corrections),
[policy configuration and protocol](docs/POLICY.md) and the
[example recipient rule](examples/recipient_policy.py).

## Automation

`send` never opens an editor. Use `--yes --json` for unattended sending.

```sh
msmail send \
  --to admin@example.invalid \
  --subject "Backup report" \
  --body-file /path/to/message.txt \
  --account sender@example.invalid \
  --no-signature \
  --yes \
  --json
```

If Graph creates the draft but sending fails, the error carries the retained
draft ID so you can inspect it. Compose files, Cc/Bcc, repeated `--attach`, HTML
and S/MIME all work here too.

For a headless machine, run `auth --login` once as the same operating-system
user that will later run the job. The browser step can happen on another
computer. Tokens are then renewed silently from the local cache.

## Troubleshooting

Run `msmail doctor` to check the active account, token, Graph connection,
OpenSSL, S/MIME files and temporary storage. Missing text and HTML signatures
are informational. Missing OpenSSL or account S/MIME files produce a nonzero
exit status even if ordinary mail works. Use `msmail doctor --json` in scripts.

**The sign-in is refused, or approval never appears.** On Microsoft 365 the
requested permissions may need administrator approval for your tenant. msmail
asks for `Mail.ReadWrite`, `Mail.Send` and `User.Read`. Updating msmail leaves
previously granted permissions in place. If your organisation blocks the
default client, register your own application and set `MSMAIL_CLIENT_ID`.

```sh
MSMAIL_CLIENT_ID="<client-id>" msmail auth --login you@example.invalid
```

**"No token cache entry"** means the cached token for that account is gone. Run
`msmail auth --login <email>` again.

**"No last list found"** means there is no cached numbering yet. Run `msmail
list` or `msmail search`, then use the numbers from it.

**A mail operation succeeded but its list cache could not be updated.** The
mailbox change has already completed. Run `msmail list` to refresh local
numbering. Do not repeat the operation just to repair the cache.

**A batch stopped or only some messages were sent.** Check completed IDs
before retrying. `draft send` continues past individual policy refusals.
A transport failure stops the batch. Operational errors use exit status 1
and stderr. Argument usage errors use status 2.

**A signature does not verify.** Check the signature status, certificate
chain and sender address separately. See [incoming S/MIME](docs/SMIME.md#incoming-mail)
before changing your trust store.

**The editor does not open.** Set `EDITOR` to an installed editor. The default is `nvim`.

**The draft is missing in Outlook.** Compare `msmail auth --whoami` with the
account shown in Outlook. If you used `--account`, check that mailbox's drafts
folder. After an [interrupted upload](docs/DRAFTS.md#interrupted-uploads-and-recovery),
inspect the online draft before trying again.

To end the active session, use `auth --logout`.

```sh
msmail auth --whoami
msmail auth --logout        # drops the token and the cached list
```

## Status

See the [changelog](CHANGELOG.md) for released versions and pending changes.

The current release has these limitations.

- S/MIME drafts created with `--sign` or `--encrypt` are complete MIME messages.
  They can be read, sent and deleted, but not edited with `draft edit`. Write
  and review the text first, then create the signed draft.
- S/MIME reply and forward do not yet quote the original message or carry its
  attachments over.
- Encrypted mail is uploaded as one MIME message, so very large encrypted
  payloads depend on what Graph accepts as a draft.
- `list --more` only pages forward. To get back to an earlier page, list again.
- Interactive `search` results cannot be continued with `list --more`. Use
  `search --page-json` and its cursor for independent pagination. Graph paging
  can change between requests as the mailbox changes.

## Development

I use OpenAI Codex to help write and review code, test changes and keep the
documentation up to date.

[Setup and tests](docs/DEVELOPMENT.md) · [Release checklist](docs/RELEASE.md) · [Open items](docs/TODO.md)

## Security

msmail stores account profiles, cached tokens, message listings and S/MIME
material under `~/.local/share/msmail`. Temporary editor files can contain
plaintext even when encryption is planned. Keep credentials, recovery files
and exported mail private. See [security and local storage](docs/SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).

The project began as a portable Python successor to a PowerShell prototype
called `psmail`.
