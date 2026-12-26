"""The sandbox: the macOS profile and its parameters, the Linux structs and BPF program byte for byte
(and run through a small BPF interpreter), detection, the launcher's limits, the command runner
(timeouts, stop, the output cap, the environment) with a test mechanism that adds no sandbox, and the
self-test's fail-closed logic. The real sandbox runs in tests/integration/test_sandbox_macos.py."""

import os
import shlex
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from jarvis.worker import sandbox_launch as launch
from jarvis.worker.sandbox import (
    LAUNCHER,
    MECHANISM_LINUX,
    MECHANISM_MACOS,
    OUTPUT_HEAD_BYTES,
    OUTPUT_MAX_BYTES,
    SANDBOX_EXEC,
    CommandStopped,
    JobPaths,
    LinuxMechanism,
    MacOSMechanism,
    Sandbox,
    SelfTestReport,
    Check,
    Unavailable,
    WriteAccess,
    _Output,
    _remove_tree,
    canonical,
    macos_profile,
    prepare_write_access,
    self_test,
)


# A test mechanism: runs the program with no sandbox at all, so the runner and the self-test's logic
# can be tested anywhere. A real sandbox must make the self-test pass; this one must make it fail.

class Unsandboxed:
    name = "none (test)"

    def __init__(self, *, probe_works: bool = True, sweep_works: bool = True) -> None:
        self.probe_works = probe_works
        self.sweep_works = sweep_works
        self.sweeps = 0

    def wrap(self, paths, program, *, network, file_size):
        return list(program)

    def probe(self, paths, kind, target, *, network, file_size):
        code = f"from jarvis.worker.sandbox_launch import probe; probe({kind!r}, {target!r})"
        return [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(Path(launch.__file__).parents[2])!r}); {code}"]

    def probe_outside(self, kind, port):
        if self.probe_works:
            launch.probe(kind, str(port))

    def sweep(self, paths):
        # No sandbox, so nothing marks the job's processes: a process that left its group survives.
        self.sweeps += 1
        return self.sweep_works


class Refusing(Unsandboxed):
    """Every command fails, as a sandbox that denies everything would."""

    def wrap(self, paths, program, *, network, file_size):
        return ["/bin/sh", "-c", "exit 1"]


def tmp_dir(test: unittest.TestCase) -> Path:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return Path(canonical(tmp.name))


# The macOS profile.

class MacOSProfileTest(unittest.TestCase):
    def test_paths_are_parameters_never_profile_text(self) -> None:
        nasty = '/private/tmp/x") (allow default) ("'
        profile, params = macos_profile(["/usr", "/bin"], [nasty, "/private/tmp/a=b"], network=False)
        self.assertNotIn('x") (allow default)', profile)
        self.assertNotIn("/private/tmp", profile)
        self.assertEqual(params["WRITE_0"], nasty)
        self.assertEqual(params["WRITE_1"], "/private/tmp/a=b")
        self.assertEqual(params["READ_0"], "/usr")
        self.assertIn('(subpath (param "WRITE_0"))', profile)
        # The profile text is the same whatever the folder names are.
        other, _ = macos_profile(["/opt/a", "/opt/b"], ["/x/1", "/y/2"], network=False)
        self.assertEqual([line for line in profile.splitlines() if "META" not in line],
                         [line for line in other.splitlines() if "META" not in line])

    def test_deny_by_default_and_rule_order(self) -> None:
        profile, _ = macos_profile(["/usr", "/System"], ["/private/tmp/w"], network=False)
        lines = profile.splitlines()
        self.assertEqual(lines[:2], ["(version 1)", "(deny default)"])
        read = lines.index('(allow file-read* (subpath (param "READ_0")) (subpath (param "READ_1")))')
        deny_volumes = lines.index('(deny file-read* file-write* (subpath "/System/Volumes"))')
        write = lines.index('(allow file-read* file-write* (subpath (param "WRITE_0")))')
        self.assertLess(read, deny_volumes)
        self.assertLess(deny_volumes, write)
        self.assertIn('(allow process-exec (subpath (param "READ_0")) (subpath (param "READ_1")) (subpath (param "WRITE_0")))', lines)
        self.assertNotIn("(allow network", " ".join(line for line in lines if "unix-socket" not in line))
        self.assertNotIn("mach-lookup", profile)
        self.assertNotIn("(allow default)", profile)

    def test_parent_folders_may_only_be_stat_ed(self) -> None:
        profile, params = macos_profile(["/usr"], ["/private/tmp/a/b"], network=False)
        metas = {value for key, value in params.items() if key.startswith("META_")}
        self.assertEqual(metas, {"/private", "/private/tmp", "/private/tmp/a"})
        meta_line = next(line for line in profile.splitlines() if line.startswith("(allow file-read-metadata"))
        self.assertIn('(literal (param "META_0"))', meta_line)
        self.assertNotIn("subpath", meta_line)

    def test_unix_sockets_only_in_the_write_trees(self) -> None:
        profile, _ = macos_profile(["/usr"], ["/w1", "/w2"], network=False)
        line = next(line for line in profile.splitlines() if "unix-socket" in line)
        self.assertEqual(
            line,
            '(allow network-bind network-outbound (local unix-socket (subpath (param "WRITE_0"))) '
            '(remote unix-socket (subpath (param "WRITE_0"))) (local unix-socket (subpath (param "WRITE_1"))) '
            '(remote unix-socket (subpath (param "WRITE_1"))))',
        )

    def test_network_adds_ip_and_the_resolver(self) -> None:
        off, _ = macos_profile(["/usr"], ["/w"], network=False)
        on, _ = macos_profile(["/usr"], ["/w"], network=True)
        added = [line for line in on.splitlines() if line not in off.splitlines()]
        self.assertEqual(
            added,
            [
                "(allow network-bind network-outbound network-inbound (local ip) (remote ip))",
                '(allow network-outbound (remote unix-socket (literal "/private/var/run/mDNSResponder")))',
                '(allow file-read* (literal "/private/var/run/resolv.conf"))',
            ],
        )

    def test_locked_and_guarded_paths_are_parameters(self) -> None:
        nasty = '/w/repo") (allow default) ("'
        profile, params = macos_profile(["/usr"], ["/w", "/home"], network=False, locked=[nasty], guarded=["/w/.git/config"])
        self.assertNotIn("(allow default)", profile)
        self.assertEqual({params[key] for key in params if key.startswith("LOCK_")}, {"/w", "/home", nasty})
        self.assertEqual(params["GUARD_0"], "/w/.git/config")
        lines = profile.splitlines()
        lock = next(line for line in lines if "LOCK_0" in line)
        # The write trees themselves and the locked paths: no remove, rename, replace, chmod or chflags.
        self.assertTrue(lock.startswith("(deny file-write-create file-write-unlink file-write-mode file-write-flags file-write-owner (literal (param"))
        self.assertIn('(deny file-write* (subpath (param "GUARD_0")))', lines)
        write = lines.index('(allow file-read* file-write* (subpath (param "WRITE_0")) (subpath (param "WRITE_1")))')
        self.assertGreater(lines.index(lock), write)
        self.assertGreater(lines.index('(deny file-write* (subpath (param "GUARD_0")))'), write)

    def test_other_processes_and_user_data_cannot_be_read(self) -> None:
        profile, _ = macos_profile(["/usr", "/opt/homebrew"], ["/w"], network=False)
        lines = profile.splitlines()
        sysctl = next(line for line in lines if line.startswith("(allow sysctl-read"))
        self.assertNotIn("kern.proc", sysctl)
        self.assertNotIn("(allow sysctl-read)", lines)
        self.assertLess(lines.index("(deny process-info*)"), lines.index("(allow process-info* (target self))"))
        read = lines.index('(allow file-read* (subpath (param "READ_0")) (subpath (param "READ_1")))')
        private = lines.index(
            '(deny file-read* (subpath "/opt/homebrew/var") (subpath "/opt/homebrew/etc") (subpath "/usr/local/var") '
            '(subpath "/usr/local/etc"))'
        )
        self.assertGreater(private, read)
        self.assertIn('(subpath "/opt/homebrew/etc/gitconfig")', lines[private + 1])

    def test_relative_paths_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            macos_profile(["usr"], ["/w"], network=False)
        with self.assertRaises(ValueError):
            macos_profile(["/usr"], ["w"], network=False)

    def test_the_wrapped_argv(self) -> None:
        paths = JobPaths(("/usr",), ("/w", "/home-of-job"), "/home-of-job")
        argv = MacOSMechanism().wrap(paths, ["/bin/sh", "-c", "echo hi"], network=False, file_size=123)
        self.assertEqual(argv[:7], [sys.executable, "-I", "-S", str(LAUNCHER), "--file-size", "123", "--"])
        self.assertEqual(argv[7], SANDBOX_EXEC)
        self.assertEqual(argv[-3:], ["/bin/sh", "-c", "echo hi"])
        defines = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-D"]
        self.assertIn("WRITE_0=/w", defines)
        self.assertIn("WRITE_1=/home-of-job", defines)
        self.assertEqual(argv[argv.index("-p") + 1].splitlines()[1], "(deny default)")


# The Linux structs and BPF program.

class LandlockStructTest(unittest.TestCase):
    def test_handled_rights_per_abi(self) -> None:
        self.assertEqual(launch.handled_fs(1), 0x1FFF)
        self.assertEqual(launch.handled_fs(2), 0x3FFF)
        self.assertEqual(launch.handled_fs(3), 0x7FFF)
        self.assertEqual(launch.handled_fs(4), 0x7FFF)
        self.assertEqual(launch.handled_fs(5), 0xFFFF)
        self.assertEqual(launch.handled_fs(8), 0xFFFF)

    def test_ruleset_attr_bytes(self) -> None:
        self.assertEqual(launch.ruleset_attr(4, network=False), struct.pack("<QQ", 0x7FFF, 3))
        self.assertEqual(launch.ruleset_attr(5, network=False), bytes.fromhex("ffff000000000000" "0300000000000000"))
        self.assertEqual(
            launch.ruleset_attr(6, network=False),
            bytes.fromhex("ffff000000000000" "0300000000000000" "0300000000000000"),
        )
        self.assertEqual(launch.ruleset_attr(8, network=False), launch.ruleset_attr(6, network=False))
        self.assertEqual(
            launch.ruleset_attr(6, network=True),
            bytes.fromhex("ffff000000000000" "0000000000000000" "0300000000000000"),
        )

    def test_below_abi_4_there_is_no_ruleset(self) -> None:
        for abi in (0, 1, 2, 3):
            with self.subTest(abi=abi), self.assertRaises(ValueError):
                launch.ruleset_attr(abi, network=False)

    def test_rule_rights(self) -> None:
        self.assertEqual(launch.path_rights(6, writable=False, is_dir=True), 0b1101)  # execute, read file, read dir
        self.assertEqual(launch.path_rights(6, writable=False, is_dir=False), 0b0101)
        self.assertEqual(launch.path_rights(6, writable=True, is_dir=True), 0xFFFF)
        self.assertEqual(launch.path_rights(6, writable=True, is_dir=False), 0xC007)  # file rights only
        self.assertEqual(launch.path_rights(4, writable=True, is_dir=True), 0x7FFF)

    def test_path_beneath_attr_is_packed(self) -> None:
        self.assertEqual(launch.path_beneath_attr(0xD, 7), bytes.fromhex("0d00000000000000" "07000000"))
        self.assertEqual(len(launch.path_beneath_attr(0xFFFF, -1)), 12)

    def test_constants_match_the_uapi(self) -> None:
        self.assertEqual(
            (launch.SYS_LANDLOCK_CREATE_RULESET, launch.SYS_LANDLOCK_ADD_RULE, launch.SYS_LANDLOCK_RESTRICT_SELF),
            (444, 445, 446),
        )
        self.assertEqual((launch.PR_SET_NO_NEW_PRIVS, launch.PR_SET_SECCOMP, launch.SECCOMP_MODE_FILTER), (38, 22, 2))
        self.assertEqual(launch.SECCOMP_ARCHES["x86_64"].audit_arch, 0x80000000 | 0x40000000 | 62)
        self.assertEqual(launch.SECCOMP_ARCHES["aarch64"].audit_arch, 0x80000000 | 0x40000000 | 183)


def insn(code: int, jt: int, jf: int, k: int) -> bytes:
    return struct.pack("<HBBI", code, jt, jf, k)


LD, AND, JEQ, JGE, RET = 0x20, 0x54, 0x15, 0x35, 0x06
DENY, ALLOW, KILL = 0x00050001, 0x7FFF0000, 0x80000000
SOCK_STREAM, SOCK_DGRAM, SOCK_SEQPACKET, SOCK_NONBLOCK, SOCK_CLOEXEC = 1, 2, 5, 0o4000, 0o2000000


def run_bpf(program: bytes, *, arch: int, nr: int, arg0: int = 0, arg1: int = 0) -> int:
    """A classic-BPF interpreter for the five instructions the filter uses, over a seccomp_data."""
    data = struct.pack("<iI", nr, arch) + struct.pack("<Q", 0) + struct.pack("<QQ", arg0, arg1) + bytes(32)
    insns = [struct.unpack("<HBBI", program[i : i + 8]) for i in range(0, len(program), 8)]
    pc = acc = 0
    while True:
        code, jt, jf, k = insns[pc]
        if code == LD:
            acc = struct.unpack_from("<I", data, k)[0]
            pc += 1
        elif code == AND:
            acc &= k
            pc += 1
        elif code in (JEQ, JGE):
            hit = acc == k if code == JEQ else acc >= k
            pc += 1 + (jt if hit else jf)
        elif code == RET:
            return k
        else:
            raise AssertionError(f"unexpected instruction {code:#x}")


class SeccompFilterTest(unittest.TestCase):
    X86 = launch.SECCOMP_ARCHES["x86_64"]
    ARM = launch.SECCOMP_ARCHES["aarch64"]

    # Instruction 13 (x86_64 without network) is "deny", 14 "allow", 15 "kill"; 10 to 12 check the
    # socket type of socket(AF_UNIX) and socketpair().
    def test_x86_64_without_network_byte_for_byte(self) -> None:
        expected = b"".join([
            insn(LD, 0, 0, 4), insn(JEQ, 0, 13, 0xC000003E), insn(LD, 0, 0, 0),
            insn(JGE, 9, 0, 0x40000000), insn(JEQ, 8, 0, 425), insn(JEQ, 7, 0, 42), insn(JEQ, 3, 0, 53),
            insn(JEQ, 0, 6, 41), insn(LD, 0, 0, 16), insn(JEQ, 0, 3, 1),
            insn(LD, 0, 0, 24), insn(AND, 0, 0, 0xF), insn(JEQ, 0, 1, 2),
            insn(RET, 0, 0, DENY), insn(RET, 0, 0, ALLOW), insn(RET, 0, 0, KILL),
        ])
        self.assertEqual(launch.seccomp_filter(self.X86, network=False), expected)

    def test_aarch64_without_network_byte_for_byte(self) -> None:
        expected = b"".join([
            insn(LD, 0, 0, 4), insn(JEQ, 0, 12, 0xC00000B7), insn(LD, 0, 0, 0),
            insn(JEQ, 8, 0, 425), insn(JEQ, 7, 0, 203), insn(JEQ, 3, 0, 199), insn(JEQ, 0, 6, 198),
            insn(LD, 0, 0, 16), insn(JEQ, 0, 3, 1),
            insn(LD, 0, 0, 24), insn(AND, 0, 0, 0xF), insn(JEQ, 0, 1, 2),
            insn(RET, 0, 0, DENY), insn(RET, 0, 0, ALLOW), insn(RET, 0, 0, KILL),
        ])
        self.assertEqual(launch.seccomp_filter(self.ARM, network=False), expected)

    def test_x86_64_with_network_byte_for_byte(self) -> None:
        expected = b"".join([
            insn(LD, 0, 0, 4), insn(JEQ, 0, 14, 0xC000003E), insn(LD, 0, 0, 0),
            insn(JGE, 10, 0, 0x40000000), insn(JEQ, 9, 0, 425), insn(JEQ, 5, 0, 53), insn(JEQ, 0, 8, 41),
            insn(LD, 0, 0, 16), insn(JEQ, 6, 0, 2), insn(JEQ, 5, 0, 10), insn(JEQ, 0, 3, 1),
            insn(LD, 0, 0, 24), insn(AND, 0, 0, 0xF), insn(JEQ, 0, 1, 2),
            insn(RET, 0, 0, DENY), insn(RET, 0, 0, ALLOW), insn(RET, 0, 0, KILL),
        ])
        self.assertEqual(launch.seccomp_filter(self.X86, network=True), expected)

    def test_what_the_filter_decides(self) -> None:
        for arch, socketpair, read in ((self.X86, 53, 0), (self.ARM, 199, 63)):
            for network in (False, True):
                program = launch.seccomp_filter(arch, network=network)
                verdict = lambda nr, arg0=0, a=arch.audit_arch: run_bpf(program, arch=a, nr=nr, arg0=arg0)  # noqa: E731
                with self.subTest(arch=arch.name, network=network):
                    stream = lambda nr, family=socket.AF_UNIX, kind=SOCK_STREAM, a=arch.audit_arch: run_bpf(  # noqa: E731
                        program, arch=a, nr=nr, arg0=family, arg1=kind
                    )
                    self.assertEqual(stream(arch.socket), ALLOW)
                    self.assertEqual(stream(arch.socket, kind=SOCK_SEQPACKET | SOCK_CLOEXEC), ALLOW)
                    # A unix datagram needs no connect(), so it is refused at socket() and socketpair().
                    for kind in (SOCK_DGRAM, SOCK_DGRAM | SOCK_NONBLOCK, SOCK_DGRAM | SOCK_CLOEXEC):
                        self.assertEqual(stream(arch.socket, kind=kind), DENY)
                        self.assertEqual(stream(socketpair, kind=kind), DENY)
                    self.assertEqual(stream(socketpair, kind=SOCK_STREAM | SOCK_CLOEXEC), ALLOW)
                    self.assertEqual(stream(arch.socket, family=2, kind=SOCK_DGRAM), ALLOW if network else DENY)  # UDP
                    self.assertEqual(verdict(arch.socket, 2), ALLOW if network else DENY)  # AF_INET
                    self.assertEqual(verdict(arch.socket, 10), ALLOW if network else DENY)  # AF_INET6
                    for family in (16, 17, 40, 0xFFFFFFFF):  # netlink, packet, vsock, junk
                        self.assertEqual(verdict(arch.socket, family), DENY)
                    self.assertEqual(verdict(arch.connect), ALLOW if network else DENY)
                    self.assertEqual(verdict(arch.io_uring_setup), DENY)
                    self.assertEqual(arch.socketpair, socketpair)
                    self.assertEqual(verdict(read), ALLOW)
                    self.assertEqual(run_bpf(program, arch=0x40000003, nr=102), KILL)  # i386: socketcall
                    if arch.x32_bit:
                        self.assertEqual(verdict(arch.x32_bit | 41, socket.AF_INET), DENY)

    def test_architectures(self) -> None:
        self.assertEqual(launch.seccomp_arch("x86_64", 8), self.X86)
        self.assertEqual(launch.seccomp_arch("AMD64", 8), self.X86)
        self.assertEqual(launch.seccomp_arch("aarch64", 8), self.ARM)
        self.assertIsNone(launch.seccomp_arch("x86_64", 4))
        for machine in ("riscv64", "armv7l", "i686", "ppc64le", ""):
            self.assertIsNone(launch.seccomp_arch(machine, 8))


class LauncherTest(unittest.TestCase):
    def launch(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(LAUNCHER), *args], capture_output=True, text=True, timeout=30, check=False
        )

    def test_it_sets_the_limits_and_becomes_the_program(self) -> None:
        code = "import resource; print(resource.getrlimit(resource.RLIMIT_FSIZE), resource.getrlimit(resource.RLIMIT_CORE))"
        result = self.launch("--file-size", "1048576", "--", sys.executable, "-c", code)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "(1048576, 1048576) (0, 0)\n")

    def test_it_imports_nothing_from_jarvis(self) -> None:
        source = Path(LAUNCHER).read_text()
        self.assertNotIn("from jarvis", source)
        self.assertNotIn("import jarvis", source)

    def test_bad_arguments(self) -> None:
        self.assertEqual(self.launch("--file-size", "10").returncode, 2)  # no program
        self.assertEqual(self.launch("--file-size", "10", "--probe", "tcp", "1").returncode, 2)  # probe needs --landlock
        missing = self.launch("--file-size", "10", "--", "/nonexistent/program")
        self.assertEqual(missing.returncode, launch.LAUNCH_FAILED)
        self.assertIn("cannot start", missing.stderr)

    @unittest.skipIf(sys.platform.startswith("linux"), "on Linux this would apply the real sandbox")
    def test_landlock_elsewhere_fails_closed(self) -> None:
        result = self.launch("--file-size", "1000000", "--landlock", "--write", "/tmp", "--", "/bin/echo", "ran")
        self.assertEqual(result.returncode, launch.LAUNCH_FAILED)
        self.assertNotIn("ran", result.stdout)

    def test_landlock_abi_is_zero_off_linux(self) -> None:
        if not sys.platform.startswith("linux"):
            self.assertEqual(launch.landlock_abi(), 0)


# Detection.

class DetectTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tmp_dir(self)

    def test_linux_needs_abi_4_and_a_known_architecture(self) -> None:
        for abi, reason in ((0, "Landlock is not available"), (3, "Landlock ABI 3")):
            found = Sandbox.detect([self.root], system="linux", machine="x86_64", landlock_abi=lambda abi=abi: abi)
            self.assertIsInstance(found, Unavailable)
            self.assertIn(reason, found.reason)
        found = Sandbox.detect([self.root], system="linux", machine="riscv64", landlock_abi=lambda: 8)
        self.assertIsInstance(found, Unavailable)
        self.assertIn("riscv64", found.reason)
        found = Sandbox.detect([self.root], system="linux", machine="aarch64", landlock_abi=lambda: 4)
        self.assertIsInstance(found, Sandbox)
        self.assertEqual(found.mechanism.name, MECHANISM_LINUX)

    def test_other_platforms_have_no_sandbox(self) -> None:
        found = Sandbox.detect([self.root], system="win32")
        self.assertIsInstance(found, Unavailable)

    @unittest.skipUnless(sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC), "macOS only")
    def test_macos_uses_sandbox_exec(self) -> None:
        found = Sandbox.detect([self.root])
        self.assertIsInstance(found, Sandbox)
        self.assertEqual(found.mechanism.name, MECHANISM_MACOS)

    def test_bad_roots_and_tool_paths_raise(self) -> None:
        with self.assertRaises(ValueError):
            Sandbox(Unsandboxed(), [])
        with self.assertRaises(ValueError):
            Sandbox(Unsandboxed(), [self.root / "missing"])
        with self.assertRaises(ValueError):
            Sandbox(Unsandboxed(), [self.root], [self.root / "missing-tool"])

    def test_linux_argv(self) -> None:
        paths = JobPaths(("/usr", "/opt/tool"), ("/w", "/job-home"), "/job-home")
        argv = LinuxMechanism().wrap(paths, ["/bin/sh", "-c", "x"], network=False, file_size=5)
        self.assertEqual(
            argv,
            [sys.executable, "-I", "-S", str(LAUNCHER), "--file-size", "5", "--landlock",
             "--read", "/usr", "--read", "/opt/tool", "--write", "/w", "--write", "/job-home", "--write", "/dev/null",
             "--", "/bin/sh", "-c", "x"],
        )
        probe = LinuxMechanism().probe(paths, "udp", "99", network=True, file_size=5)
        self.assertEqual(probe[-4:], ["--network", "--probe", "udp", "99"])
        self.assertTrue(LinuxMechanism().sweep(paths))

    def test_linux_read_trees(self) -> None:
        sandbox = Sandbox(LinuxMechanism(), [self.root])
        trees = sandbox.read_trees()
        self.assertIn(canonical("/usr"), trees)
        self.assertIn(canonical("/dev/urandom"), trees)
        self.assertNotIn(str(self.root), trees)
        self.assertEqual(sandbox.environment("/h")["LANG"], "C.UTF-8")

    @unittest.skipUnless(sys.platform == "darwin", "macOS spells paths by the kernel")
    def test_canonical_spells_the_path_as_the_kernel_does(self) -> None:
        self.assertEqual(canonical(str(self.root).upper().replace("/PRIVATE", "/private")), str(self.root))
        self.assertEqual(canonical("/tmp"), "/private/tmp")


# The command runner, with no sandbox.

class RunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tmp_dir(self)
        self.sandbox = Sandbox(Unsandboxed(), [self.root])
        self.job = self.sandbox.job()
        self.addCleanup(self.job.close)

    def test_output_exit_code_and_cwd(self) -> None:
        result = self.job.run("pwd; echo err >&2; exit 3", self.root, 10)
        self.assertEqual(result.exit_code, 3)
        self.assertEqual(result.output, f"{self.root}\nerr\n")
        self.assertFalse(result.timed_out or result.truncated)

    def test_the_environment_is_minimal_and_home_is_private(self) -> None:
        os.environ["JARVIS_TEST_FAKE_KEY"] = "sk-FAKEFAKEFAKEFAKEFAKEFAKE0000"
        self.addCleanup(os.environ.pop, "JARVIS_TEST_FAKE_KEY")
        result = self.job.run("env", self.root, 10)
        env = dict(line.split("=", 1) for line in result.output.splitlines() if "=" in line)
        self.assertNotIn("JARVIS_TEST_FAKE_KEY", env)
        self.assertEqual(env["HOME"], self.job.home)
        self.assertEqual(env["TMPDIR"], self.job.home)
        self.assertIn("LANG", env)
        self.assertIn("/usr/bin", env["PATH"].split(":"))
        self.assertEqual(os.stat(self.job.home).st_mode & 0o777, 0o700)
        self.assertIn("Jarvis worker", Path(self.job.home, ".gitconfig").read_text())

    def test_tool_paths_lead_the_path(self) -> None:
        tool = tmp_dir(self)
        (tool / "bin").mkdir()
        sandbox = Sandbox(Unsandboxed(), [self.root], [tool])
        self.assertEqual(sandbox.environment("/h")["PATH"].split(":")[:2], [str(tool), str(tool / "bin")])
        self.assertIn(str(tool), sandbox.read_trees())

    def test_stdin_is_closed(self) -> None:
        result = self.job.run("cat; echo done", self.root, 5)
        self.assertEqual(result.output, "done\n")

    def test_bad_arguments(self) -> None:
        for command in ("", "a\x00b"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.job.run(command, self.root, 5)
        with self.assertRaises(ValueError):
            self.job.run("true", self.root, 0)
        with self.assertRaises(ValueError):
            self.job.run("true", self.root.parent, 5)  # outside the write roots

    def test_a_timeout_terminates_then_kills_the_group(self) -> None:
        start = time.monotonic()
        result = self.job.run("trap '' TERM; (sleep 2; echo late > late.txt) & sleep 30", self.root, 0.5)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.exit_code, -9)
        self.assertLess(time.monotonic() - start, 3.0)
        time.sleep(2.2)
        self.assertFalse((self.root / "late.txt").exists())

    def test_sigterm_is_enough_for_a_polite_command(self) -> None:
        start = time.monotonic()
        result = self.job.run("sleep 30", self.root, 0.3)
        self.assertEqual(result.exit_code, -15)
        self.assertLess(time.monotonic() - start, 1.2)

    def test_background_processes_are_killed_when_the_command_ends(self) -> None:
        result = self.job.run("(sleep 1; echo late > late.txt) & echo started", self.root, 10)
        self.assertEqual(result.output, "started\n")
        time.sleep(1.5)
        self.assertFalse((self.root / "late.txt").exists())

    def test_cancel_raises_command_stopped(self) -> None:
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        start = time.monotonic()
        with self.assertRaises(CommandStopped):
            self.job.run("sleep 30", self.root, 60, cancel=cancel)
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertEqual(self.sandbox.running, 0)

    def test_stop_during_cleanup_cannot_report_success(self) -> None:
        def sweep() -> bool:
            self.assertFalse(self.sandbox.stop_all(wait_s=0))
            return True

        with self.assertRaises(CommandStopped):
            self.sandbox.execute(["/usr/bin/true"], cwd=str(self.root), env={}, cancel=None, timeout_s=5, sweep=sweep)
        self.assertEqual(self.sandbox.running, 0)

    def test_stop_all(self) -> None:
        errors: list[BaseException] = []

        def work() -> None:
            try:
                self.job.run("sleep 30", self.root, 60)
            except BaseException as exc:  # recorded for the assertion
                errors.append(exc)

        thread = threading.Thread(target=work)
        thread.start()
        deadline = time.monotonic() + 5
        while self.sandbox.running == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.sandbox.stop_all())
        thread.join(5)
        self.assertEqual([type(e) for e in errors], [CommandStopped])
        self.assertTrue(self.sandbox.stop_all())  # nothing running: returns at once

    def test_closing_a_job_stops_its_commands_first(self) -> None:
        job = self.sandbox.job()
        other = self.sandbox.job()
        self.addCleanup(other.close)
        errors: list[BaseException] = []

        def work(which) -> None:
            try:
                which.run("sleep 30", self.root, 60)
            except BaseException as exc:  # recorded for the assertion
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(which,)) for which in (job, other)]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5
        while self.sandbox.running < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        job.close()
        threads[0].join(5)
        self.assertEqual([type(e) for e in errors], [CommandStopped])
        self.assertFalse(os.path.exists(job.home))
        self.assertEqual(self.sandbox.running, 1)  # the other job's command still runs
        self.sandbox.stop_all()
        threads[1].join(5)

    def test_output_cap_keeps_the_head_and_the_tail(self) -> None:
        result = self.job.run("i=0; while [ $i -lt 5000 ]; do echo line-$i; i=$((i+1)); done", self.root, 20)
        self.assertTrue(result.truncated)
        self.assertTrue(result.output.startswith("line-0\nline-1\n"))
        self.assertTrue(result.output.endswith("line-4999\n"))
        self.assertIn("[output cut:", result.output)

    def test_the_jobs_home_is_removed_even_when_locked(self) -> None:
        job = self.sandbox.job()
        home = job.home
        job.run(f"mkdir -p {shlex.quote(home)}/a/b && touch {shlex.quote(home)}/a/b/f && chmod 000 {shlex.quote(home)}/a", self.root, 5)
        job.close()
        self.assertFalse(os.path.exists(home))
        with self.assertRaises(RuntimeError):
            job.run("true", self.root, 5)


class SweepTest(unittest.TestCase):
    """The runner asks the mechanism to sweep the job's leftover processes after every command and when
    the job closes, and fails closed when it cannot."""

    def setUp(self) -> None:
        self.root = tmp_dir(self)

    def test_every_command_and_the_close_sweep(self) -> None:
        mechanism = Unsandboxed()
        job = Sandbox(mechanism, [self.root]).job()
        job.run("true", self.root, 5)
        job.run("exit 2", self.root, 5)
        self.assertEqual(mechanism.sweeps, 2)
        job.close()
        self.assertEqual(mechanism.sweeps, 3)

    def test_a_sweep_that_fails_fails_the_command_and_keeps_the_home(self) -> None:
        job = Sandbox(Unsandboxed(sweep_works=False), [self.root]).job()
        with self.assertLogs("jarvis.worker.sandbox", "ERROR"), self.assertRaisesRegex(OSError, "could not be stopped"):
            job.run("true", self.root, 5)
        with self.assertRaises(RuntimeError):
            job.close()
        self.assertTrue(os.path.isdir(job.home))
        _remove_tree(job.home)
        os.unlink(job.home + ".marker")

    def test_the_home_is_removed_with_immutable_files_and_never_through_a_link(self) -> None:
        home = tmp_dir(self) / "home"
        (home / "sub").mkdir(parents=True)
        (home / "sub" / "f").write_text("x")
        if hasattr(os, "chflags") and hasattr(stat, "UF_IMMUTABLE"):
            os.chflags(home / "sub" / "f", stat.UF_IMMUTABLE)
            os.chflags(home / "sub", stat.UF_IMMUTABLE)
        _remove_tree(str(home))
        self.assertFalse(home.exists())
        target = tmp_dir(self)
        os.chmod(target, 0o755)
        link = tmp_dir(self) / "link"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            _remove_tree(str(link))
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o755)

    def test_the_escape_probe_leaves_the_process_group(self) -> None:
        pid_file = self.root / "pid"
        code = f"from jarvis.worker.sandbox_launch import probe; probe('escape', {str(pid_file)!r})"
        env = {**os.environ, "PYTHONPATH": str(Path(launch.__file__).parents[2])}
        subprocess.run([sys.executable, "-c", code], env=env, check=True, timeout=10, start_new_session=True)
        pid = int(pid_file.read_text())
        try:
            self.assertNotEqual(os.getpgid(pid), os.getpgid(0))
            self.assertNotEqual(os.getsid(pid), os.getsid(0))
        finally:
            os.kill(pid, 9)


class OutputTest(unittest.TestCase):
    def test_small_output_is_whole(self) -> None:
        output = _Output()
        output.add(b"abc")
        output.add(b"def")
        self.assertEqual(output.text(), "abcdef")
        self.assertFalse(output.truncated)

    def test_exactly_the_cap_is_not_truncated(self) -> None:
        output = _Output()
        output.add(b"x" * OUTPUT_MAX_BYTES)
        self.assertFalse(output.truncated)
        self.assertEqual(len(output.text()), OUTPUT_MAX_BYTES)

    def test_large_output_in_many_pieces(self) -> None:
        output = _Output()
        for i in range(1000):
            output.add(f"{i:06d}\n".encode() * 20)
        text = output.text()
        self.assertTrue(output.truncated)
        head, rest = text.split("\n[output cut: ", 1)
        mark, tail = rest.split("]\n", 1)
        self.assertEqual(len(head), OUTPUT_HEAD_BYTES)
        self.assertEqual(len(tail), OUTPUT_MAX_BYTES - OUTPUT_HEAD_BYTES)
        self.assertTrue(tail.endswith("000999\n"))
        self.assertTrue(mark.startswith(f"{1000 * 140 - OUTPUT_MAX_BYTES} bytes"))

    def test_a_split_character_is_replaced_not_an_error(self) -> None:
        output = _Output()
        output.add("é".encode()[:1])
        self.assertEqual(output.text(), "\ufffd")


# The self-test's logic: a missing sandbox, a refusing one and a broken probe all fail.

class SelfTestLogicTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tmp_dir(self)

    def test_no_sandbox_fails_the_self_test(self) -> None:
        report = self_test(Sandbox(Unsandboxed(), [self.root]))
        self.assertFalse(report.passed)
        failed = {check.name for check in report.checks if not check.passed}
        self.assertEqual(
            failed,
            {"write outside the roots", "read a file outside the roots", "list a folder outside the roots",
             "change the mode of a file outside the roots", "a process that leaves its process group outlives the command",
             "TCP connect to 127.0.0.1", "UDP send to 127.0.0.1"},
        )
        self.assertIn("write outside the roots", report.failure())
        self.assertEqual(os.listdir(self.root), [])
        self.assertIn("FAIL", report.table())

    def test_a_sandbox_that_refuses_everything_fails_on_the_root_write(self) -> None:
        report = self_test(Sandbox(Refusing(), [self.root]))
        self.assertFalse(report.passed)
        self.assertTrue(report.failure().startswith("write in write root 1: expected works, observed fails"))

    def test_a_probe_that_cannot_reach_its_listener_fails_instead_of_passing(self) -> None:
        report = self_test(Sandbox(Unsandboxed(probe_works=False), [self.root]))
        tcp = next(check for check in report.checks if check.name.startswith("TCP"))
        self.assertEqual(tcp.observed, "probe broken")
        self.assertFalse(tcp.passed)

    def test_network_on_skips_the_network_checks(self) -> None:
        report = self_test(Sandbox(Unsandboxed(), [self.root], network=True))
        self.assertEqual(len(report.checks), 7)

    def test_every_root_is_written(self) -> None:
        second = tmp_dir(self)
        report = self_test(Sandbox(Unsandboxed(), [self.root, second]))
        names = [check.name for check in report.checks]
        self.assertIn("write in write root 2", names)
        self.assertTrue(all(check.passed for check in report.checks if check.name.startswith("write in")))
        self.assertEqual(os.listdir(second), [])

    def test_an_empty_report_does_not_pass(self) -> None:
        self.assertFalse(SelfTestReport("x", ()).passed)
        self.assertEqual(SelfTestReport("x", (), "broken").failure(), "broken")


class PrepareWriteAccessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tmp_dir(self)

    def test_no_write_root(self) -> None:
        with self.assertLogs("jarvis.worker.sandbox", "WARNING") as logs:
            access = prepare_write_access([])
        self.assertFalse(access.enabled)
        self.assertEqual(access.reason, "no write root is configured")
        self.assertEqual(logs.output, ["WARNING:jarvis.worker.sandbox:write access OFF: write roots none; no write root is configured"])

    def test_no_sandbox(self) -> None:
        with self.assertLogs("jarvis.worker.sandbox", "WARNING") as logs:
            access = prepare_write_access([self.root], detect=lambda *a, **k: Unavailable("Landlock ABI 3"))
        self.assertFalse(access.enabled)
        self.assertIn("no sandbox: Landlock ABI 3", logs.output[0])

    def test_a_failed_self_test_turns_write_access_off(self) -> None:
        sandbox = Sandbox(Unsandboxed(), [self.root])
        with self.assertLogs("jarvis.worker.sandbox", "WARNING") as logs:
            access = prepare_write_access([self.root], detect=lambda *a, **k: sandbox)
        self.assertFalse(access.enabled)
        self.assertIsNone(access.sandbox)
        self.assertIn("the sandbox self-test failed: write outside the roots", access.reason)
        self.assertEqual(len(logs.output), 1)

    def test_a_passing_self_test_turns_it_on(self) -> None:
        sandbox = Sandbox(Unsandboxed(), [self.root])
        passing = SelfTestReport("none (test)", (Check("write in write root 1", "works", "works", "exit 0"),))
        with self.assertLogs("jarvis.worker.sandbox", "INFO") as logs:
            access = prepare_write_access([self.root], detect=lambda *a, **k: sandbox, test=lambda s: passing)
        self.assertTrue(access.enabled)
        self.assertIs(access.sandbox, sandbox)
        self.assertEqual(
            logs.output,
            [f"INFO:jarvis.worker.sandbox:write access ON: write roots {self.root}; sandbox none (test) (no network); self-test passed (1 checks)"],
        )
        self.assertIsInstance(access, WriteAccess)


if __name__ == "__main__":
    unittest.main()
