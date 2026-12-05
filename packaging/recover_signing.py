"""Verify an already accepted candidate's exact original bytes; never submit/sign.

CI recovery consumes RECOVERY_RUN_ID, RECOVERY_SOURCE and RECOVERY_TARGET. It
reads only the maintained repository's artifacts and existing notary IDs. The
original checksum manifest, DMGs, app ZIP and receipts are never modified.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REPO = "bkrabach/vocal-split"


def api(path):
    result = subprocess.run(["gh", "api", f"repos/{REPO}/{path}"],
                            capture_output=True, text=True, check=False, timeout=120)
    if result.returncode:
        raise RuntimeError("GitHub recovery metadata request failed.")
    return json.loads(result.stdout)


def safe_path(name):
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or not path.parts:
        raise RuntimeError("Unsafe recovery artifact path.")
    return Path(*path.parts)


def verify_checksums(output, digest):
    expected = {}
    for line in (output / "SHA256SUMS").read_text().splitlines():
        sha, name = line.split("  ", 1)
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or name in expected:
            raise RuntimeError("Invalid original checksum manifest.")
        path = output / safe_path(name)
        if path.is_symlink() or not path.is_file() or digest(path) != sha:
            raise RuntimeError("Original recovery payload checksum mismatch.")
        expected[name] = sha
    files = {p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()}
    if files != set(expected) | {"SHA256SUMS"}:
        raise RuntimeError("Original recovery artifact has unlisted files.")


def accepted_receipt(path, signing, config):
    record = json.loads(path.read_text())
    ident = signing._submission_id(record.get("submission_id"))
    if not ident or record.get("status") != "Accepted" or record.get("state") != "accepted":
        raise RuntimeError("Recovery requires an existing Accepted submission; never resubmit.")
    auth = ["--keychain-profile", config.profile]
    if config.notary_keychain:
        auth += ["--keychain", config.notary_keychain]
    try:
        code, returned, status = signing._notary_call(
            ["xcrun", "notarytool", "info", ident, *auth, "--output-format", "json"], timeout=120)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise RuntimeError("Existing Apple submission query failed; do not resubmit.") from None
    if code or returned != ident or status != "Accepted":
        raise RuntimeError("Existing Apple submission was not confirmed Accepted; do not resubmit.")
    return record


def recover(output, env=None):
    env = os.environ if env is None else env
    run_id, source, target = (env.get(k, "") for k in
                              ("RECOVERY_RUN_ID", "RECOVERY_SOURCE", "RECOVERY_TARGET"))
    if not re.fullmatch(r"[1-9][0-9]*", run_id) or not re.fullmatch(r"[0-9a-f]{40}", source):
        raise RuntimeError("Recovery requires an exact existing run ID and source SHA.")
    if target not in {"macos-aarch64", "macos-x86_64"}:
        raise RuntimeError("Recovery requires an explicit native Mac target.")
    builder = runpy.run_path(str(ROOT / "packaging/build.py"))
    if builder["native_target"]() != target:
        raise RuntimeError("Recovery runner architecture does not match the original artifact.")
    signing = builder["signing_support"]()
    config = signing.configuration()
    run = api(f"actions/runs/{run_id}")
    if (run["head_sha"] != source or run["status"] != "completed"
            or run["name"] != "Signed and notarized Mac candidates"):
        raise RuntimeError("Recovery run does not match the exact completed signing run.")
    names = {f"Vocal-Split-{target}-UNVERIFIED-recovery",
             f"Vocal-Split-{target}-signed-candidate"}
    artifacts = [a for a in api(f"actions/runs/{run_id}/artifacts")["artifacts"]
                 if a["name"] in names and not a["expired"]]
    if len(artifacts) != 1:
        raise RuntimeError("Expected one exact original artifact for this Mac target.")
    artifact = artifacts[0]
    if artifact["workflow_run"]["head_sha"] != source:
        raise RuntimeError("Original artifact source does not match.")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise RuntimeError("Choose an empty recovery output directory.")
    with tempfile.TemporaryDirectory(prefix="vocal-split-recovery-") as folder:
        archive = Path(folder) / "original-artifact.zip"
        with archive.open("xb") as stream:
            result = subprocess.run(["gh", "api", f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip"],
                                    stdout=stream, stderr=subprocess.PIPE, check=False, timeout=300)
        if result.returncode or "sha256:" + builder["digest"](archive) != artifact["digest"]:
            raise RuntimeError("Original GitHub artifact download or digest verification failed.")
        with zipfile.ZipFile(archive) as zipped:
            if sum(i.file_size for i in zipped.infolist()) > 3_000_000_000:
                raise RuntimeError("Recovery artifact is unexpectedly large.")
            for item in zipped.infolist():
                safe_path(item.filename)
                if (item.external_attr >> 16) & 0o170000 == 0o120000:
                    raise RuntimeError("Recovery transport ZIP must not contain symlinks.")
            zipped.extractall(output)
    verify_checksums(output, builder["digest"])
    manifest = json.loads((output / "build-manifest.json").read_text())
    if (manifest["source_commit"] != source or manifest["target"] != target
            or manifest["signing"] != "developer-id" or manifest["notarized"] is not True):
        raise RuntimeError("Original completed signing manifest does not match.")
    app_receipt = accepted_receipt(output / "macos-app-notary.json", signing, config)
    dmg_receipt = accepted_receipt(output / "macos-dmg-notary.json", signing, config)
    app_zip = output / "VocalSplit-app-notary.zip"
    if builder["digest"](app_zip) != app_receipt["submitted_sha256"]:
        raise RuntimeError("The exact originally submitted app ZIP was not preserved.")
    dmgs = list(output.glob("*.dmg"))
    if len(dmgs) != 1 or dmgs[0].name != dmg_receipt["file"]:
        raise RuntimeError("The original final DMG is missing or ambiguous.")
    dmg = dmgs[0]
    # Stapling changes DMG bytes after submission. Its FINAL digest is verified
    # by the original SHA256SUMS; the pre-staple submitted digest stays in receipt.
    signing._run(["codesign", "--verify", "--strict", "--test-requirement",
                  signing.DEVELOPER_ID_REQUIREMENT, str(dmg)])
    signing._run(["xcrun", "stapler", "validate", str(dmg)])
    signing._run(["spctl", "--assess", "--type", "open", "--context",
                  "context:primary-signature", str(dmg)])
    with tempfile.TemporaryDirectory(prefix="vocal-split-recovered-install-") as folder:
        root = Path(folder)
        mount = root / "mounted"
        mount.mkdir()
        signing._run(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", str(mount), str(dmg)])
        try:
            app = root / "installed/Vocal Split.app"
            shutil.copytree(mount / "Vocal Split.app", app, symlinks=True)
            signing.verify_installed_app(app)
            if builder["tree_hashes"](builder["bundled_vendor"](app, target)) != manifest["codex_tree_sha256"]:
                raise RuntimeError("Recovered Codex bytes differ from the original build.")
            subprocess.run([os.sys.executable, str(ROOT / "packaging/check_native.py"),
                            str(app / "Contents/MacOS/Vocal Split"),
                            str(output / "recovered-installed-native-tests")], check=True, timeout=300)
        finally:
            signing._run(["hdiutil", "detach", str(mount)])
    record = {"original_run_id": int(run_id), "original_artifact_id": artifact["id"],
              "original_artifact_digest": artifact["digest"], "source_commit": source,
              "recovery_code_commit": subprocess.check_output(
                  ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
              "target": target, "app_submission_id": app_receipt["submission_id"],
              "dmg_submission_id": dmg_receipt["submission_id"], "apple_status": "Accepted",
              "app_staple_gatekeeper": True, "dmg_staple_gatekeeper": True,
              "installed_offline_tests": True, "codex_bytes_preserved": True,
              "new_submission": False, "new_signing": False,
              "final_dmg_sha256": builder["digest"](dmg)}
    (output / "macos-recovery-verification.json").write_text(json.dumps(record, indent=2) + "\n")
    print("Original accepted candidate reverified; no signing or submission performed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    recover(parser.parse_args().output)
