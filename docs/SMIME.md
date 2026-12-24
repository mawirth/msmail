# S/MIME

`msmail` uses OpenSSL for S/MIME operations. The important safety property is
that encrypted outgoing mail is assembled and encrypted locally before a draft
is created in Microsoft Graph.

## Local Material

Account-scoped S/MIME material lives under:

```text
~/.local/share/msmail/accounts/<email>/smime/
  own-cert.pem
  own-key.pem
  ca-bundle.pem
  trusted-ca.pem       # optional additional trust anchors
  own-fullchain.p12
  recipients/
    alice@example.com.pem
```

The repository must never contain private keys, token caches, recipient
certificates or decrypted message files.

## Setup

Configure the account certificate and private key:

```sh
msmail smime setup \
  --cert own-cert.pem \
  --key own-key.pem \
  --ca-bundle ca-bundle.pem \
  --account user@example.com
```

Check status:

```sh
msmail smime status --account user@example.com
msmail smime test-sign --account user@example.com
```

Import recipient certificates:

```sh
msmail smime import-recipient --cert alice.pem --email alice@example.com
```

The certificate must contain the recipient address and the E-mail Protection
extended key usage. Use `--email` to select one of several embedded addresses.
Before encryption, msmail checks the certificate it will pass to OpenSSL.
Existing certificate filenames continue to work when the address matches.
If two addresses shared an old filename, import the certificate for each
address again. New imports store them separately.

Encryption always includes `own-cert.pem`, so the sender can decrypt the draft
and sent copy. This adds a cryptographic recipient only, not another mail recipient.

## Outgoing Mail

S/MIME drafts created with `--sign` or `--encrypt` are complete MIME drafts.
They can be read, sent or deleted, but they cannot be edited with
`msmail draft edit`. Review long messages as normal drafts before creating the
signed or encrypted final draft.

When encrypting, keep Bcc empty. A shared S/MIME envelope exposes certificate
identifiers that can identify blind recipients. Create a separate encrypted
message addressed to each blind recipient. This applies to new messages,
replies and forwards. Signing alone supports Bcc.

Signed draft:

```sh
msmail draft create --to alice@example.com --subject "Signed" --body "Hi" --sign
```

Encrypted draft:

```sh
msmail draft create --to alice@example.com --subject "Encrypted" --body "Hi" --encrypt
```

Signed and encrypted draft:

```sh
msmail draft create --to alice@example.com --subject "Both" --body "Hi" --sign --encrypt
```

With attachments:

```sh
msmail draft create \
  --to alice@example.com \
  --subject "Report" \
  --body "Attached." \
  --attach report.pdf \
  --sign \
  --encrypt
```

For `--sign` or `--encrypt`, msmail embeds attachments in the local MIME
entity before signing or encryption. Graph receives one MIME draft.
See [draft attachments](DRAFTS.md#attachments) for size limits.

Reply and forward can also be signed/encrypted:

```sh
msmail reply 1 --body "Thanks." --sign --encrypt
msmail forward 1 --to alice@example.com --body "FYI" --sign --encrypt
```

Current limitation: S/MIME reply/forward creates a new MIME draft with the
given body. It does not yet include quoted original content or original
attachments automatically.

## Incoming Mail

Verification uses the system trust store, the account CA bundle and any
additional anchors in `trusted-ca.pem`. You can verify without your own
private key. For [local EML files](LOCAL_EML.md), specify `--account` to
include that account's trust anchors.

Use `--attachment-details` to detect S/MIME markers.

```sh
msmail list --attachment-details
msmail read 1 --attachment-details
msmail read 1 --attachment-details --json
```

Verify a signed message:

```sh
msmail read 1 --verify-smime
```

Decrypt and verify a signed+encrypted message:

```sh
msmail read 1 --decrypt --verify-smime
```

Save attachments from an encrypted S/MIME container:

```sh
msmail save-attachments 1 --decrypt --verify-smime --to ~/Downloads
```

JSON output contains verification state and signer certificate details when
available:

```json
{
  "smime": {
    "signed": true,
    "encrypted": true,
    "decrypted": true,
    "signature_valid": true,
    "certificate_trusted": true,
    "verified": true,
    "trusted": true,
    "sender_matches": true,
    "signer_certificate": {
      "subject": "...",
      "issuer": "...",
      "not_before": "...",
      "not_after": "...",
      "emails": ["user@example.com"],
      "email_protection": true
    }
  }
}
```

`verified` means that the content signature and certificate chain verified.
`sender_matches` compares certificate email addresses with the displayed From
address; `trusted` requires both checks to succeed. A valid signature with a
different sender is displayed as a mismatch. Saving with `--verify-smime` refuses
such a message. The flag also works without `--decrypt` on signed-only messages.

## Exporting .eml Files

Use the same export command for signed, encrypted or signed-and-encrypted mail:

```sh
msmail export 1 --to message.eml
msmail export --id AAMkAG... --to message.eml --account you@example.com
```

The complete MIME content returned by Graph is saved unchanged, including
attachments and S/MIME containers:

- Signed messages retain their signature for verification in an S/MIME-capable
  mail client. Export itself does not verify the signature or establish trust.
- Encrypted messages remain encrypted. Opening them requires a recipient's
  matching certificate and private key in the mail client.
- Signed-and-encrypted messages retain both protections. The mail client can
  decrypt the message and then verify its signature.

Export does not need your local S/MIME key and does not offer `--decrypt` or
`--verify-smime`. To decrypt or verify within msmail, use `read` with those flags.
Existing files are preserved unless you explicitly pass `--overwrite`.

Exported files can be read offline with `msmail read --file message.eml`.
`--verify-smime` and `--decrypt --account you@example.com` work on these files
without Graph authentication. JSON now also distinguishes `signature_valid`
from `certificate_trusted`; `verified` and `trusted` retain their existing
meaning. See [LOCAL_EML.md](LOCAL_EML.md) for examples and the state definitions.

## Temporary Files

OpenSSL operations use private directories in the system temporary directory.
Normal reading, verification, decryption and draft creation remove their working
directories after use. An explicit `--output-dir` and `smime test-sign` keep their
outputs for inspection. Use a private `TMPDIR` if needed; see [SECURITY.md](SECURITY.md).
