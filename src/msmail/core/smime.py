from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import SMTP
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Iterator, Optional

from msmail.core import auth
from msmail.core import mime
from msmail.core.errors import MsmailError


@dataclass(frozen=True)
class SmimePaths:
    account: str
    directory: str
    cert: str
    key: str
    ca_bundle: str
    fullchain: str
    recipients_dir: str
    # Optional extra trust anchors for verifying incoming signatures. Defaults
    # to "" for callers that build SmimePaths themselves.
    trusted_ca: str = ""


@dataclass(frozen=True)
class CertificateInfo:
    subject: str
    issuer: str
    not_before: str
    not_after: str
    emails: list[str]
    email_protection: bool


@dataclass(frozen=True)
class SmimeStatus:
    account: str
    directory: str
    cert_exists: bool
    key_exists: bool
    ca_bundle_exists: bool
    fullchain_exists: bool
    recipients_dir_exists: bool
    certificate: Optional[CertificateInfo]


@dataclass(frozen=True)
class SmimeSetupResult:
    account: str
    paths: SmimePaths
    certificate: CertificateInfo


@dataclass(frozen=True)
class RecipientImportResult:
    account: str
    email: str
    path: str
    certificate: CertificateInfo


@dataclass(frozen=True)
class LocalSignVerifyResult:
    account: str
    unsigned_path: str
    signed_path: str
    verified_path: str
    verified: bool


@dataclass(frozen=True)
class VerifyResult:
    verified: bool
    signed: bool
    verified_path: str
    signer_path: str | None = None
    signer_certificate: CertificateInfo | None = None
    error: str | None = None
    data: bytes | None = None
    sender_matches: bool | None = None
    signature_valid: bool | None = None
    certificate_trusted: bool | None = None

    @property
    def trusted(self) -> bool:
        return self.verified and self.sender_matches is True


@dataclass(frozen=True)
class DecryptResult:
    decrypted: bool
    encrypted_path: str
    decrypted_path: str
    error: str | None = None
    data: bytes | None = None


def resolve_account_email(account_email: Optional[str] = None) -> str:
    return auth.resolve_account_email(account_email)


def smime_dir(account_email: str) -> Path:
    return auth.account_dir(account_email) / "smime"


def smime_paths(account_email: str) -> SmimePaths:
    directory = smime_dir(account_email)
    return SmimePaths(
        account=account_email,
        directory=str(directory),
        cert=str(directory / "own-cert.pem"),
        key=str(directory / "own-key.pem"),
        ca_bundle=str(directory / "ca-bundle.pem"),
        fullchain=str(directory / "own-fullchain.p12"),
        recipients_dir=str(directory / "recipients"),
        trusted_ca=str(directory / "trusted-ca.pem"),
    )


def _run_openssl(args: list[str]) -> str:
    try:
        result = subprocess.run(
            ["openssl"] + args,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise MsmailError("openssl not found in PATH.") from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError(f"openssl failed: {detail}")
    return result.stdout


def _run_openssl_file(args: list[str]) -> None:
    _run_openssl(args)


def certificate_info(path: str | Path) -> CertificateInfo:
    cert_path = str(path)
    metadata = _run_openssl(
        ["x509", "-in", cert_path, "-noout", "-subject", "-issuer", "-dates", "-ext", "extendedKeyUsage"]
    )
    emails_output = _run_openssl(["x509", "-in", cert_path, "-noout", "-email"])

    subject = ""
    issuer = ""
    not_before = ""
    not_after = ""
    email_protection = False
    for raw_line in metadata.splitlines():
        line = raw_line.strip()
        if line.startswith("subject="):
            subject = line.removeprefix("subject=").strip()
        elif line.startswith("issuer="):
            issuer = line.removeprefix("issuer=").strip()
        elif line.startswith("notBefore="):
            not_before = line.removeprefix("notBefore=").strip()
        elif line.startswith("notAfter="):
            not_after = line.removeprefix("notAfter=").strip()
        elif "E-mail Protection" in line:
            email_protection = True

    emails = [line.strip().lower() for line in emails_output.splitlines() if line.strip()]
    return CertificateInfo(
        subject=subject,
        issuer=issuer,
        not_before=not_before,
        not_after=not_after,
        emails=emails,
        email_protection=email_protection,
    )


def _copy_file(source: str, target: Path, mode: int) -> None:
    source_path = Path(source).expanduser()
    if not source_path.exists():
        raise ValueError(f"File not found: {source}")
    if not source_path.is_file():
        raise ValueError(f"Not a file: {source}")
    shutil.copyfile(source_path, target)
    target.chmod(mode)


def _copy_cert(source: str | Path, target: Path) -> None:
    source_path = Path(source).expanduser()
    if not source_path.exists():
        raise ValueError(f"File not found: {source}")
    if not source_path.is_file():
        raise ValueError(f"Not a file: {source}")
    shutil.copyfile(source_path, target)
    target.chmod(0o600)


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)


TEMP_PREFIX = "msmail-smime-"


def _working_dir(output_dir: Optional[str], prefix: str) -> tuple[Path, bool]:
    """Return a working directory plus whether we own it and must remove it.

    A caller-supplied `output_dir` belongs to the caller and is never removed;
    it is meant for inspecting intermediate files. Directories we create hold
    cleartext and are discarded once the bytes have been read.
    """
    if output_dir:
        directory = Path(output_dir).expanduser()
        directory.mkdir(parents=True, exist_ok=True)
        return directory, False
    return Path(tempfile.mkdtemp(prefix=prefix)), True


@contextmanager
def _managed_working_dir(
    output_dir: Optional[str], prefix: str, *, keep_on_success: bool = False,
) -> Iterator[tuple[Path, bool]]:
    """Clean owned files on every failure, including partial writes."""
    directory, owned = _working_dir(output_dir, prefix)
    try:
        yield directory, owned
    except BaseException:
        _discard(directory, owned)
        raise
    else:
        if not keep_on_success:
            _discard(directory, owned)


def discard_working_dir(directory: str | Path) -> None:
    """Remove one of our own temporary directories and the cleartext in it.

    Refuses anything that does not carry our prefix so a caller cannot delete
    an unrelated directory by passing the wrong path.
    """
    path = Path(directory)
    if not path.name.startswith(TEMP_PREFIX):
        return
    shutil.rmtree(path, ignore_errors=True)


def _discard(directory: Path, owned: bool) -> None:
    if owned:
        shutil.rmtree(directory, ignore_errors=True)


def setup(
    *,
    cert: str,
    key: str,
    ca_bundle: str,
    fullchain: Optional[str] = None,
    account_email: Optional[str] = None,
) -> SmimeSetupResult:
    account_email = resolve_account_email(account_email)
    info = certificate_info(Path(cert).expanduser())
    if account_email not in info.emails:
        raise ValueError(
            f"Certificate email does not match account {account_email}. "
            f"Certificate emails: {', '.join(info.emails) or '(none)'}"
        )
    if not info.email_protection:
        raise ValueError("Certificate is missing Extended Key Usage: E-mail Protection.")

    directory = smime_dir(account_email)
    recipients = directory / "recipients"
    _ensure_private_dir(directory)
    _ensure_private_dir(recipients)

    paths = smime_paths(account_email)
    _copy_file(cert, Path(paths.cert), 0o600)
    _copy_file(key, Path(paths.key), 0o600)
    _copy_file(ca_bundle, Path(paths.ca_bundle), 0o600)
    if fullchain:
        _copy_file(fullchain, Path(paths.fullchain), 0o600)

    return SmimeSetupResult(
        account=account_email,
        paths=paths,
        certificate=info,
    )


def _recipient_filename(email: str) -> str:
    normalized = email.strip().lower()
    # Keep simple filenames. A legacy underscore could also have meant '+' or
    # another character; reserve a separate namespace for all ambiguous names.
    if (
        normalized.isascii() and normalized == auth.account_key(normalized)
        and "_" not in normalized and len(normalized) <= 251
    ):
        return normalized
    return "%" + sha256(normalized.encode("utf-8")).hexdigest()


def import_recipient_certificate(
    *,
    cert: str,
    email: Optional[str] = None,
    account_email: Optional[str] = None,
) -> RecipientImportResult:
    account_email = resolve_account_email(account_email)
    paths = smime_paths(account_email)
    recipients_dir = Path(paths.recipients_dir)
    _ensure_private_dir(recipients_dir)

    info = certificate_info(Path(cert).expanduser())
    if not info.email_protection:
        raise ValueError("Certificate is missing Extended Key Usage: E-mail Protection.")

    target_email = (email or (info.emails[0] if info.emails else "")).strip().lower()
    if not target_email:
        raise ValueError("A recipient certificate must contain an email address.")
    if target_email not in info.emails:
        raise ValueError(
            f"Certificate email does not match recipient {target_email}. "
            f"Certificate emails: {', '.join(info.emails)}"
        )

    target = recipients_dir / f"{_recipient_filename(target_email)}.pem"
    _copy_cert(cert, target)
    return RecipientImportResult(
        account=account_email,
        email=target_email,
        path=str(target),
        certificate=info,
    )


def status(account_email: Optional[str] = None) -> SmimeStatus:
    account_email = resolve_account_email(account_email)
    paths = smime_paths(account_email)
    cert_path = Path(paths.cert)
    cert_info = certificate_info(cert_path) if cert_path.exists() else None
    return SmimeStatus(
        account=account_email,
        directory=paths.directory,
        cert_exists=cert_path.exists(),
        key_exists=Path(paths.key).exists(),
        ca_bundle_exists=Path(paths.ca_bundle).exists(),
        fullchain_exists=Path(paths.fullchain).exists(),
        recipients_dir_exists=Path(paths.recipients_dir).is_dir(),
        certificate=cert_info,
    )


def verification_material(account_email: Optional[str] = None) -> tuple[str, SmimePaths]:
    """Paths used to verify an incoming signature.

    Verifying somebody else's signature needs trust anchors, not our own
    certificate and least of all our private key, so this deliberately does not
    call require_configured.
    """
    account_email = resolve_account_email(account_email)
    return account_email, smime_paths(account_email)


def _trust_bundle(paths: SmimePaths, directory: Path) -> Optional[Path]:
    """Combine the CA material we trust for incoming signatures.

    Both the account's own CA bundle and an optional trusted-ca.pem count. The
    system default store stays active because -no-CAfile is never passed, so
    certificates from public CAs verify without any local configuration; when
    we have no local material at all, the default store is all that is used.
    """
    chunks = []
    for source in (paths.trusted_ca, paths.ca_bundle):
        if source and Path(source).is_file():
            chunks.append(Path(source).read_bytes().rstrip() + b"\n")
    if not chunks:
        return None
    bundle = directory / "trust-bundle.pem"
    bundle.write_bytes(b"".join(chunks))
    return bundle


def require_configured(account_email: Optional[str] = None) -> tuple[str, SmimePaths]:
    account_email = resolve_account_email(account_email)
    paths = smime_paths(account_email)
    missing = [
        label
        for label, value in [
            ("own certificate", paths.cert),
            ("own private key", paths.key),
            ("CA bundle", paths.ca_bundle),
        ]
        if not Path(value).exists()
    ]
    if missing:
        raise ValueError(f"S/MIME is not configured; missing: {', '.join(missing)}")
    return account_email, paths


def _candidate_recipient_paths(paths: SmimePaths, email: str) -> list[Path]:
    stems = dict.fromkeys((_recipient_filename(email), auth.account_key(email)))
    return [
        Path(paths.recipients_dir) / f"{stem}.{extension}"
        for stem in stems for extension in ("pem", "cer", "crt")
        if len(f"{stem}.{extension}".encode("utf-8")) <= 255
    ]


def recipient_certificates(
    recipients: list[str],
    directory: Path,
    *,
    account_email: Optional[str] = None,
) -> list[str]:
    account_email, paths = require_configured(account_email)
    result: list[str] = []
    missing: list[str] = []

    for recipient in sorted({address.strip().lower() for address in recipients if address.strip()}):
        if recipient == account_email:
            cert_path = paths.cert
        else:
            cert_path = ""
            for candidate in _candidate_recipient_paths(paths, recipient):
                if candidate.exists():
                    cert_path = str(candidate)
                    break
        if cert_path:
            # Validate the exact bytes that OpenSSL will use, even if the user
            # imports a replacement certificate while composing the draft.
            snapshot = directory / f"recipient-{len(result)}.pem"
            snapshot.write_bytes(Path(cert_path).read_bytes())
            info = certificate_info(snapshot)
            if recipient not in info.emails or not info.email_protection:
                raise ValueError(f"Certificate is not valid for recipient {recipient}. Re-import its S/MIME certificate.")
            result.append(str(snapshot))
        else:
            missing.append(recipient)

    if missing:
        first = missing[0]
        hint = Path(paths.recipients_dir) / f"{_recipient_filename(first)}.pem"
        raise ValueError(
            "Missing S/MIME recipient certificate for "
            f"{', '.join(missing)}. Import one with: "
            f"msmail smime import-recipient --cert <cert.pem> --email {first} "
            f"(or place it at {hint})"
        )

    return result


def build_text_mime(
    *,
    sender: str,
    to: list[str],
    subject: str,
    body: str,
) -> bytes:
    message = EmailMessage(policy=SMTP)
    message["From"] = sender
    message["To"] = ", ".join(to)
    message["Subject"] = subject
    message.set_content(body)
    return message.as_bytes(policy=SMTP)


def build_mime_message(
    *,
    sender: str,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    body: str,
    content_type: str,
    attachments: list[tuple[str, str, bytes]] | None = None,
) -> bytes:
    message = EmailMessage(policy=SMTP)
    message["From"] = sender
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    if bcc:
        message["Bcc"] = ", ".join(bcc)
    message["Subject"] = subject

    if content_type.lower() == "html":
        message.set_content(body, subtype="html")
    else:
        message.set_content(body)

    for filename, mime_type, content in attachments or []:
        maintype, _, subtype = mime_type.partition("/")
        if not maintype or not subtype:
            maintype, subtype = "application", "octet-stream"
        message.add_attachment(
            content,
            maintype=maintype,
            subtype=subtype,
            filename=filename,
        )

    return message.as_bytes(policy=SMTP)


def build_mime_entity(
    *,
    body: str,
    content_type: str,
    attachments: list[tuple[str, str, bytes]] | None = None,
) -> bytes:
    message = EmailMessage(policy=SMTP)
    if content_type.lower() == "html":
        message.set_content(body, subtype="html")
    else:
        message.set_content(body)

    for filename, mime_type, content in attachments or []:
        maintype, _, subtype = mime_type.partition("/")
        if not maintype or not subtype:
            maintype, subtype = "application", "octet-stream"
        message.add_attachment(
            content,
            maintype=maintype,
            subtype=subtype,
            filename=filename,
        )

    return message.as_bytes(policy=SMTP)


def wrap_signed_entity(
    *,
    sender: str,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    signed_entity: bytes,
) -> bytes:
    message = EmailMessage(policy=SMTP)
    message["From"] = sender
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    if bcc:
        message["Bcc"] = ", ".join(bcc)
    message["Subject"] = subject
    headers = message.as_bytes(policy=SMTP).split(b"\r\n\r\n", 1)[0]
    return headers + b"\r\n" + signed_entity


def wrap_mime_entity(
    *,
    sender: str,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    entity: bytes,
) -> bytes:
    return wrap_signed_entity(
        sender=sender,
        to=to,
        cc=cc,
        bcc=bcc,
        subject=subject,
        signed_entity=entity,
    )


def sign_mime(
    mime_bytes: bytes,
    *,
    account_email: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> tuple[str, str]:
    _account, paths = require_configured(account_email)
    # The caller reads the signed bytes and is responsible for calling
    # discard_working_dir(); unsigned.eml holds outgoing cleartext.
    with _managed_working_dir(output_dir, TEMP_PREFIX, keep_on_success=True) as (directory, owned):
        unsigned_path = directory / "unsigned.eml"
        signed_path = directory / "signed.eml"
        unsigned_path.write_bytes(mime_bytes)
        _run_openssl_file(
            [
                "smime",
                "-sign",
                "-in",
                str(unsigned_path),
                "-signer",
                paths.cert,
                "-inkey",
                paths.key,
                "-certfile",
                paths.ca_bundle,
                "-out",
                str(signed_path),
                "-outform",
                "SMIME",
            ]
        )
        return str(unsigned_path), str(signed_path)


def encrypt_mime(
    mime_bytes: bytes,
    *,
    recipients: list[str],
    account_email: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> tuple[str, str]:
    account_email, _paths = require_configured(account_email)
    # Keep the sender's draft and sent copy decryptable without adding a mail
    # recipient to the outer To/Cc/Bcc headers.
    # The caller reads the encrypted bytes and is responsible for calling
    # discard_working_dir(); clear.eml holds outgoing cleartext.
    with _managed_working_dir(output_dir, TEMP_PREFIX, keep_on_success=True) as (directory, owned):
        clear_path = directory / "clear.eml"
        encrypted_path = directory / "encrypted.eml"
        with tempfile.TemporaryDirectory(dir=directory) as certificates:
            certs = recipient_certificates(
                recipients + [account_email], Path(certificates), account_email=account_email,
            )
            clear_path.write_bytes(mime_bytes)
            _run_openssl_file(
                [
                    "smime",
                    "-encrypt",
                    "-aes256",
                    "-in",
                    str(clear_path),
                    "-out",
                    str(encrypted_path),
                    "-outform",
                    "SMIME",
                    *certs,
                ]
            )
        return str(clear_path), str(encrypted_path)


def decrypt_mime_bytes(
    mime_bytes: bytes,
    *,
    account_email: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> DecryptResult:
    _account, paths = require_configured(account_email)
    with _managed_working_dir(output_dir, TEMP_PREFIX + "decrypt-") as (directory, owned):
        encrypted_path = directory / "encrypted.eml"
        decrypted_path = directory / "decrypted.eml"
        # Paths are only reported back when the caller owns the directory; our own
        # temporary directory is gone by the time this returns.
        reported_encrypted = "" if owned else str(encrypted_path)
        reported_decrypted = "" if owned else str(decrypted_path)
        encrypted_path.write_bytes(mime_bytes)
        try:
            _run_openssl_file(
                [
                    "smime",
                    "-decrypt",
                    "-in",
                    str(encrypted_path),
                    "-recip",
                    paths.cert,
                    "-inkey",
                    paths.key,
                    "-out",
                    str(decrypted_path),
                ]
            )
        except ValueError as exc:
            return DecryptResult(
                decrypted=False,
                encrypted_path=reported_encrypted,
                decrypted_path=reported_decrypted,
                error=str(exc),
            )
        return DecryptResult(
            decrypted=True,
            encrypted_path=reported_encrypted,
            decrypted_path=reported_decrypted,
            data=decrypted_path.read_bytes(),
        )


def verify_signed_mime(
    signed_path: str,
    *,
    account_email: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> str:
    _account, paths = require_configured(account_email)
    directory = Path(output_dir).expanduser() if output_dir else Path(signed_path).parent
    directory.mkdir(parents=True, exist_ok=True)
    verified_path = directory / "verified.eml"
    _run_openssl_file(
        [
            "smime",
            "-verify",
            "-in",
            str(Path(signed_path).expanduser()),
            "-CAfile",
            paths.ca_bundle,
            "-out",
            str(verified_path),
        ]
    )
    return str(verified_path)


def extract_signed_content(mime_bytes: bytes) -> bytes:
    """Unpack an opaque signature for display, without asserting validity/trust."""
    with _managed_working_dir(None, TEMP_PREFIX + "extract-") as (directory, _owned):
        source = directory / "signed.eml"
        target = directory / "content.eml"
        source.write_bytes(mime_bytes)
        _run_openssl_file([
            "smime", "-verify", "-nosigs", "-noverify",
            "-in", str(source), "-out", str(target),
        ])
        return target.read_bytes()


def verify_signed_mime_bytes(
    mime_bytes: bytes,
    *,
    account_email: Optional[str] = None,
    output_dir: Optional[str] = None,
    expected_sender: Optional[str] = None,
    system_trust_only: bool = False,
) -> VerifyResult:
    paths = None if system_trust_only else verification_material(account_email)[1]
    with _managed_working_dir(output_dir, TEMP_PREFIX + "verify-") as (directory, owned):
        signed_path = directory / "incoming.eml"
        verified_path = directory / "verified.eml"
        signer_path = directory / "signer.pem"
        signed_path.write_bytes(mime_bytes)
        trust_bundle = _trust_bundle(paths, directory) if paths is not None else None
        trust_arguments = ["-CAfile", str(trust_bundle)] if trust_bundle else []

        def reported_signer() -> str | None:
            if owned or not signer_path.exists():
                return None
            return str(signer_path)

        reported_verified = "" if owned else str(verified_path)
        verified = True
        verification_error = None
        arguments = [
            "smime", "-verify", "-in", str(signed_path),
            "-signer", str(signer_path), "-out", str(verified_path),
        ]
        try:
            _run_openssl_file(arguments + trust_arguments)
        except ValueError as exc:
            verified = False
            verification_error = str(exc)
            # Distinguish a valid signature with an untrusted certificate from
            # damaged content. -noverify skips certificate trust, never signatures.
            try:
                _run_openssl_file(arguments + ["-noverify"])
            except ValueError:
                signed, _encrypted = mime.smime_flags(mime.parse_message(mime_bytes))
                return VerifyResult(
                    verified=False, signed=bool(signed),
                    signature_valid=False if signed else None,
                    verified_path=reported_verified, signer_path=reported_signer(),
                    error=verification_error,
                )

        # Read the signer certificate before the directory is discarded.
        signer_info = certificate_info(signer_path) if signer_path.exists() else None
        sender_matches = None
        sender_error = None
        if expected_sender is not None:
            sender = expected_sender.strip().lower()
            sender_matches = bool(sender and signer_info and sender in
                                  [email.strip().lower() for email in signer_info.emails])
            if not sender_matches:
                sender_error = "S/MIME signer certificate does not match the message's From address."
        return VerifyResult(
            verified=verified,
            signed=True,
            verified_path=reported_verified,
            signer_path=reported_signer(),
            signer_certificate=signer_info,
            data=verified_path.read_bytes(),
            sender_matches=sender_matches,
            error=verification_error or sender_error,
            signature_valid=True,
            certificate_trusted=verified,
        )


def local_sign_verify_smoke(
    *,
    account_email: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> LocalSignVerifyResult:
    account_email, _paths = require_configured(account_email)
    mime_bytes = build_text_mime(
        sender=account_email,
        to=[account_email],
        subject="msmail local S/MIME signing smoke",
        body="This is a local S/MIME signing and verification smoke test.",
    )
    unsigned_path, signed_path = sign_mime(
        mime_bytes,
        account_email=account_email,
        output_dir=output_dir,
    )
    verified_path = verify_signed_mime(
        signed_path,
        account_email=account_email,
        output_dir=output_dir,
    )
    return LocalSignVerifyResult(
        account=account_email,
        unsigned_path=unsigned_path,
        signed_path=signed_path,
        verified_path=verified_path,
        verified=True,
    )
