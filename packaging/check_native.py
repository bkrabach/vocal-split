"""Run a windowed packaged executable and require its offline JSON receipts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import tempfile


def check(executable, output):
    executable, output = Path(executable).resolve(), Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    for mode in ("self-test", "ui-smoke-test"):
        result = output / f"{mode}.json"
        if result.exists():
            raise RuntimeError(f"Refusing stale test receipt: {result.name}")
        # Unrelated cwd proves the bundle does not rely on the source directory.
        with tempfile.TemporaryDirectory(prefix="vocal-split-native-cwd-") as cwd:
            subprocess.run([str(executable), f"--{mode}", "--result", str(result)],
                           cwd=cwd, check=True, timeout=120)
        observed = json.loads(result.read_text(encoding="utf-8"))
        if observed.get("ok") is not True or observed.get("provider_called") is not False:
            raise RuntimeError(f"Packaged {mode} did not pass its offline boundary.")
        if mode == "self-test" and (observed.get("chat_available") is not False
                                   or observed.get("chat_blocked_before_process") is not True):
            raise RuntimeError("Shipped app did not prove its fail-closed chat boundary.")
        print(f"Packaged {mode}: passed (offline; no account/provider).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("output")
    args = parser.parse_args()
    check(args.executable, args.output)