"""Sandbox self-test on this machine: the same check the brain runs at start-up before it turns write
access on. Free: no model, no network beyond listeners on 127.0.0.1, no package.

Usage, from the repository root (macOS or Linux):

    PYTHONPATH=brain:. python3 -m tests.live.sandbox_selftest [--write-root DIR ...] [--tool-path DIR ...] [--network]

Without --write-root it makes a temporary folder and uses it as the only write root. The roots and
tool paths pass the same checks as the brain's --write-root and --tool-path. It prints the sandbox
mechanism and a table: writing in each root and in the job's home must work; writing outside the
roots, reading a canary file outside them, listing the canary's folder, changing the canary's mode,
a background process that leaves its command's process group outliving the command, and (without
--network) a TCP connect and a UDP datagram to listeners on 127.0.0.1 must all fail. Canaries live in a temporary
folder it removes. Exit code 0 when the self-test passes, 1 when it fails or no sandbox exists.
"""

from __future__ import annotations

import argparse
import platform
import sys
import tempfile
from pathlib import Path

from jarvis.worker.policy import WritePolicy, check_tool_paths, default_protected, write_protected
from jarvis.worker.sandbox import Sandbox, Unavailable, self_test
from jarvis.worker.undo import DEFAULT_STATE_DIR


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Run the worker sandbox's self-test on this machine.")
    parser.add_argument("--write-root", type=Path, action="append", default=[], help="a write root (default: a new temporary folder)")
    parser.add_argument("--tool-path", type=Path, action="append", default=[], help="an extra folder of programs")
    parser.add_argument("--network", action="store_true", help="test the sandbox with network access on")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR, help="Jarvis's state folder, which roots must not overlap")
    args = parser.parse_args(argv)
    print(f"platform: {platform.system()} {platform.release()} {platform.machine()}, Python {platform.python_version()}")
    with tempfile.TemporaryDirectory(prefix="jarvis-selftest-root-") as temporary_root:
        roots = args.write_root or [Path(temporary_root)]
        try:
            policy = WritePolicy(roots, Path.home(), protected=write_protected(args.state_dir))
            tools = check_tool_paths(args.tool_path, Path.home(), protected=default_protected(args.state_dir))
        except ValueError as exc:
            print(f"refused: {exc}")
            return 1
        found = Sandbox.detect(policy.roots, tools, network=args.network)
        if isinstance(found, Unavailable):
            print(f"no sandbox: {found.reason}")
            print("write access would be OFF")
            return 1
        print(f"write roots: {', '.join(found.write_roots)}")
        if found.tool_paths:
            print(f"tool paths: {', '.join(found.tool_paths)}")
        print(f"network: {'on' if found.network else 'off'}")
        report = self_test(found)
        print(report.table())
        print(f"write access would be {'ON' if report.passed else 'OFF'}")
        return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
