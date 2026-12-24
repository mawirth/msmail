# Security Notes

`msmail` handles mail, OAuth tokens, certificates and private keys. Treat a
checkout and any test machine with care.

## Never Commit

Do not commit:

- MSAL token caches.
- `~/.local/share/msmail` account state.
- Private keys.
- S/MIME certificates for private correspondents unless intentionally public.
- PKCS#12/PFX archives.
- Decrypted mail.
- `.eml` files from live mailboxes.
- Real compose files containing private content.

The `.gitignore` blocks common key and certificate extensions, but it is not a
substitute for reviewing the tree before publishing.

## Runtime State

Runtime state is outside the repository:

```text
~/.local/share/msmail/
```

On POSIX systems, `msmail` creates and repairs state directories with mode
`0700` and regular state files with mode `0600`. This includes the MSAL token
cache, profiles and list indexes. On Windows, the files rely on the current
user's inherited Windows ACLs.

Authenticate separately as the operating-system account that runs `msmail`.
Do not copy or share the MSAL token cache between hosts or service users.

Account S/MIME material is account-scoped:

```text
~/.local/share/msmail/accounts/<email>/smime/
```

Private-key files are created with restrictive permissions where `msmail`
copies them during `smime setup`.

Verifying an incoming signature uses trust anchors only and never reads the
private key. Anchors are the system default CA store, the account's own
`ca-bundle.pem` and an optional `trusted-ca.pem`. Adding a CA to
`trusted-ca.pem` means trusting it for every incoming signature on that
account, so add only anchors you would also add to the system store.

## Editor files

An interactive `draft create` or `draft edit` session uses a private temporary
directory. On POSIX, the directory has mode `0700` and the compose file has
mode `0600`. The file contains plaintext even for a message that will be
encrypted. msmail requests that Vim and Neovim disable swap, backup and
persistent undo files in these sessions. Check your editor and plugins for
other copies.

A successful save or confirmed discard removes the compose file. If input
is interrupted or an upload result is uncertain, check the reported recovery
path. Review the [online draft before retrying](DRAFTS.md#interrupted-uploads-and-recovery)
and remove any retained plaintext when you finish. Files you supplied yourself
stay under your control.

Local [policy programs](POLICY.md) run with your permissions and can receive
the plaintext and new attachments before encryption. Only configure programs
you trust. Keep credentials and mail content out of their diagnostics.

## S/MIME Cleartext

Encrypted outgoing mail is encrypted locally before the Graph draft is created.
The cleartext should not be uploaded as a normal JSON draft.

Incoming encrypted mail is decrypted locally when using:

```sh
msmail read 1 --decrypt
msmail save-attachments 1 --decrypt
```

OpenSSL helpers use private working directories in the system temporary
directory. Normal signing, verification, encryption and decryption remove
their working files after use. Set `TMPDIR` to private local storage if
needed. Exported EML files and saved attachments remain at the destination
you chose. Attachments saved with `--decrypt` contain plaintext.

`msmail smime test-sign` keeps its test files for inspection, including
when you omit `--output-dir`. It prints the paths so you can remove them
when finished.

## Reporting Vulnerabilities

Report security problems privately, through GitHub's private vulnerability
reporting: open the repository's **Security** tab and choose **Report a
vulnerability**. That creates a private advisory visible only to you and the
maintainer, so no address has to be published and nothing is disclosed while
the issue is still open.

Please do not open a normal issue for a security problem, and never put
secrets, tokens, private keys, certificates or full private message content
into any issue, pull request or advisory. A description of the problem and the
steps to reproduce it are enough; if a sample is genuinely required, redact it
first.

There is no service to attack here: `msmail` runs on your own machine against
your own mailbox. The interesting reports are therefore about the local
handling of credentials and cleartext -- token cache, private keys, decrypted
mail, temporary files -- or about a command doing something other than what it
says.

This is a pre-release project maintained by one person in their spare time.
Expect an acknowledgement rather than an immediate fix.
