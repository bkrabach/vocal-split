"""Developer ID signing and resumable notarization; never reads secret values.

Uses an existing signing identity and an explicit notarytool Keychain profile.
notarize_file() can reconcile an exact saved artifact/receipt after interruption:
it always queries the saved submission ID and never creates another submission.
An unknown submission without an ID requires operator reconciliation with Apple.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import uuid


# Standard Developer ID Application trust chain, not an ad-hoc/local identity.
DEVELOPER_ID_REQUIREMENT = (
    "=anchor apple generic and "
    "certificate leaf[field.1.2.840.113635.100.6.1.13] exists and "
    "certificate 1[field.1.2.840.113635.100.6.2.6] exists"
)
STATUSES = {"Accepted", "In Progress", "Invalid", "Rejected"}


class SigningConfig:
    def __init__(self, identity, profile, keychain=None, notary_keychain=None):
        self.identity = identity
        self.profile = profile
        self.keychain = keychain
        self.notary_keychain = notary_keychain or keychain


def _run(args, *, timeout=120):
    """Never expose command arguments, Keychain paths, or Apple's raw output."""
    try:
        result = subprocess.run(args, check=False, capture_output=True, text=True,
                                timeout=timeout)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise RuntimeError(f"macOS {args[0]} operation failed or timed out.") from None
    if result.returncode:
        # Match only fixed public diagnostics. Never echo paths, identities,
        # certificate subjects, command arguments or Apple's raw output.
        reasons = ("no such file or directory", "code failed to satisfy specified code requirement(s)",
                   "a sealed resource is missing or invalid", "code object is not signed at all",
                   "invalid signature", "bundle format unrecognized, invalid, or unsuitable",
                   "resource fork, Finder information, or similar detritus not allowed")
        diagnostic = (result.stderr or "").lower()
        reason = next((value for value in reasons if value.lower() in diagnostic), None)
        detail = f" Public diagnostic: {reason}." if reason else ""
        raise RuntimeError(f"macOS {args[0]} operation failed (exit {result.returncode}).{detail}") from None
    return result


def _setting(env, name, *, required=True):
    value = env.get(name, "")
    if not value and not required:
        return None
    if not value.strip() or value != value.strip() or any(ord(c) < 32 for c in value):
        raise RuntimeError(f"Set a nonempty, explicit {name}.")
    return value


def configuration(env=None, system=None):
    """Fail before downloading/building when native signing is not configured."""
    if (platform.system() if system is None else system) != "Darwin":
        raise RuntimeError("--sign-macos requires a native macOS builder.")
    env = os.environ if env is None else env
    identity = _setting(env, "AMPLIFIER_SIGNING_IDENTITY")
    if not identity.startswith("Developer ID Application: ") or not identity[26:].strip():
        raise RuntimeError("AMPLIFIER_SIGNING_IDENTITY must name a Developer ID Application identity.")
    profile = _setting(env, "AMPLIFIER_NOTARY_PROFILE")
    keychain = _setting(env, "AMPLIFIER_SIGNING_KEYCHAIN", required=False)
    notary_keychain = _setting(env, "AMPLIFIER_NOTARY_KEYCHAIN", required=False)
    for tool in ("codesign", "security", "xcrun", "ditto", "spctl", "hdiutil"):
        if not shutil.which(tool):
            raise RuntimeError(f"macOS signing tool is missing: {tool}.")
    for tool in ("notarytool", "stapler"):
        _run(["xcrun", "--find", tool])
    args = ["security", "find-identity", "-v", "-p", "codesigning"]
    if keychain:
        args.append(keychain)
    identities = _run(args).stdout
    if f'"{identity}"' not in identities:
        raise RuntimeError("The configured Developer ID private-key identity is not available.")
    if keychain and f'"{identity}"' not in _run(
            ["security", "find-identity", "-v", "-p", "codesigning"]).stdout:
        # PyInstaller has no per-EXE keychain parameter. Do not silently sign its
        # Python/Tk payload ad-hoc or mutate the user's Keychain search list.
        raise RuntimeError("The Developer ID identity must also be available through the "
                           "normal Keychain search list for PyInstaller.")
    return SigningConfig(identity, profile, keychain, notary_keychain)


def pyinstaller_environment(signing=None, env=None):
    """Ambient credentials never opt an ordinary build into Developer ID signing."""
    result = dict(os.environ if env is None else env)
    result.pop("VOCAL_SPLIT_SIGN_MACOS", None)
    result.pop("PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR", None)
    if signing:
        result["VOCAL_SPLIT_SIGN_MACOS"] = "1"
        result["PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR"] = "1"
        result["AMPLIFIER_SIGNING_IDENTITY"] = signing.identity
        if signing.keychain:
            result["AMPLIFIER_SIGNING_KEYCHAIN"] = signing.keychain
        else:
            result.pop("AMPLIFIER_SIGNING_KEYCHAIN", None)
    return result


def _sign(path, signing, *, runtime=False):
    # codesign parses modifiers after the operation; put --sign first so that
    # --options runtime cannot be silently ignored.
    args = ["codesign", "--sign", signing.identity, "--force", "--timestamp"]
    if runtime:
        args += ["--options", "runtime"]
    if signing.keychain:
        args += ["--keychain", signing.keychain]
    # Deliberately no --deep: upstream Codex signatures/entitlements are intact.
    _run([*args, str(path)])


def verify_app(app):
    _run(["codesign", "--verify", "--deep", "--strict",
          "--test-requirement", DEVELOPER_ID_REQUIREMENT, str(app)])


def sign_app(app, signing):
    """PyInstaller already signed Python/Tk; only reseal the outer resource map."""
    _sign(app, signing, runtime=True)
    verify_app(app)


def verify_installed_app(app):
    verify_app(app)
    _run(["xcrun", "stapler", "validate", str(app)])
    _run(["spctl", "--assess", "--type", "execute", str(app)])


def _now():
    return datetime.now(timezone.utc).isoformat()


def _sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _save(receipt, record, *, exclusive=False):
    """Flush submission intent/ID before any next Apple operation."""
    receipt = Path(receipt)
    record["updated_at"] = _now()
    if exclusive:
        with receipt.open("x", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    else:
        temporary = receipt.with_name(receipt.name + ".tmp")
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, receipt)
    # Persist the directory entry as well as the receipt bytes.
    fd = os.open(receipt.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _submission_id(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = str(uuid.UUID(value))
    except ValueError:
        return None
    return parsed if parsed == value.lower() else None


def _notary_call(args, *, timeout):
    """Return only parsed public fields, never retain Apple's messages/accounts."""
    result = subprocess.run(args, check=False, capture_output=True, text=True,
                            timeout=timeout)
    try:
        data = json.loads(result.stdout)
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    status = data.get("status")
    return (result.returncode, _submission_id(data.get("id")),
            status if isinstance(status, str) and status in STATUSES else None)


def _unknown(receipt, record):
    record["state"] = "unknown"
    _save(receipt, record)
    ident = record.get("submission_id")
    detail = f" Reconcile saved submission ID {ident}." if ident else (
        " No submission ID was saved; reconcile with Apple before any new submission.")
    raise RuntimeError("Notarization outcome is unknown; do not resubmit." + detail) from None


def notarize_file(artifact, receipt, signing, *, wait_seconds=1800):
    """Submit once, or reconcile the saved ID for the exact same artifact.

    This is the recovery interface; build.py intentionally refuses nonempty
    output directories. Both app ZIP and signed DMG remain in the output folder.
    Rejected submissions are terminal. No log/account/credential data is saved.
    """
    artifact, receipt = Path(artifact), Path(receipt)
    auth = ["--keychain-profile", signing.profile]
    if signing.notary_keychain:
        auth += ["--keychain", signing.notary_keychain]
    auth += ["--output-format", "json"]
    sha = _sha256(artifact)
    if receipt.exists():
        try:
            record = json.loads(receipt.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            raise RuntimeError("Unreadable notary receipt; reconcile without resubmitting.") from None
        if not isinstance(record, dict) or record.get("submitted_sha256") != sha or (
                record.get("file") != artifact.name):
            raise RuntimeError("Notary receipt does not match the exact artifact; refusing submission.")
        # Reject unexpected fields rather than rewriting potentially sensitive data.
        if set(record) - {"file", "submitted_sha256", "created_at", "updated_at",
                          "submission_id", "status", "state"}:
            raise RuntimeError("Unexpected notary receipt fields; reconcile without resubmitting.")
        if not _submission_id(record.get("submission_id")):
            _unknown(receipt, record)
        if record.get("state") == "rejected":
            raise RuntimeError("Apple rejected this saved notarization submission.")
    else:
        record = {"file": artifact.name, "submitted_sha256": sha,
                  "created_at": _now(), "state": "submitting"}
        # Intent is durable BEFORE submit; an interruption cannot lead to replay.
        _save(receipt, record, exclusive=True)
        try:
            code, ident, status = _notary_call(
                ["xcrun", "notarytool", "submit", str(artifact), *auth], timeout=120)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            _unknown(receipt, record)
        if ident:
            record["submission_id"] = ident
            record["state"] = "submitted"
            if status:
                record["status"] = status
            _save(receipt, record)
        if code or not ident:
            _unknown(receipt, record)

    ident = record["submission_id"]
    common = auth

    def query(operation):
        args = ["xcrun", "notarytool", operation, ident, *common]
        if operation == "wait":
            args += ["--timeout", f"{wait_seconds}s"]
        try:
            code, returned_id, status = _notary_call(
                args, timeout=wait_seconds + 30 if operation == "wait" else 120)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            _unknown(receipt, record)
        if returned_id != ident or status is None:
            _unknown(receipt, record)
        record["status"] = status
        record["state"] = ("accepted" if status == "Accepted" else
                           "rejected" if status in {"Invalid", "Rejected"} else "submitted")
        _save(receipt, record)
        if record["state"] == "rejected":
            raise RuntimeError("Apple rejected this saved notarization submission.")
        if code:
            _unknown(receipt, record)
        return status

    status = query("info")
    if status == "In Progress":
        query("wait")
        status = query("info")
    if status != "Accepted":
        _unknown(receipt, record)
    return record


def notarize_app(app, output, signing):
    """Keep the exact submitted ZIP for reconciliation, then staple the app."""
    app, output = Path(app), Path(output)
    archive = output / "VocalSplit-app-notary.zip"
    if archive.exists():
        raise RuntimeError("Preserve the existing app ZIP; use notarize_file to reconcile it.")
    _run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app), str(archive)],
         timeout=300)
    notarize_file(archive, output / "macos-app-notary.json", signing)
    _run(["xcrun", "stapler", "staple", str(app)])
    verify_installed_app(app)


def sign_and_notarize_dmg(dmg, output, signing):
    dmg = Path(dmg)
    _sign(dmg, signing)
    _run(["codesign", "--verify", "--strict", "--test-requirement",
          DEVELOPER_ID_REQUIREMENT, str(dmg)])
    notarize_file(dmg, Path(output) / "macos-dmg-notary.json", signing)
    _run(["xcrun", "stapler", "staple", str(dmg)])
    _run(["xcrun", "stapler", "validate", str(dmg)])
    _run(["spctl", "--assess", "--type", "open", "--context",
          "context:primary-signature", str(dmg)])