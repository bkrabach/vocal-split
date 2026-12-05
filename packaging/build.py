"""Build native installers from tracked app code and pinned Codex assets.

Run on the target OS/architecture with Python 3.13 and .[desktop] installed.
Default builds are unsigned/ad-hoc. --sign-macos requires Developer ID and an
existing explicit notarytool Keychain profile; it signs and notarizes app + DMG.
No project checkout, home folder, credentials, or user data is bundled.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import importlib.util
import json
from pathlib import Path, PurePosixPath
import platform
import shutil
import struct
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def native_target(system=None, machine=None):
    system = platform.system() if system is None else system
    machine = platform.machine().lower() if machine is None else machine.lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64",
            "arm64": "aarch64", "aarch64": "aarch64"}.get(machine)
    if (system, arch) not in {("Windows", "x86_64"), ("Darwin", "x86_64"),
                              ("Darwin", "aarch64")}:
        raise RuntimeError("Build on native Windows x86_64 or macOS Intel/Apple Silicon.")
    # Python (and therefore the PyInstaller bootloader) must match the runner.
    if struct.calcsize("P") != 8:
        raise RuntimeError("A 64-bit Python interpreter is required.")
    return ("windows" if system == "Windows" else "macos") + "-" + arch


def download(url, expected, destination, limit=600_000_000):
    """Verify all external inputs before writing staged executable/code bytes."""
    request = Request(url, headers={"User-Agent": "vocal-split-native-builder"})
    sha, count = hashlib.sha256(), 0
    with urlopen(request, timeout=120) as response, Path(destination).open("xb") as output:
        while data := response.read(1024 * 1024):
            count += len(data)
            if count > limit:
                raise RuntimeError("Downloaded input exceeds the size limit.")
            sha.update(data)
            output.write(data)
    if sha.hexdigest() != expected:
        raise RuntimeError("Downloaded input size or SHA-256 does not match the pinned manifest.")


def extract_codex(asset, destination, target):
    destination = Path(destination)
    with tarfile.open(asset, "r:gz") as archive:
        members = archive.getmembers()
        if len(members) > 10_000 or sum(member.size for member in members) > 1_500_000_000:
            raise RuntimeError("Unexpected Codex package size.")
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or "\\" in member.name:
                raise RuntimeError("Unsafe archive path.")
        archive.extractall(destination, filter="data")
    name = "codex.exe" if target.startswith("windows-") else "codex"
    original = destination / "bin" / name
    verify_binary_arch(original, target)
    if not (destination / "codex-package.json").is_file():
        raise RuntimeError("Codex package metadata is missing.")
    adapt_entrypoint(destination, target)
    for required in ("NOTICE.md", "sources.json", "licenses/LGPL-2.1.txt"):
        if not (destination / "codex-resources/voice" / required).is_file():
            raise RuntimeError("Official Codex third-party notices are missing.")
    return destination / name


def adapt_entrypoint(destination, target):
    """Keep the launcher's root path compatible with Codex package discovery."""
    destination = Path(destination)
    if not target.startswith("windows"):
        # Codex canonicalizes current_exe, so this reaches its supported bin/
        # package layout without changing any signed bytes or metadata.
        (destination / "codex").symlink_to("bin/codex")
        return
    # Mirror upstream scripts/build_winget_package.py's supported root layout.
    # Preserve originals as well; record changed metadata in the build manifest.
    for name in ("codex.exe", "codex-code-mode-host.exe"):
        shutil.copy2(destination / "bin" / name, destination / name)
    for name in ("codex-command-runner.exe", "codex-windows-sandbox-setup.exe"):
        shutil.copy2(destination / "codex-resources" / name, destination / name)
    metadata_path = destination / "codex-package.json"
    metadata_value = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata_value.get("layoutVersion") != 1 or metadata_value.get("entrypoint") != "bin/codex.exe":
        raise RuntimeError("Unexpected Codex Windows package layout.")
    metadata_value["entrypoint"] = "codex.exe"
    metadata_path.write_text(json.dumps(metadata_value, indent=2) + "\n", encoding="utf-8")
    voice_path = destination / "codex-resources/voice/manifest.json"
    voice_value = json.loads(voice_path.read_text(encoding="utf-8"))
    voice_value["sha256"]["codex.exe"] = voice_value["sha256"]["bin/codex.exe"]
    voice_path.write_text(json.dumps(voice_value, indent=2) + "\n", encoding="utf-8")


def tree_hashes(folder):
    return {str(path.relative_to(folder)).replace("\\", "/"): digest(path)
            for path in Path(folder).rglob("*") if path.is_file()}


def bundled_vendor(bundle, target):
    if target.startswith("windows"):
        return bundle / "_internal/vocal_split/vendor"
    # PyInstaller's package-data crosslinks may point into Resources.
    return (bundle / "Contents/Frameworks/vocal_split").resolve() / "vendor"


def smoke_codex(binary):
    with tempfile.TemporaryDirectory(prefix="codex-version-home-") as home:
        import os
        version = subprocess.check_output([str(binary), "--version"], text=True,
            timeout=30, env={**os.environ, "CODEX_HOME": home}).strip()
    if "0.174.0" not in version:
        raise RuntimeError("Unexpected Codex version.")
    return version


def verify_binary_arch(path, target):
    with Path(path).open("rb") as file:
        header = file.read(64)
        if target.startswith("windows-"):
            if header[:2] != b"MZ":
                raise RuntimeError("Codex is not a Windows executable.")
            file.seek(struct.unpack_from("<I", header, 0x3C)[0])
            pe = file.read(6)
            if pe[:4] != b"PE\0\0" or struct.unpack_from("<H", pe, 4)[0] != 0x8664:
                raise RuntimeError("Codex and Python architectures do not match.")
        else:
            cpu = {"macos-x86_64": 0x01000007, "macos-aarch64": 0x0100000C}[target]
            if header[:4] != b"\xcf\xfa\xed\xfe" or struct.unpack_from("<I", header, 4)[0] != cpu:
                raise RuntimeError("Codex is not a matching thin 64-bit Mach-O executable.")


def stage_source(stage):
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "vocal_split"], cwd=ROOT).decode().split("\0")
    hashes = {}
    for relative in filter(None, paths):
        source = ROOT / relative
        # Explicit allowlist excludes caches, vendor copies and all user state.
        is_code = source.suffix == ".py" and Path(relative).parent == Path("vocal_split")
        is_static = Path(relative).parent == Path("vocal_split/static") and source.suffix in {
            ".js", ".css", ".html", ".svg", ".png", ".ico"}
        if not (is_code or is_static):
            continue
        if source.is_symlink() or not source.is_file():
            raise RuntimeError("Source staging refuses symlinks and missing tracked files.")
        output = stage / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, output)
        hashes[relative] = digest(output)
    for required in ("vocal_split/desktop.py", "vocal_split/server.py", "vocal_split/codex_agent.py",
                     "vocal_split/static/index.html"):
        if required not in hashes:
            raise RuntimeError(f"Commit and integrate required source before building: {required}")
    for name in ("desktop_entry.py", "vocal-split.spec"):
        shutil.copyfile(PACKAGING / name, stage / name)
        hashes["packaging/" + name] = digest(stage / name)
    return hashes


def third_party_notices(notices):
    """Preserve installed dependency license files without harvesting any home data."""
    inventory = []
    for dist in metadata.distributions():
        name = dist.metadata.get("Name", "unknown")
        saved = []
        for file in dist.files or ():
            parts = PurePosixPath(str(file)).parts
            if ".." in parts or not parts:
                continue
            basename = parts[-1].lower()
            if not basename.startswith(("license", "licence", "notice", "copying", "copyright")):
                continue
            source = Path(dist.locate_file(file))
            if source.is_file() and not source.is_symlink():
                destination = notices / "python-packages" / name / Path(*parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                saved.append(str(destination.relative_to(notices)))
        inventory.append({"name": name, "version": dist.version,
                          "license_expression": dist.metadata.get("License-Expression"),
                          "license_files": saved})
    # Tcl/Tk and CPython are not pip distributions.
    for label, source in (
            ("Python-LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt"),
            ("Python-LICENSE", Path(sysconfig.get_path("stdlib")) / "LICENSE.txt")):
        if source.is_file():
            shutil.copyfile(source, notices / label)
    import tkinter
    interp = tkinter.Tcl()
    tcl_library = Path(interp.eval("info library"))
    for parent in (tcl_library, tcl_library.parent, Path(sys.base_prefix) / "tcl"):
        if parent.is_dir():
            # Bounded to known interpreter libraries, never recursive home search.
            for pattern in ("license*", "LICENSE*", "tcl*/license*", "tk*/license*"):
                for source in parent.glob(pattern):
                    if source.is_file() and not source.is_symlink():
                        destination = notices / "tcl-tk" / source.parent.name / source.name
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(source, destination)
    (notices / "python-dependencies.json").write_text(json.dumps(inventory, indent=2), encoding="utf-8")


def signing_support():
    # Explicit local path: do not import PyPI's unrelated `packaging` package.
    spec = importlib.util.spec_from_file_location("vocal_split_macos_signing",
                                                PACKAGING / "macos_signing.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build(output, *, sign_macos=False):
    mac_signing = signing_support()
    # Fail closed before downloads, staging, or modifying an output directory.
    signing = mac_signing.configuration() if sign_macos else None
    target = native_target()
    manifest = json.loads((PACKAGING / "codex-assets.json").read_text(encoding="utf-8"))
    app_version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise RuntimeError("Choose an empty output directory; existing artifacts are preserved.")
    # Temporary staging is never used as the user's application data directory.
    with tempfile.TemporaryDirectory(prefix="vocal-split-build-") as folder:
        stage = Path(folder)
        source_hashes = stage_source(stage)
        for name in ("build.py", "macos_signing.py"):
            source_hashes["packaging/" + name] = digest(PACKAGING / name)
        notices = stage / "notices"
        notices.mkdir()
        vendor = stage / "vocal_split" / "vendor"
        vendor.mkdir()
        asset = manifest["assets"][target]
        download(asset["url"], asset["sha256"], stage / "codex-download")
        binary = extract_codex(stage / "codex-download", vendor, target)
        if (stage / "codex-download").stat().st_size != asset["size"]:
            raise RuntimeError("Codex asset size does not match the pinned API metadata.")
        vendor_hashes = tree_hashes(vendor)
        for notice in manifest["notices"]:
            download(notice["url"], notice["sha256"], notices / notice["filename"], limit=20_000_000)
        third_party_notices(notices)
        signing_notice = (
            "Developer ID signing and Apple notarization requested; release verification\n"
            "is recorded separately in the completed build-manifest.json.\n" if signing else
            "Unsigned development build; macOS builds are ad-hoc signed, not notarized.\n"
        )
        build_info = (
            f"Vocal Split {app_version} - {target}\n"
            f"{signing_notice}"
            "Native launcher + local browser manual arrangement workspace.\n"
            "Experimental ChatGPT sign-in is optional. ChatGPT arrangement editing is\n"
            "disabled: stock Codex cannot enforce an app-tools-only filesystem boundary.\n"
            "Sign-in needs a supported account/plan, internet and OpenAI availability.\n"
            "No project license has been asserted by this build.\n"
            "Codex: Apache-2.0; native dependencies include LGPL-2.1; see bundled notices.\n"
            "Upstream notices are preserved; a full Rust dependency license audit is not claimed.\n"
            "Uninstall preserves songs, private review data and local Codex credentials.\n"
        )
        (notices / "BUILD-INFO.txt").write_text(build_info, encoding="utf-8")
        version = smoke_codex(binary)
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                        "--distpath", str(stage / "dist"), "--workpath", str(stage / "work"),
                        str(stage / "vocal-split.spec")], cwd=stage, check=True,
                       env=mac_signing.pyinstaller_environment(signing))
        bundle = stage / "dist" / ("Vocal Split" if target.startswith("windows") else "Vocal Split.app")
        executable = bundle / ("Vocal Split.exe" if target.startswith("windows") else "Contents/MacOS/Vocal Split")
        vendor_output = bundled_vendor(bundle, target)
        shutil.copytree(vendor, vendor_output, symlinks=True)
        if tree_hashes(vendor_output) != vendor_hashes:
            raise RuntimeError("Codex bytes changed while staging the frozen application.")
        smoke_codex(vendor_output / binary.name)
        if target.startswith("macos"):
            # Sign only the outer app after adding resources. Do not --deep
            # re-sign upstream Codex binaries or erase their JIT entitlements.
            if signing:
                mac_signing.sign_app(bundle, signing)
                if tree_hashes(vendor_output) != vendor_hashes:
                    raise RuntimeError("Signing unexpectedly modified upstream Codex resources.")
                mac_signing.notarize_app(bundle, output, signing)
            else:
                subprocess.run(["codesign", "--force", "--sign", "-", str(bundle)], check=True)
                subprocess.run(["codesign", "--verify", "--deep", "--strict", str(bundle)], check=True)
            if tree_hashes(vendor_output) != vendor_hashes:
                raise RuntimeError("Signing unexpectedly modified upstream Codex resources.")
        subprocess.run([sys.executable, str(PACKAGING / "check_native.py"), str(executable),
                        str(output / "native-tests")], check=True)
        if target.startswith("windows"):
            compiler = shutil.which("ISCC.exe") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
            subprocess.run([compiler, f"/DAppVersion={app_version}", f"/DSourceDir={bundle}",
                            f"/DOutputDir={output}", str(PACKAGING / "windows.iss")], check=True)
            # Test the actual installer output, not just the freezing directory.
            installer = output / f"VocalSplit-{app_version}-windows-x64-setup.exe"
            installed = stage / "installed"
            subprocess.run([str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES",
                            "/NORESTART", "/SP-", f"/DIR={installed}"], check=True, timeout=120)
            try:
                subprocess.run([sys.executable, str(PACKAGING / "check_native.py"),
                                str(installed / "Vocal Split.exe"),
                                str(output / "installed-native-tests")], check=True)
                if tree_hashes(installed / "_internal/vocal_split/vendor") != vendor_hashes:
                    raise RuntimeError("Installer modified the Codex package.")
            finally:
                uninstaller = installed / "unins000.exe"
                if uninstaller.is_file():
                    subprocess.run([str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                                   check=True, timeout=120)
        else:
            # Retain the existing integrity check in both signing modes; the
            # signed path additionally verifies Apple trust and notarization.
            subprocess.run(["codesign", "--verify", "--deep", "--strict", str(bundle)], check=True)
            payload = stage / "dmg-payload"
            payload.mkdir()
            shutil.move(str(bundle), payload / bundle.name)
            (payload / "Applications").symlink_to("/Applications", target_is_directory=True)
            arch_name = "arm64" if target.endswith("aarch64") else "x64"
            name = f"VocalSplit-{app_version}-macos-{arch_name}.dmg"
            subprocess.run(["hdiutil", "create", "-volname", "Vocal Split", "-srcfolder", str(payload),
                            "-ov", "-format", "UDZO", str(output / name)], check=True)
            if signing:
                mac_signing.sign_and_notarize_dmg(output / name, output, signing)
            mounted = stage / "mounted-dmg"
            mounted.mkdir()
            subprocess.run(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint",
                            str(mounted), str(output / name)], check=True)
            try:
                installed = stage / "installed/Vocal Split.app"
                shutil.copytree(mounted / "Vocal Split.app", installed, symlinks=True)
                subprocess.run(["codesign", "--verify", "--deep", "--strict", str(installed)], check=True)
                if signing:
                    mac_signing.verify_installed_app(installed)
                subprocess.run([sys.executable, str(PACKAGING / "check_native.py"),
                                str(installed / "Contents/MacOS/Vocal Split"),
                                str(output / "installed-native-tests")], check=True)
                if tree_hashes(bundled_vendor(installed, target)) != vendor_hashes:
                    raise RuntimeError("DMG copy modified the Codex package.")
            finally:
                subprocess.run(["hdiutil", "detach", str(mounted)], check=True)
        record = {
            "app_version": app_version, "target": target,
            "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
            "source_sha256": source_hashes, "python": sys.version.split()[0],
            "pyinstaller": metadata.version("pyinstaller"), "codex": asset,
            "codex_version_smoke": version, "codex_tree_sha256": vendor_hashes,
            "notices": manifest["notices"],
            "signing": "developer-id" if signing else (
                "unsigned" if target.startswith("windows") else "ad-hoc"),
            # Reached only after both Apple acceptances, stapling, Gatekeeper,
            # and installed-payload checks. Never an optimistic pre-build claim.
            "notarized": bool(signing), "account_or_provider_tested": False,
            "native_tests": ["self-test", "ui-smoke-test", "installed-self-test",
                             "installed-ui-smoke-test"],
            "chat_available": False,
            "codex_packaging_changes": ("root entrypoint metadata, voice manifest root hash, "
                                       "byte-identical helper copies" if target.startswith("windows")
                                       else "relative codex -> bin/codex symlink only"),
        }
        (output / "build-manifest.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        (output / "BUILD-INFO.txt").write_text(build_info, encoding="utf-8")
        hashes = {str(path.relative_to(output)): digest(path)
                  for path in output.rglob("*") if path.is_file()}
        (output / "SHA256SUMS").write_text(
            "".join(f"{value}  {name}\n" for name, value in sorted(hashes.items())), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Empty native artifact directory")
    parser.add_argument("--sign-macos", action="store_true",
                        help="Require native Mac Developer ID signing and app + DMG notarization; "
                             "uses AMPLIFIER_SIGNING_IDENTITY, optional AMPLIFIER_SIGNING_KEYCHAIN, "
                             "and explicit AMPLIFIER_NOTARY_PROFILE (existing Keychain profile)")
    args = parser.parse_args()
    build(args.output, sign_macos=args.sign_macos)