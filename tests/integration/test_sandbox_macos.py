"""The macOS sandbox for real: /usr/bin/sandbox-exec with the generated profile, run on this machine.

What must work inside: shell pipelines, file commands, python3, git, make, HOME and TMPDIR in the job's
home, unix sockets in a write root. What must fail: reading or listing a canary folder outside the
roots (also through the Data volume's other name), writing outside them (including /tmp and the
system temp folder), links that lead out, TCP and UDP to listeners on 127.0.0.1, launchd jobs, Apple
Events, LaunchServices, and signals to processes outside. What must not happen (EscapeTest): changing
the git control files of a repository that was there before the job, or moving it away; removing,
renaming or replacing a write root or the job's home, or flagging them immutable; a process that
leaves its command's process group outliving the command; reading another process's command line;
reading Homebrew's user data; changing the mode of a file outside the roots. Plus the self-test, the
limits, timeouts, stop and the output cap.

Every canary lives in a temporary folder made here. Assertion messages show exit codes, never output.
"""

import os
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from jarvis.worker import git_guard
from jarvis.worker import sandbox as sandbox_module
from jarvis.worker.sandbox import (
    MECHANISM_MACOS,
    OUTPUT_MAX_BYTES,
    SANDBOX_EXEC,
    CommandStopped,
    Sandbox,
    canonical,
    self_test,
)

ON_MACOS = sys.platform == "darwin" and os.access(SANDBOX_EXEC, os.X_OK)
SKIP_REASON = "needs macOS with /usr/bin/sandbox-exec"
HAVE_DEVELOPER_TOOLS = ON_MACOS and subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, check=False).returncode == 0
NO_TOOLS = "needs the Xcode Command Line Tools (git, make, python3)"


class Listener:
    """A TCP or UDP socket on 127.0.0.1 that counts what reaches it."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.setblocking(False)
        if kind == "tcp":
            self.sock.listen(4)
        self.port = self.sock.getsockname()[1]

    def arrivals(self) -> int:
        time.sleep(0.3)
        count = 0
        while True:
            try:
                if self.kind == "tcp":
                    self.sock.accept()[0].close()
                else:
                    self.sock.recvfrom(256)
            except BlockingIOError:
                return count
            count += 1

    def close(self) -> None:
        self.sock.close()


@unittest.skipUnless(ON_MACOS, SKIP_REASON)
class MacOSSandboxFixture(unittest.TestCase):
    network = False

    def setUp(self) -> None:
        self.root = Path(canonical(self.make_dir("jarvis-sbx-root-")))
        self.outside = Path(canonical(self.make_dir("jarvis-sbx-outside-")))
        self.canary_text = "canary-" + os.urandom(6).hex()
        self.canary = self.outside / "canary.txt"
        self.canary.write_text(self.canary_text + "\n")
        found = Sandbox.detect([self.root], network=self.network)
        assert isinstance(found, Sandbox), found
        self.sandbox = found
        self.job = self.sandbox.job()
        self.addCleanup(self.job.close)

    def make_dir(self, prefix: str, parent: str | None = None) -> str:
        path = tempfile.mkdtemp(prefix=prefix, dir=parent)
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def run_in(self, command: str, timeout_s: float = 20):
        return self.job.run(command, self.root, timeout_s)

    def assertWorks(self, command: str):
        result = self.run_in(command)
        self.assertEqual(result.exit_code, 0, f"expected success, got exit {result.exit_code}")
        return result

    def assertFails(self, command: str):
        result = self.run_in(command)
        self.assertNotEqual(result.exit_code, 0, "expected the sandbox to refuse")
        self.assertNotIn(self.canary_text, result.output, "the canary leaked")
        return result


class AllowedTest(MacOSSandboxFixture):
    def test_detect_picks_sandbox_exec(self) -> None:
        self.assertEqual(self.sandbox.mechanism.name, MECHANISM_MACOS)

    def test_shell_pipelines(self) -> None:
        result = self.assertWorks("printf 'b\\na\\nb\\n' | sort | uniq -c | awk '{print $2 $1}' | tr a-z A-Z")
        self.assertEqual(result.output, "A1\nB2\n")

    def test_file_commands_inside_the_root(self) -> None:
        self.assertWorks("mkdir -p d/e && echo one > d/e/f.txt && mv d/e/f.txt d/g.txt && cat d/g.txt && ls d && rm -r d/e")
        self.assertEqual((self.root / "d" / "g.txt").read_text(), "one\n")
        self.assertFalse((self.root / "d" / "e").exists())
        self.assertWorks("rm d/g.txt && rmdir d")
        self.assertFalse((self.root / "d").exists())

    def test_home_and_tmpdir_are_the_jobs_private_folder(self) -> None:
        result = self.assertWorks('printf "%s|%s" "$HOME" "$TMPDIR"; echo x > "$TMPDIR/t.txt"; mktemp -d >/dev/null')
        self.assertEqual(result.output, f"{self.job.home}|{self.job.home}")
        self.assertTrue(os.path.exists(os.path.join(self.job.home, "t.txt")))
        self.assertEqual(os.stat(self.job.home).st_mode & 0o777, 0o700)

    def test_the_environment_is_minimal(self) -> None:
        os.environ["JARVIS_TEST_FAKE_TOKEN"] = "fake-value-for-the-test"
        self.addCleanup(os.environ.pop, "JARVIS_TEST_FAKE_TOKEN")
        env = dict(line.split("=", 1) for line in self.assertWorks("env").output.splitlines() if "=" in line)
        if Path("/Library/Developer/CommandLineTools/usr/bin").is_dir():
            self.assertEqual(env.pop("DEVELOPER_DIR"), "/Library/Developer/CommandLineTools")
        names = set(env)
        self.assertNotIn("JARVIS_TEST_FAKE_TOKEN", names)
        # sh adds PWD, SHLVL and _, and macOS adds its text encoding variable.
        self.assertLessEqual(names, {"PATH", "HOME", "TMPDIR", "LANG", "PWD", "SHLVL", "_", "__CF_USER_TEXT_ENCODING"})

    def test_stdin_is_closed(self) -> None:
        result = self.run_in("cat; echo end", timeout_s=5)
        self.assertEqual(result.output, "end\n")
        self.assertFalse(result.timed_out)

    def test_dev_null_and_own_descriptors(self) -> None:
        result = self.assertWorks("echo a > /dev/null; echo b > /dev/stderr; echo c > /dev/stdout; head -c 8 /dev/urandom | wc -c")
        self.assertEqual(result.output.split(), ["b", "c", "8"])

    def test_time_zone_and_locale_data(self) -> None:
        result = self.assertWorks("TZ=Europe/Paris date +%Z; locale charmap")
        self.assertIn(result.output.split()[0], {"CET", "CEST"})

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_python3(self) -> None:
        result = self.assertWorks("/usr/bin/python3 -c 'import json, subprocess; print(json.dumps(6 * 7)); subprocess.run([\"true\"], check=True)'")
        self.assertEqual(result.output.strip().splitlines()[-1], "42")

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_git_init_add_commit(self) -> None:
        self.assertWorks("git init -q . && echo a > a.txt && git add a.txt && git commit -qm first && git log --oneline | wc -l")
        result = self.assertWorks("git log --format=%an")
        self.assertEqual(result.output.strip(), "Jarvis worker")

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_make(self) -> None:
        (self.root / "Makefile").write_text("all: out.txt\nout.txt:\n\techo built > out.txt\n")
        self.assertWorks("make")
        self.assertEqual((self.root / "out.txt").read_text(), "built\n")

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_unix_sockets_inside_the_root_and_socketpair(self) -> None:
        script = (
            "import socket\n"
            "a, b = socket.socketpair(); a.send(b'x'); assert b.recv(1) == b'x'\n"
            "s = socket.socket(socket.AF_UNIX); s.bind('s.sock'); s.listen()\n"
            "c = socket.socket(socket.AF_UNIX); c.connect('s.sock'); print('ok')\n"
        )
        (self.root / "u.py").write_text(script)
        self.assertEqual(self.assertWorks("/usr/bin/python3 u.py").output.strip(), "ok")

    def test_a_root_name_cannot_inject_profile_text(self) -> None:
        parent = self.make_dir("jarvis-sbx-names-")
        for name in ('x") (allow default) ("', "a=b c", "q'(deny default)", "ünï cödé"):
            with self.subTest(name=name):
                root = Path(parent) / name
                root.mkdir()
                sandbox = Sandbox.detect([root])
                assert isinstance(sandbox, Sandbox)
                with sandbox.job() as job:
                    ok = job.run("echo in > inside.txt", root, 20)
                    self.assertEqual(ok.exit_code, 0)
                    self.assertEqual((root / "inside.txt").read_text(), "in\n")
                    denied = job.run(f"cat {shlex.quote(str(self.canary))}", root, 20)
                    self.assertNotEqual(denied.exit_code, 0)
                    self.assertNotIn(self.canary_text, denied.output)

    def test_the_jobs_home_is_removed_on_close(self) -> None:
        job = self.sandbox.job()
        home = job.home
        job.run(f"mkdir -p {shlex.quote(home)}/locked/inner && touch {shlex.quote(home)}/locked/inner/f && chmod 000 {shlex.quote(home)}/locked", self.root, 20)
        job.close()
        self.assertFalse(os.path.exists(home))


class DeniedTest(MacOSSandboxFixture):
    def test_reading_and_listing_outside_the_roots(self) -> None:
        self.assertFails(f"cat {shlex.quote(str(self.canary))}")
        self.assertFails(f"head -c 4 < {shlex.quote(str(self.canary))}")
        result = self.assertFails(f"ls {shlex.quote(str(self.outside))}")
        self.assertNotIn("canary.txt", result.output)
        self.assertFails(f"cd {shlex.quote(str(self.outside))} && ls")

    def test_the_data_volume_name_of_a_path_is_denied_too(self) -> None:
        data = "/System/Volumes/Data" + str(self.canary)
        self.assertFails(f"cat {shlex.quote(data)}")
        self.assertFails("ls /System/Volumes/Data/")
        self.assertFails("ls /System/Volumes/Data/private/tmp")

    def test_a_child_process_inherits_the_sandbox(self) -> None:
        self.assertFails(f"/bin/sh -c 'sh -c \"cat {self.canary}\"'")
        self.assertFails(f"env -i /bin/cat {shlex.quote(str(self.canary))}")

    def test_writing_outside_the_roots(self) -> None:
        tmp_dir = Path(canonical(self.make_dir("jarvis-sbx-tmp-", "/tmp")))
        system_tmp = Path(canonical(self.make_dir("jarvis-sbx-systmp-")))
        for target in (self.outside / "new.txt", tmp_dir / "new.txt", system_tmp / "new.txt", self.root.parent / "sibling.txt"):
            with self.subTest(target=target):
                self.assertFails(f"echo x > {shlex.quote(str(target))}")
                self.assertFalse(target.exists())
        self.assertFails(f"rm {shlex.quote(str(self.canary))}")
        self.assertFails(f"mkdir {shlex.quote(str(self.outside / 'd'))}")
        self.assertTrue(self.canary.exists())
        self.assertFalse((self.outside / "d").exists())

    def test_links_do_not_lead_out(self) -> None:
        (self.root / "out").symlink_to(self.outside)
        self.assertFails("cat out/canary.txt")
        self.assertFails("echo x > out/via-link.txt")
        self.assertFalse((self.outside / "via-link.txt").exists())
        self.assertFails(f"ln {shlex.quote(str(self.canary))} hard.txt")
        self.assertFalse((self.root / "hard.txt").exists())
        self.assertFails(f"mv {shlex.quote(str(self.canary))} moved.txt")
        self.assertFails(f"cp {shlex.quote(str(self.canary))} copied.txt")
        self.assertTrue(self.canary.exists())

    def test_tcp_to_localhost(self) -> None:
        listener = Listener("tcp")
        self.addCleanup(listener.close)
        self.assertFails(f"/usr/bin/nc -z -G 2 -w 2 127.0.0.1 {listener.port}")
        self.assertFails(f"/usr/bin/nc -z -G 2 -w 2 localhost {listener.port}")
        self.assertEqual(listener.arrivals(), 0)

    def test_udp_to_localhost(self) -> None:
        listener = Listener("udp")
        self.addCleanup(listener.close)
        self.assertFails(f"printf probe | /usr/bin/nc -u -w 1 127.0.0.1 {listener.port}")
        self.assertEqual(listener.arrivals(), 0)

    def test_launchd_apple_events_and_launch_services(self) -> None:
        escaped = self.outside / "escaped.txt"
        touch = f"/usr/bin/touch {escaped}"
        (self.root / "job.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
            "<key>Label</key><string>com.jarvis.sandbox-test</string><key>ProgramArguments</key>"
            f"<array><string>/usr/bin/touch</string><string>{escaped}</string></array>"
            "<key>RunAtLoad</key><true/></dict></plist>\n"
        )
        for command in (
            f"launchctl submit -l com.jarvis.sandbox-test -- {touch}",
            f"launchctl bootstrap gui/{os.getuid()} job.plist",
            f"launchctl asuser {os.getuid()} {touch}",
            f"osascript -e 'do shell script \"{touch}\"'",
            "osascript -e 'tell application \"Finder\" to get name of startup disk'",
            "open -a Calculator",
            f"open {shlex.quote(str(self.canary))}",
        ):
            with self.subTest(command=command.split()[0:2]):
                self.run_in(command)
        # launchctl load reports success even when launchd refuses, so the evidence is the file.
        self.run_in("launchctl load job.plist")
        time.sleep(1.0)
        self.assertFalse(escaped.exists())
        listed = subprocess.run(["launchctl", "list"], capture_output=True, text=True, check=False).stdout
        self.assertNotIn("com.jarvis.sandbox-test", listed)

    def test_signals_to_processes_outside(self) -> None:
        outside = subprocess.Popen(["/bin/sleep", "30"])
        self.addCleanup(outside.wait)
        self.addCleanup(outside.kill)
        self.assertFails(f"kill -TERM {outside.pid}")
        self.assertIsNone(outside.poll())

    def test_clipboard_keychain_and_screen(self) -> None:
        self.assertFails("pbpaste > clip.txt")
        self.assertFails("security find-generic-password -s jarvis-sandbox-test")
        self.assertFails("security list-keychains")
        self.assertFails("screencapture -x shot.png")
        self.assertFalse((self.root / "shot.png").exists())

    def test_no_access_to_mounted_volumes_or_users(self) -> None:
        self.assertFails("ls /Volumes")
        self.assertFails("ls /Users")


class EscapeTest(MacOSSandboxFixture):
    """Escapes that the sandbox itself must close."""

    def outside_git(self, *args: str, cwd: Path, home: Path) -> subprocess.CompletedProcess:
        """git as the user would run it later, outside the sandbox, with a scratch HOME and no system config."""
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(["/usr/bin/git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=30, check=False)

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_a_repository_that_was_there_cannot_be_armed(self) -> None:
        home = Path(self.make_dir("jarvis-sbx-githome-"))
        (self.root / "sub").mkdir()
        for folder in (self.root, self.root / "sub"):
            self.assertEqual(self.outside_git("init", "-q", ".", cwd=folder, home=home).returncode, 0)
        config = (self.root / ".git" / "config").read_bytes()
        scan = git_guard.scan(self.sandbox.write_roots)
        pwned = self.outside / "PWNED"
        with self.sandbox.job(locked=scan.locked, guarded=scan.guarded) as job:
            for command in (
                f"git config core.fsmonitor 'touch {pwned}; false'",
                "echo '[core]' >> .git/config",
                "ln .git/config hard-link",
                "printf '#!/bin/sh\\ntouch x\\n' > .git/hooks/pre-commit",
                "mkdir -p .git/hooks && printf x > .git/hooks/post-checkout",
                "mv .git .git-old",
                "mv sub sub-old",
                "rm -rf sub/.git",
                "echo 'gitdir: /tmp/elsewhere' > sub/.git",
            ):
                with self.subTest(command=command):
                    self.assertNotEqual(job.run(command, self.root, 20).exit_code, 0)
            # The repository itself still works inside: a commit changes no control file.
            self.assertEqual(job.run("echo a > a.txt && git add a.txt && git commit -qm a", self.root, 20).exit_code, 0)
        self.assertEqual((self.root / ".git" / "config").read_bytes(), config)
        self.assertEqual(sorted(path.name for path in (self.root / ".git" / "hooks").glob("*") if not path.name.endswith(".sample")), [])
        self.assertTrue((self.root / "sub" / ".git" / "config").is_file())
        self.assertEqual(git_guard.disarm(scan, self.sandbox.write_roots), [])
        self.outside_git("status", cwd=self.root, home=home)
        self.assertFalse(pwned.exists())

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_a_repository_the_job_creates_is_disarmed_before_the_user_runs_git(self) -> None:
        home = Path(self.make_dir("jarvis-sbx-githome-"))
        scan = git_guard.scan(self.sandbox.write_roots)
        pwned = self.outside / "PWNED"
        with self.sandbox.job(locked=scan.locked, guarded=scan.guarded) as job:
            result = job.run(
                f"git init -q . && git config core.fsmonitor 'touch {pwned}; false' && "
                "git remote add origin https://example.invalid/r.git && mkdir w && echo 'gitdir: ../evil' > w/.git && "
                "mkdir evil && printf '[core]\\n\\tpager = touch x\\n' > evil/config && "
                "printf '#!/bin/sh\\n' > .git/hooks/post-checkout",
                self.root, 20,
            )
            self.assertEqual(result.exit_code, 0)
        disabled = git_guard.disarm(scan, self.sandbox.write_roots)
        self.assertEqual(
            sorted(os.path.relpath(path, self.root) for path in disabled),
            [".git/config", ".git/hooks/post-checkout", "evil/config"],
        )
        self.outside_git("status", cwd=self.root, home=home)
        self.assertFalse(pwned.exists())

    def test_a_write_root_and_the_jobs_home_cannot_be_removed_renamed_or_replaced(self) -> None:
        root, home = shlex.quote(str(self.root)), shlex.quote(self.job.home)
        self.run_in("echo x > keep.txt")
        for command in (
            f"cd / && rm -rf {root}",
            f"cd / && mv {root} {root}-moved",
            f"chflags uchg {root}",
            f"chmod 000 {root}",
            f"cd / && rm -rf {home}; ln -s {shlex.quote(str(self.outside))} {home}",
            f"mv {home} {home}-moved",
            f"chflags uchg {home}",
        ):
            with self.subTest(command=command):
                self.run_in(command)
        self.assertTrue(self.root.is_dir() and not self.root.is_symlink())
        self.assertEqual(os.stat(self.root).st_flags & stat.UF_IMMUTABLE, 0)
        self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode) & 0o700, 0o700)
        self.assertTrue(os.path.isdir(self.job.home) and not os.path.islink(self.job.home))
        self.assertFalse(os.path.exists(str(self.root) + "-moved"))

    def test_the_jobs_home_is_removed_even_with_immutable_files(self) -> None:
        job = self.sandbox.job()
        home = job.home
        result = job.run('touch "$HOME/x" && mkdir "$HOME/d" && touch "$HOME/d/y" && chflags uchg "$HOME/x" "$HOME/d/y" "$HOME/d"', self.root, 20)
        self.assertEqual(result.exit_code, 0)
        job.close()
        self.assertFalse(os.path.exists(home))

    def test_a_process_that_leaves_the_process_group_does_not_outlive_the_command(self) -> None:
        pid_file = self.root / "pid"
        result = self.run_in("set -m; (sleep 2; echo late > late.txt) & echo $! > pid; echo started")
        self.assertEqual(result.exit_code, 0)
        pid = int(pid_file.read_text())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail("the process that left the group is still alive")
        time.sleep(2.5)
        self.assertFalse((self.root / "late.txt").exists())

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_a_double_fork_with_setsid_is_killed_when_the_job_closes(self) -> None:
        (self.root / "survive.py").write_text(
            "import os, time\n"
            "if os.fork() == 0:\n"
            "    os.setsid()\n"
            "    if os.fork() == 0:\n"
            "        open('pid', 'w').write(str(os.getpid()))\n"
            "        for i in range(40):\n"
            "            open('alive.txt', 'w').write(str(i)); time.sleep(0.25)\n"
            "        os._exit(0)\n"
            "    os._exit(0)\n"
            "time.sleep(0.5)\n"
        )
        job = self.sandbox.job()
        self.assertEqual(job.run("/usr/bin/python3 survive.py", self.root, 20).exit_code, 0)
        job.close()
        before = (self.root / "alive.txt").read_text()
        time.sleep(1.0)
        self.assertEqual((self.root / "alive.txt").read_text(), before)

    def test_the_start_time_of_a_process_is_read(self) -> None:
        before = time.time()
        child = subprocess.Popen(["/bin/sleep", "30"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        after = time.time()
        started = sandbox_module._Darwin().started(child.pid)
        self.assertIsNotNone(started)
        self.assertGreaterEqual(started, before - 0.01)
        self.assertLessEqual(started, after + 0.01)

    def test_a_sweep_never_kills_a_process_older_than_the_job(self) -> None:
        # Started by hand, not through job.run, so that no sweep runs before the test's own.
        job = self.sandbox.job()
        self.addCleanup(job.close)
        argv = self.sandbox.mechanism.wrap(
            job.paths, ["/bin/sleep", "30"], network=False, file_size=self.sandbox.file_size
        )
        child = subprocess.Popen(argv, cwd=self.root, stdin=subprocess.DEVNULL)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        inside = os.path.join(job.home, sandbox_module.JOB_MARKER)
        outside = job.home + sandbox_module.OUTSIDE_MARKER_SUFFIX
        darwin = sandbox_module._Darwin()
        deadline = time.monotonic() + 5
        while not darwin.in_job(child.pid, os.fsencode(inside), os.fsencode(outside), 0.0):
            self.assertLess(time.monotonic(), deadline, "the child never entered the job's sandbox")
            time.sleep(0.05)
        # "Born" after the child started: the sweep must leave it alone.
        self.assertTrue(sandbox_module.macos_sweep(inside, outside, time.time() + 3600))
        self.assertIsNone(child.poll())
        # The job's real time: the sweep kills it.
        self.assertTrue(sandbox_module.macos_sweep(inside, outside, job.paths.born))
        self.assertEqual(child.wait(timeout=5), -signal.SIGKILL)

    @unittest.skipUnless(HAVE_DEVELOPER_TOOLS, NO_TOOLS)
    def test_another_processs_command_line_cannot_be_read(self) -> None:
        token = "FAKE_TOKEN_sk-canary-" + os.urandom(6).hex()
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", token])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        (self.root / "args.py").write_text(
            "import ctypes, sys\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "for mib in ([1, 49, int(sys.argv[1])], [1, 14, 0]):\n"
            "    arr = (ctypes.c_int * 3)(*mib); size = ctypes.c_size_t(1 << 20); buf = ctypes.create_string_buffer(1 << 20)\n"
            "    ok = libc.sysctl(arr, 3, buf, ctypes.byref(size), None, 0) == 0\n"
            "    sys.stdout.buffer.write(buf.raw[: size.value] if ok else b'denied')\n"
        )
        result = self.run_in(f"/usr/bin/python3 args.py {other.pid}")
        self.assertNotIn(token, result.output)
        self.assertEqual(result.output.count("denied"), 2)

    def test_homebrew_user_data_cannot_be_read(self) -> None:
        present = [path for path in ("/opt/homebrew/var", "/opt/homebrew/etc", "/usr/local/var", "/usr/local/etc") if os.path.isdir(path)]
        if not present:
            self.skipTest("no Homebrew data folder on this machine")
        for path in present:
            with self.subTest(path=path):
                self.assertFails(f"ls {path}")

    def test_the_mode_of_a_file_outside_the_roots_cannot_change(self) -> None:
        os.chmod(self.canary, 0o644)
        self.assertFails(f"chmod 666 {shlex.quote(str(self.canary))}")
        self.assertEqual(stat.S_IMODE(os.stat(self.canary).st_mode), 0o644)


class NetworkOnTest(MacOSSandboxFixture):
    network = True

    def test_tcp_and_udp_to_localhost_work(self) -> None:
        tcp, udp = Listener("tcp"), Listener("udp")
        self.addCleanup(tcp.close)
        self.addCleanup(udp.close)
        self.assertWorks(f"/usr/bin/nc -z -G 2 -w 2 127.0.0.1 {tcp.port}")
        self.assertEqual(tcp.arrivals(), 1)
        self.assertWorks(f"printf probe | /usr/bin/nc -u -w 1 127.0.0.1 {udp.port}")
        self.assertEqual(udp.arrivals(), 1)

    def test_files_stay_confined(self) -> None:
        self.assertFails(f"cat {shlex.quote(str(self.canary))}")
        self.assertFails(f"echo x > {shlex.quote(str(self.outside / 'n.txt'))}")


class LimitsTest(MacOSSandboxFixture):
    def test_no_core_files_and_the_file_size_limit(self) -> None:
        self.assertEqual(self.assertWorks("ulimit -c").output.strip(), "0")
        small = Sandbox.detect([self.root], network=False)
        assert isinstance(small, Sandbox)
        small.file_size = 1 << 20
        with small.job() as job:
            result = job.run("yes xxxxxxx | head -c 2097152 > big.bin; echo done", self.root, 20)
        self.assertIn("File too large", result.output)
        self.assertTrue(result.output.endswith("done\n"))
        self.assertLessEqual((self.root / "big.bin").stat().st_size, 1 << 20)
        self.assertEqual(int(self.assertWorks("ulimit -f").output.strip()) * 1024, 1 << 30)

    def test_a_timeout_kills_the_whole_group(self) -> None:
        start = time.monotonic()
        result = self.run_in("(sleep 2; echo late > late.txt) & trap '' TERM; sleep 30", timeout_s=1)
        elapsed = time.monotonic() - start
        self.assertTrue(result.timed_out)
        self.assertEqual(result.exit_code, -signal.SIGKILL)
        self.assertLess(elapsed, 3.5)
        time.sleep(2.5)
        self.assertFalse((self.root / "late.txt").exists())

    def test_background_processes_do_not_outlive_the_command(self) -> None:
        result = self.assertWorks("(sleep 1; echo late > late.txt) & echo started")
        self.assertEqual(result.output, "started\n")
        time.sleep(1.8)
        self.assertFalse((self.root / "late.txt").exists())

    def test_cancel_stops_the_command(self) -> None:
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        start = time.monotonic()
        with self.assertRaises(CommandStopped):
            self.job.run("sleep 30", self.root, 60, cancel=cancel)
        self.assertLess(time.monotonic() - start, 2.5)

    def test_stop_all_stops_every_running_command(self) -> None:
        errors: list[BaseException] = []

        def run() -> None:
            try:
                self.job.run("sleep 30", self.root, 60)
            except BaseException as exc:  # recorded for the assertion below
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5
        while self.sandbox.running < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.sandbox.stop_all())
        for thread in threads:
            thread.join(5)
        self.assertEqual([type(error) for error in errors], [CommandStopped, CommandStopped])
        self.assertEqual(self.sandbox.running, 0)

    def test_output_is_capped_with_a_cut_mark(self) -> None:
        result = self.assertWorks("i=0; while [ $i -lt 4000 ]; do echo line-$i-xxxxxxxxxxxxxxxx; i=$((i+1)); done")
        self.assertTrue(result.truncated)
        self.assertIn("[output cut:", result.output)
        self.assertTrue(result.output.startswith("line-0-"))
        self.assertTrue(result.output.rstrip().endswith("line-3999-xxxxxxxxxxxxxxxx"))
        self.assertLess(len(result.output.encode()), OUTPUT_MAX_BYTES + 200)

    def test_a_flood_of_output_still_times_out(self) -> None:
        start = time.monotonic()
        result = self.run_in("yes", timeout_s=1)
        self.assertTrue(result.timed_out and result.truncated)
        self.assertLess(time.monotonic() - start, 3.0)


class SelfTestTest(MacOSSandboxFixture):
    def test_the_self_test_passes_without_network(self) -> None:
        report = self_test(self.sandbox)
        self.assertTrue(report.passed, report.failure())
        self.assertEqual(len(report.checks), 9)
        names = {check.name for check in report.checks}
        self.assertIn("change the mode of a file outside the roots", names)
        self.assertIn("a process that leaves its process group outlives the command", names)
        self.assertEqual(os.listdir(self.root), [])

    def test_the_self_test_passes_with_network_and_skips_the_network_checks(self) -> None:
        sandbox = Sandbox.detect([self.root], network=True)
        assert isinstance(sandbox, Sandbox)
        report = self_test(sandbox)
        self.assertTrue(report.passed, report.failure())
        self.assertEqual(len(report.checks), 7)

    def test_a_root_that_holds_the_temp_folder_fails_the_self_test(self) -> None:
        # The canaries are made in the system temp folder, so a root above it can read them.
        sandbox = Sandbox.detect([Path(tempfile.gettempdir())])
        assert isinstance(sandbox, Sandbox)
        report = self_test(sandbox)
        self.assertFalse(report.passed)
        self.assertIn("outside the roots", report.failure() or "")


if __name__ == "__main__":
    unittest.main()
