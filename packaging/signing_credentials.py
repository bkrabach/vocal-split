"""Isolated macOS CI credentials; never print credentials or subprocess output.

CLI: ``python packaging/signing_credentials.py setup|cleanup``.
Setup consumes the six maintained AMPLIFIER_* credential fields plus RUNNER_TEMP
and GITHUB_ENV. Cleanup needs only the same RUNNER_TEMP, even after failed setup.
One active bootstrap is allowed per RUNNER_TEMP. Its private state contains only
the original user search list and this helper's fresh keychain path, not secrets.
Always run cleanup in the workflow's ``if: always()`` step. No login keychain is
unlocked, made default, or deleted.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile


FIELDS = (
    "AMPLIFIER_CERTIFICATE_P12",
    "AMPLIFIER_CERTIFICATE_PASSWORD",
    "AMPLIFIER_SIGNING_IDENTITY",
    "AMPLIFIER_NOTARY_KEY_P8",
    "AMPLIFIER_NOTARY_KEY_ID",
    "AMPLIFIER_NOTARY_ISSUER_ID",
)
PROFILE = "vocal-split-release"
STATE = "state.json"
KEYCHAIN = "signing.keychain-db"


class BootstrapError(RuntimeError):
    """A fixed, public diagnostic, never a command or its output."""


def _macos():
    if platform.system() != "Darwin":
        raise BootstrapError("Signing credentials require native macOS.")


def _run(args, env):
    # argv is required by security's CLI, but is never echoed or attached to an
    # exception. Do not also leak all credentials into each subprocess's env.
    child_env = {k: v for k, v in env.items() if k not in FIELDS}
    try:
        result = subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=False, timeout=120, env=child_env,
        )
    except (OSError, subprocess.SubprocessError):
        raise BootstrapError("Private macOS credential operation failed or timed out.") from None
    if result.returncode:
        raise BootstrapError("Private macOS credential operation failed.") from None
    return result.stdout


def _path(value):
    if not value or any(ord(c) < 32 for c in value):
        raise BootstrapError("A required CI path is missing or invalid.")
    path = Path(value)
    if not path.is_absolute():
        raise BootstrapError("CI paths must be absolute.")
    return path


def _private_dir(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise BootstrapError("Refusing an unsafe signing directory.")


def _regular(info, *, private=False):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or (private and stat.S_IMODE(info.st_mode) != 0o600)):
        raise BootstrapError("Refusing an unsafe signing file.")


def _root(env, *, create=False):
    # macOS may spell /private/var as /var. Resolve the runner-owned parent, but
    # never follow symlinks in the namespace that this helper creates below it.
    parent = _path(env.get("RUNNER_TEMP", "")).resolve(strict=True)
    _path(str(parent))  # Resolved paths must also be safe for GITHUB_ENV.
    if not parent.is_dir():
        raise BootstrapError("RUNNER_TEMP must be an existing directory.")
    root = parent / "vocal-split-signing"
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    if root.exists() or root.is_symlink():
        _private_dir(root)
    return root


def _write_private(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        # This invocation created the file exclusively. A failed write must not
        # leave partial state that a later cleanup could mistake for a record.
        path.unlink()
        raise


def _load_state(root):
    fd = os.open(root / STATE, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        _regular(os.fstat(stream.fileno()), private=True)
        record = json.load(stream)
    if (not isinstance(record, dict) or set(record) != {"version", "keychain", "search_list"}
            or record["version"] != 1):
        raise BootstrapError("Refusing unknown signing state.")
    keychain = _path(record["keychain"])
    if (keychain.name != KEYCHAIN or keychain.parent.parent != root
            or not re.fullmatch(r"job-[a-z0-9_]{8}", keychain.parent.name)):
        raise BootstrapError("Refusing an unowned keychain path.")
    if keychain.parent.exists() or keychain.parent.is_symlink():
        _private_dir(keychain.parent)
    original = record["search_list"]
    if not isinstance(original, list) or any(
            not isinstance(p, str) or not p.startswith("/") or "\0" in p for p in original):
        raise BootstrapError("Refusing invalid saved search list.")
    if keychain.exists() or keychain.is_symlink():
        _regular(keychain.lstat())
    # This fresh, private job directory belongs entirely to this bootstrap.
    # securityd creates platform-dependent side files; validate file ownership
    # and type instead of guessing all of their names. Never follow links or
    # recursively delete directories, and never touch siblings of this directory.
    for entry in keychain.parent.iterdir() if keychain.parent.exists() else ():
        _regular(entry.lstat())
    return keychain, original


def cleanup(env=None):
    """Restore the saved search list, deleting only this helper's own keychain.

    No credentials or keychain password are needed. Retain state on failure so an
    always-step or operator can retry cleanup without guessing a keychain path.
    """
    _macos()
    env = os.environ if env is None else env
    try:
        root = _root(env)
        if not root.exists() or not (root / STATE).exists():
            # A dangling state symlink is not an absent state.
            if (root / STATE).is_symlink():
                raise BootstrapError("Refusing unsafe signing state.")
            return
        keychain, original = _load_state(root)
        try:
            if keychain.exists():
                _run(["security", "delete-keychain", str(keychain)], env)
        finally:
            # create-keychain/delete-keychain can themselves alter this list;
            # restore even if creation/import/delete failed part way through.
            try:
                _run(["security", "list-keychains", "-d", "user", "-s", *original], env)
            finally:
                if keychain.parent.exists():
                    for entry in keychain.parent.iterdir():
                        if entry.name == KEYCHAIN:
                            # security owns deletion of the keychain itself;
                            # retain it with state if delete-keychain failed.
                            continue
                        # delete-keychain can concurrently remove its side files.
                        try:
                            _regular(entry.lstat())
                        except FileNotFoundError:
                            continue
                        entry.unlink(missing_ok=True)
        if keychain.parent.exists():
            keychain.parent.rmdir()  # Never recursively remove unknown files.
        (root / STATE).unlink()
    except BootstrapError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise BootstrapError("Signing cleanup failed; private state was retained.") from None


def _credentials(env):
    for name in FIELDS:
        value = env.get(name, "")
        if not value.strip() or "\0" in value:
            raise BootstrapError(f"Missing or invalid required setting: {name}.")
    identity = env["AMPLIFIER_SIGNING_IDENTITY"]
    if (not identity.startswith("Developer ID Application: ")
            or not identity.removeprefix("Developer ID Application: ").strip()
            or identity != identity.strip() or any(ord(c) < 32 for c in identity)):
        raise BootstrapError("AMPLIFIER_SIGNING_IDENTITY must name a Developer ID Application.")
    for name in ("AMPLIFIER_NOTARY_KEY_ID", "AMPLIFIER_NOTARY_ISSUER_ID"):
        if not re.fullmatch(r"[A-Za-z0-9-]+", env[name]):
            raise BootstrapError(f"Invalid required setting: {name}.")
    try:
        p12 = base64.b64decode("".join(env["AMPLIFIER_CERTIFICATE_P12"].split()), validate=True)
    except (ValueError, binascii.Error):
        raise BootstrapError("AMPLIFIER_CERTIFICATE_P12 must be valid base64.") from None
    if not p12:
        raise BootstrapError("AMPLIFIER_CERTIFICATE_P12 must not be empty.")
    return p12


def _identity_hash(output, identity):
    matches = [
        digest.upper()
        for digest, name in re.findall(
            r'^\s*\d+\)\s+([A-Fa-f0-9]{40})\s+"([^"\r\n]+)"\s*$', output, re.MULTILINE)
        if name == identity
    ]
    if len(matches) != 1:
        raise BootstrapError("The expected valid Developer ID private-key identity was not found uniquely.")
    return matches[0]


def _open_env(env):
    path = _path(env.get("GITHUB_ENV", ""))
    # An existing runner-provided file is required; never create or replace it.
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW)
    try:
        _regular(os.fstat(fd))
    except BaseException:
        os.close(fd)
        raise
    return fd


def _publish(fd, keychain):
    data = (f"AMPLIFIER_SIGNING_KEYCHAIN={keychain}\n"
            f"AMPLIFIER_NOTARY_PROFILE={PROFILE}\n").encode()
    start = os.fstat(fd).st_size
    try:
        if os.write(fd, data) != len(data):
            raise OSError("Incomplete environment publication")
        os.fsync(fd)
    except OSError:
        os.ftruncate(fd, start)  # Remove even a partially appended value.
        os.fsync(fd)
        raise BootstrapError("CI environment publication failed.") from None


def setup(env=None):
    """Import into a fresh private keychain and publish only after verification."""
    _macos()
    env = os.environ if env is None else env
    p12 = _credentials(env)  # Six-field preflight before filesystem/tool effects.
    fd = None
    directory = None
    owns_state = False
    try:
        fd = _open_env(env)
        root = _root(env, create=True)
        if (root / STATE).exists() or (root / STATE).is_symlink():
            raise BootstrapError("Signing state already exists; run cleanup before setup.")
        original = shlex.split(_run(["security", "list-keychains", "-d", "user"], env))
        if any(not p.startswith("/") or "\0" in p for p in original):
            raise BootstrapError("Cannot safely save the existing keychain search list.")
        directory = Path(tempfile.mkdtemp(prefix="job-", dir=root))
        _private_dir(directory)
        keychain = directory / KEYCHAIN
        _write_private(root / STATE, json.dumps({
            "version": 1, "keychain": str(keychain), "search_list": original,
        }).encode())
        owns_state = True
        state_dir = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(state_dir)  # Persist state and the new directory before security.
        finally:
            os.close(state_dir)
        password = secrets.token_urlsafe(48)
        _run(["security", "create-keychain", "-p", password, str(keychain)], env)
        _regular(keychain.lstat())
        keychain.chmod(0o600)
        _run(["security", "set-keychain-settings", "-lut", "21600", str(keychain)], env)
        _run(["security", "unlock-keychain", "-p", password, str(keychain)], env)
        _write_private(directory / "certificate.p12", p12)
        _write_private(directory / "notary.p8", env["AMPLIFIER_NOTARY_KEY_P8"].encode())
        _run(["security", "import", str(directory / "certificate.p12"),
              "-k", str(keychain), "-f", "pkcs12", "-P", env["AMPLIFIER_CERTIFICATE_PASSWORD"],
              "-T", "/usr/bin/codesign", "-T", "/usr/bin/security"], env)
        # security(1): partition lists constrain access by code signature;
        # apple: is required for /usr/bin/codesign. Restrict this to signing keys
        # in the fresh keychain, never an existing user/login keychain.
        # https://manp.gs/mac/1/security (set-key-partition-list)
        _run(["security", "set-key-partition-list", "-S", "apple-tool:,apple:",
              "-s", "-k", password, str(keychain)], env)
        identity = env["AMPLIFIER_SIGNING_IDENTITY"]
        find = ["security", "find-identity", "-v", "-p", "codesigning"]
        expected_hash = _identity_hash(_run([*find, str(keychain)], env), identity)
        _run(["security", "list-keychains", "-d", "user", "-s", str(keychain), *original], env)
        # PyInstaller uses the ordinary search list. Verify the same hash,
        # not a substring/CN-only match or another identity in the login keychain.
        if _identity_hash(_run(find, env), identity) != expected_hash:
            raise BootstrapError("The signing identity hash does not match the imported identity.")
        _run(["xcrun", "notarytool", "store-credentials", PROFILE,
              "--key", str(directory / "notary.p8"),
              "--key-id", env["AMPLIFIER_NOTARY_KEY_ID"],
              "--issuer", env["AMPLIFIER_NOTARY_ISSUER_ID"],
              "--keychain", str(keychain)], env)
        for name in ("certificate.p12", "notary.p8"):
            (directory / name).unlink()
        _publish(fd, keychain)
        return {"keychain": str(keychain), "profile": PROFILE}
    except BaseException as error:
        if owns_state:
            try:
                cleanup(env)
            except BaseException:
                raise BootstrapError("Credential setup failed; run cleanup with the same RUNNER_TEMP.") from None
        elif directory is not None:
            directory.rmdir()
        if isinstance(error, BootstrapError):
            raise error from None
        raise BootstrapError("Credential setup failed; no credential details were logged.") from None
    finally:
        # Also remove source files when cleanup failed (e.g. security unavailable).
        try:
            if directory is not None and (directory.exists() or directory.is_symlink()):
                _private_dir(directory)
                for name in ("certificate.p12", "notary.p8"):
                    (directory / name).unlink(missing_ok=True)
        finally:
            if fd is not None:
                os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "cleanup"))
    args = parser.parse_args(argv)
    try:
        (setup if args.action == "setup" else cleanup)()
    except BootstrapError as error:
        print(str(error), file=sys.stderr)  # Only this module's fixed diagnostics.
        return 1
    except (Exception, KeyboardInterrupt):
        # Do not emit tracebacks, repr(exception), argv, identity or tool output.
        print("Signing credential operation failed; inspect configuration and run cleanup.", file=sys.stderr)
        return 1
    print(f"Signing credential {args.action} completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
