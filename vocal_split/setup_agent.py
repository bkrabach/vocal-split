"""Explicit local setup of the pinned, independently installed Constellation runtime."""
from __future__ import annotations

import argparse
import json
import subprocess
import uuid
from pathlib import Path

from .agent import INSTRUCTIONS


def configure(runtime, home, workspace, provider, model):
    runtime, home, workspace = str(Path(runtime).resolve()), Path(home).resolve(), Path(workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    home.parent.mkdir(parents=True, exist_ok=True)
    if not (home / "runtime.json").exists():
        subprocess.run([runtime, "--home", str(home), "init", "--workspace", str(workspace),
                        "--name", "Vocal Split", "--provider", provider, "--model", model], check=True)
    base = [runtime, "--home", str(home)]
    inspected = json.loads(subprocess.check_output(base + ["config-inspect"], text=True))
    config = inspected["config"]
    if config["provider"]["kind"] != provider or config["provider"]["model"] != model:
        raise SystemExit("Existing agent uses a different provider/model. Nothing changed. Choose a new --home for a separate agent, or explicitly reconfigure the runtime with its own configure-provider command.")
    if Path(config["workspace"]).resolve() != workspace:
        raise SystemExit("Existing agent uses a different workspace. Nothing changed. Pass its workspace or choose a new --home.")
    config["instructions"] = INSTRUCTIONS
    config["mode"] = "ask"
    config["allow_client_stdio_mcp"] = False
    config["allowed_mcp_mutations"] = []
    candidate = home / ("vocal-split-candidate-" + uuid.uuid4().hex + ".json")
    candidate.write_text(json.dumps(config, indent=2))
    candidate.chmod(0o600)
    try:
        subprocess.run(base + ["config-validate", str(candidate)], check=True)
        subprocess.run(base + ["configure", str(candidate), "--expected-revision", inspected["revision"]], check=True)
    finally:
        candidate.unlink(missing_ok=True)
    home.chmod(0o700)
    print("Constellation configured. API keys remain in the server environment. Provider access has not been tested.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", default=".tools/runtime/agent-runtime", help="Path to a verified Constellation runtime executable")
    parser.add_argument("--home", default=".agent", help="Private runtime home, outside the agent workspace")
    parser.add_argument("--workspace", default=".data/agent-workspace", help="Dedicated empty workspace; no access to app source")
    parser.add_argument("--provider", default="openai")
    parser.add_argument("--model", default="gpt-6.1-sol", help="Model supplied by your selected provider")
    args = parser.parse_args()
    configure(args.runtime, args.home, args.workspace, args.provider, args.model)


if __name__ == "__main__":
    main()
