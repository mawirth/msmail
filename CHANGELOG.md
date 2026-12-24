# Changelog

## 0.1.3 - 2026-12-24

- Reopen the same editor file after validation errors, policy blocks or
  confirmed upload failures in interactive `draft create` and `draft edit`.
  Recheck each attempt and reconcile interrupted attachment uploads.
- Show separate warning prompts for creation, editing and sending. Declining
  an upload warning in the draft editor returns directly to the file.
- Show `Running policy checks...` when an interactive check takes more than
  half a second.
- List online attachments as numbered comments in `draft edit`. Add
  `draft remove-attachment` for interactive selection or removal by ID.

See the [draft guide](docs/DRAFTS.md) for examples and recovery instructions.

## 0.1.2 - 2026-12-20

- Add optional local pre-upload and pre-send checks with account-specific rules,
  separate warning confirmations and per-draft results. Include a recipient
  policy example and a versioned JSON protocol. Check plain text and HTML
  alternatives separately before sending.

## 0.1.1 - 2026-12-07

- Reject Bcc when creating encrypted messages, replies or forwards. S/MIME
  recipient identifiers in a shared encrypted message can identify blind recipients.
  Recreate existing encrypted Bcc drafts as separate messages before sending.
- Add `msmail --version` for scripts and use the installed package version in
  both the CLI and `doctor`.

- Restrict Graph bearer tokens to the Microsoft Graph HTTPS endpoint and reject
  redirects on authenticated requests, including cached pagination links.
- Store S/MIME certificates separately for recipient addresses that previously
  shared a filename. Check the address and E-mail Protection usage before encryption.
- Save attachments atomically with private POSIX permissions. Concurrent saves
  without `--overwrite` claim separate filenames, including for decrypted files.
- Drop the unused `People.Read` and `Contacts.Read` permissions from sign-in requests.

- Publish EML exports atomically after writing and syncing a private temporary
  file in the destination directory. Preserve old files on write/sync failures
  and retain race-safe no-overwrite behavior; clean temporary data on failure.

- Read local EML files with `read --file`, without mailbox access or list-cache
  changes. Preserve the source bytes and report local identity/date provenance
  explicitly. Support HTML, attachment metadata, S/MIME verification and decryption.
- Provide printable local `rendered_body` without terminal controls; share MIME
  charset, body selection and SafeLinks handling with mailbox reading.
- Distinguish signature validity from certificate trust in S/MIME results, and
  display opaque signed content without implicitly trusting it.

- Add independent `list/search --page-json` pagination with opaque `--cursor`
  continuation, pinned accounts and unchanged message JSON fields. This mode
  leaves `last-list.json` untouched, validates cursor destinations and rejects
  redirects or conflicting options. Search continuation needs no repeated query.

- Add `export INDEX_OR_ID --to message.eml` to save complete MIME messages,
  including attachments and unchanged S/MIME content. Support `--id`, `--account`,
  `--json` and explicit `--overwrite`.

- Keep editor input until draft creation or update succeeds. Report the recovery
  file on authentication, network, parsing or interruption failures.
- Treat explicit `--id` values as opaque Graph IDs, including IDs containing
  hyphens or looking like numeric references.
- Follow all attachment pages when listing or saving files.
- Share Graph and MIME attachment output rules: save empty files, require
  `--inline` for embedded images, and consistently count skipped attachments.
- Send upload-session chunks with `Content-Type: application/octet-stream`.

- Report expected CLI failures consistently without tracebacks; diagnose corrupt
  account state. Operational failures use exit status 1 (usage errors remain 2).
- Keep successful mail mutations successful when local list-cache updates fail;
  warn separately and report completed IDs when a batch stops on an error.
- Clean owned S/MIME working directories even after partial file writes or
  failures while preparing verification material.
- Prefer the requested MIME body type before falling back to another alternative.
- Resolve message references locally, reuse unexpired tokens within a CLI
  invocation, and reuse delete/move previews instead of fetching messages twice.
- Share compose input validation between send and draft creation; reject
  conflicting file/direct options instead of silently ignoring them.
- Simplify draft copies and metadata mapping.

## 0.1.0 - Unreleased

- Check the S/MIME signer against the message's From address. JSON now separates
  `verified`, `sender_matches` and `trusted`; saving with `--verify-smime` requires
  both a valid trusted signature and a matching sender, including without `--decrypt`.
- Include the sender's certificate when encrypting, keeping drafts and sent
  copies decryptable without adding an extra To/Cc/Bcc recipient.
- Resolve authentication by stable MSAL identity or the stored sign-in name when
  the mailbox's primary address differs. Remove matching alias caches on logout.
- Build Graph-compliant filter/order combinations and reply/forward recipient
  payloads; preserve explicit HTML content types for replies and forwards.
- Honor `--fetch` on the final result page as well as intermediate pages.
- Render message text and metadata literally instead of interpreting Rich markup.
- Preserve percent escapes when unwrapping SafeLinks and reject lookalike hosts.
- Preserve commas, semicolons and quotes in attachment paths. Generated compose
  templates use JSON arrays; legacy comma-separated attachment lists still work.
- Reject draft-creation responses without an ID and report the retained draft ID
  if uploading an attachment fails.
- Isolate all tests from real account state and network access, and add regression
  tests using real OpenSSL with temporary synthetic certificates.

- Add Microsoft Graph device-code authentication.
- Add account-scoped local state and active-account handling.
- Add message listing, reading, searching and recursive folder listing.
- Add draft-first create/edit/send/delete workflow.
- Add reply and forward draft creation.
- Add normal and large attachment upload handling.
- Add attachment saving, including decrypted S/MIME-container attachments.
- Add move, delete and mark read/unread commands.
- Add index range support for draft send, move, delete and mark commands.
- Add per-account text and HTML signatures.
- Add S/MIME setup, recipient certificate import, sign, encrypt, decrypt and
  verify support through OpenSSL.
- Add JSON output for scriptable workflows.
- Add an explicit, non-interactive `msmail send --yes --json` workflow for
  unattended scripts and services.
- Restrict POSIX runtime directories to `0700` and runtime files, including the
  MSAL token cache, to `0600`, repairing existing state automatically.
- Fix login leaving no usable token cache when Graph reports a different
  primary address than the one used to log in.
- Remove S/MIME working directories after use, so decrypted incoming mail and
  outgoing cleartext no longer accumulate below `/tmp`.
- Skip attachment detail lookups in `delete` and `move` previews, which
  downloaded every attachment body just to print sender and subject.
- Retry throttled Graph requests (HTTP 429, 503) with `Retry-After`
  backoff, and follow `@odata.nextLink` when listing mail folders.
- Keep HTML drafts in HTML when editing them; `draft edit` converted the body
  to text and saved the draft as a plain text message.
- Classify `smime.p7m` attachments by content type instead of by name, so an
  encrypted message is no longer also reported as signed.
- Verify incoming signatures against the system CA store plus an optional
  `trusted-ca.pem`, and stop requiring an own certificate and private key for
  verification alone.
- Sanitize recipient addresses used as certificate filenames.
- Remove the cached message list, which holds body previews, on `auth
  --logout`; signatures, profile and S/MIME material are kept.
- Harden the runtime state once per process instead of on every token load.
- Add `list --more` to page forward through a listing. Each page numbers its
  messages from 1 and prints which part of the mailbox is on screen.
- Replace `--limit` with `--fetch`, which accepts a number, `auto` or `all`. A
  number is now honoured across as many Graph requests as it takes instead of
  being silently truncated at 100, and the same rule applies to `list` and
  `search`.
- Escape double quotes in `search` terms, which previously ended the search
  expression early.
- Tolerate a `last-list.json` written by an older version instead of failing
  with a traceback.
