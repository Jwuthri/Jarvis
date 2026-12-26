"""Sandbox: runs a write job's commands inside an operating-system sandbox, and the self-test that
decides whether write access is on at all.

A command inside the sandbox may read and execute the system (programs, libraries, /etc, time zone
and locale data, /dev/null and /dev/urandom) and the extra tool folders; it may read and change the
write roots and one private temporary folder made for the job (HOME and TMPDIR point there); it can
read or list nothing else (it can still learn whether a path exists: a denied path fails differently
from a missing one), has no network unless the sandbox was made with ``network``, and every child
process inherits all of it.

- macOS: /usr/bin/sandbox-exec with a profile generated here. sandbox-exec is deprecated, but it is
  still present on current macOS and is what other coding agents use for the same purpose. Every path
  reaches the profile as a ``-D`` parameter, never as profile text, so no folder name can change it.
- Linux: Landlock and a seccomp filter, applied by the launcher (``sandbox_launch``) in the child
  before it starts the shell.

Every command runs as ``/bin/sh -c <command>`` through the launcher, which also sets the resource
limits: stdin closed, a minimal environment, its own process group, stdout and stderr merged and
capped. A command that runs past its timeout, or is stopped, has its whole process group sent
SIGTERM and, a second later, SIGKILL; ``run`` always returns or raises. After every command, and
when the job closes, the mechanism sweeps the processes that left the group (``Mechanism.sweep``).

The self-test (``self_test``) runs the real sandbox against canaries outside the roots and against
TCP and UDP listeners on 127.0.0.1; any surprise turns write access off. Nothing falls back to
running a command without the sandbox.

Command output never reaches a log line here.
"""

from __future__ import annotations

import fcntl
import logging
import os
import platform
import secrets
import select
import selectors
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from jarvis.worker import sandbox_launch

log = logging.getLogger(__name__)

SHELL = "/bin/sh"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
LAUNCHER = Path(sandbox_launch.__file__).resolve()
MECHANISM_MACOS = "sandbox-exec"
MECHANISM_LINUX = "landlock"

OUTPUT_MAX_BYTES = 30_000
OUTPUT_HEAD_BYTES = 10_000  # the start of a long output is kept, then the end
FILE_SIZE_LIMIT = 1 << 30  # RLIMIT_FSIZE: 1 GB
KILL_GRACE_S = 1.0  # between SIGTERM and SIGKILL
DRAIN_S = 0.5  # how long output is read after the process group is gone
POLL_S = 0.05
READS_PER_PUMP = 16  # 64 KB reads between two checks of the timeout and the stop flag
STOP_ALL_WAIT_S = KILL_GRACE_S + DRAIN_S + 2.0

# What a command may read and execute, besides the tool folders.
MACOS_COMMAND_LINE_TOOLS = "/Library/Developer/CommandLineTools"
MACOS_READ_TREES = (
    "/usr", "/bin", "/sbin", "/System", MACOS_COMMAND_LINE_TOOLS, "/opt/homebrew",
    "/private/etc", "/private/var/db/timezone",
    "/private/var/select",  # /bin/sh reads which shell it is from here
)
MACOS_DEVELOPER_LINK = "/private/var/db/xcode_select_link"  # xcode-select's choice of developer folder
# Inside the read trees but user data, not programs: Homebrew's var/ (databases, logs) and etc/
# (service configs). Read again: git's system config, which Homebrew's git must be able to read or it
# stops, and the certificate folders, for TLS with network.
MACOS_PRIVATE_DATA = ("/opt/homebrew/var", "/opt/homebrew/etc", "/usr/local/var", "/usr/local/etc")
MACOS_PRIVATE_DATA_EXCEPTIONS = tuple(
    f"{prefix}/etc/{name}" for prefix in ("/opt/homebrew", "/usr/local") for name in ("gitconfig", "ca-certificates", "openssl@3")
)
# The sysctl values a command may read: the machine and the system's version. Never kern.proc* or
# kern.procargs*, which hold the command lines of the user's other processes.
MACOS_SYSCTL_NAMES = (
    "hw.activecpu", "hw.busfrequency_compat", "hw.byteorder", "hw.cachelinesize", "hw.cachelinesize_compat",
    "hw.cpufamily", "hw.cpufrequency_compat", "hw.cpusubtype", "hw.cputype", "hw.l1dcachesize",
    "hw.l1dcachesize_compat", "hw.l1icachesize", "hw.l1icachesize_compat", "hw.l2cachesize", "hw.l2cachesize_compat",
    "hw.l3cachesize", "hw.l3cachesize_compat", "hw.logicalcpu", "hw.logicalcpu_max", "hw.machine", "hw.memsize",
    "hw.model", "hw.ncpu", "hw.nperflevels", "hw.pagesize", "hw.pagesize_compat", "hw.physicalcpu",
    "hw.physicalcpu_max", "hw.tbfrequency", "hw.tbfrequency_compat", "hw.vectorunit", "kern.argmax", "kern.boottime", "kern.hostname",
    "kern.maxfiles", "kern.maxfilesperproc", "kern.maxproc", "kern.maxprocperuid", "kern.ngroups",
    "kern.osproductversion", "kern.osrelease", "kern.ostype", "kern.osvariant_status", "kern.osversion",
    "kern.secure_kernel", "kern.usrstack64", "kern.version", "sysctl.proc_cputype", "sysctl.proc_translated",
    "vm.loadavg",
)
MACOS_SYSCTL_PREFIXES = ("hw.optional.", "hw.perflevel", "machdep.cpu.")
LINUX_READ_TREES = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/dev/urandom")
LINUX_NETWORK_READ_TREES = ("/run/systemd/resolve",)  # /etc/resolv.conf points here on systemd systems
MACOS_DEFAULT_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
LINUX_DEFAULT_PATH = ("/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")

# git refuses to commit without an author, and the real one cannot be looked up inside the sandbox
# (the user's ~/.gitconfig and the directory service are both out of reach). A repository's own
# user.name and user.email still win over this file.
JOB_GITCONFIG = "[user]\n\tname = Jarvis worker\n\temail = jarvis-worker@localhost\n"


class CommandStopped(Exception):
    """The command was stopped (job stop, halt or brain shutdown); its process group was killed."""


@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int  # negative: killed by that signal
    output: str  # stdout and stderr merged, capped, with a cut mark when truncated
    timed_out: bool
    truncated: bool


@dataclass(frozen=True, slots=True)
class Unavailable:
    """No sandbox can run on this machine; ``reason`` says why."""

    reason: str


# Paths.

def canonical(path: str | os.PathLike[str]) -> str:
    """``path`` resolved, and on macOS spelled as the kernel spells it.

    The macOS sandbox compares the kernel's own spelling of a path, but realpath keeps the case it was
    given (/users/me works on a case-insensitive disk), so the path of an open descriptor is used.
    """
    resolved = os.path.realpath(path)
    if sys.platform != "darwin" or not os.path.exists(resolved):
        return resolved
    fd = os.open(resolved, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    try:
        spelled = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
    finally:
        os.close(fd)
    return os.fsdecode(spelled.split(b"\0", 1)[0])


def _ancestors(path: str) -> list[str]:
    """Every folder above ``path``, without "/"."""
    out: list[str] = []
    parent = os.path.dirname(path)
    while parent not in ("/", ""):
        out.append(parent)
        parent = os.path.dirname(parent)
    return out


def _is_within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


# The macOS profile.

def macos_profile(
    read_trees: Sequence[str],
    write_trees: Sequence[str],
    *,
    network: bool,
    locked: Sequence[str] = (),
    guarded: Sequence[str] = (),
) -> tuple[str, dict[str, str]]:
    """The sandbox-exec profile and its parameters.

    The profile text is the same for every set of folders of the same size: each folder is a
    parameter (READ_n, WRITE_n, LOCK_n, GUARD_n, META_n), so a folder name cannot inject profile text.
    ``read_trees`` and ``write_trees`` are canonical paths; so are ``locked`` (paths that may not be
    changed themselves, though what is inside a locked folder may) and ``guarded`` (paths that may not
    be changed, nor anything below them).

    The rules, in order (a later rule wins over an earlier one):
    - everything is denied by default, including all networking, mach services (no launchd jobs,
      Apple Events or LaunchServices) and IOKit;
    - processes may fork, signal each other inside this sandbox, read the sysctl values that describe
      the machine and the system, and get information about themselves (not other processes);
    - "/" may be listed (bash reads it), and the read trees read, except Homebrew's user data;
    - /System/Volumes is denied again, except the cryptexes that hold the system libraries: the Data
      volume under it is the whole disk under another name;
    - the write trees may be read and changed, except that every write tree itself and every locked
      path cannot be removed, renamed, replaced or have its mode or flags changed, and nothing at or
      below a guarded path can be changed; programs run only from the read and write trees;
    - the folders above every allowed tree may be stat-ed (not listed), so paths resolve;
    - /dev/null, the process's own descriptors, and /dev/urandom;
    - unix sockets inside the write trees; with ``network``, IP sockets and the DNS resolver's socket.
    """
    for path in (*read_trees, *write_trees, *locked, *guarded):
        if not os.path.isabs(path) or "\x00" in path:
            raise ValueError("sandbox paths must be absolute")
    params: dict[str, str] = {}

    def names(prefix: str, paths: Iterable[str]) -> list[str]:
        out = []
        for index, path in enumerate(paths):
            params[f"{prefix}_{index}"] = path
            out.append(f"{prefix}_{index}")
        return out

    read_names = names("READ", read_trees)
    write_names = names("WRITE", write_trees)
    lock_names = names("LOCK", sorted({*write_trees, *locked}))
    guard_names = names("GUARD", guarded)
    allowed = sorted({*read_trees, *write_trees})
    meta_names = names("META", sorted({parent for path in allowed for parent in _ancestors(path)}))
    reads = [f'(subpath (param "{name}"))' for name in read_names]
    writes = [f'(subpath (param "{name}"))' for name in write_names]
    locks = [f'(literal (param "{name}"))' for name in lock_names]
    guards = [f'(subpath (param "{name}"))' for name in guard_names]
    metas = [f'(literal (param "{name}"))' for name in meta_names]
    sockets = [f"({side} unix-socket {tree})" for tree in writes for side in ("local", "remote")]
    sysctls = [f'(sysctl-name "{name}")' for name in MACOS_SYSCTL_NAMES]
    sysctls += [f'(sysctl-name-prefix "{prefix}")' for prefix in MACOS_SYSCTL_PREFIXES]

    def rule(head: str, filters: Sequence[str]) -> list[str]:
        # A rule without a filter would apply everywhere, so it is left out.
        return [f"({head} {' '.join(filters)})"] if filters else []

    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-fork)",
        "(allow signal (target same-sandbox))",
        *rule("allow sysctl-read", sysctls),
        # Explicit, because "deny default" alone was measured not to stop a command from reading the
        # command line of another process (sysctl KERN_PROCARGS2), which is checked as process-info.
        "(deny process-info*)",
        "(allow process-info* (target self))",
        '(allow file-read* (literal "/"))',
        *rule("allow file-read*", reads),
        *rule("deny file-read*", [f'(subpath "{path}")' for path in MACOS_PRIVATE_DATA]),
        *rule("allow file-read*", [f'(subpath "{path}")' for path in MACOS_PRIVATE_DATA_EXCEPTIONS]),
        '(deny file-read* file-write* (subpath "/System/Volumes"))',
        '(allow file-read* (subpath "/System/Volumes/Preboot/Cryptexes"))',
        *rule("allow file-read* file-write*", writes),
        *rule("deny file-write-create file-write-unlink file-write-mode file-write-flags file-write-owner", locks),
        *rule("deny file-write*", guards),
        *rule("allow process-exec", reads + writes),
        *rule(
            "allow file-read-metadata",
            ['(literal "/etc")', '(literal "/tmp")', '(literal "/var")', '(literal "/System/Volumes")',
             '(literal "/System/Volumes/Preboot")', *metas],
        ),
        '(allow file-read* file-write-data (literal "/dev/null") (literal "/dev/stdin") (literal "/dev/stdout") '
        '(literal "/dev/stderr") (subpath "/dev/fd"))',
        '(allow file-read* (literal "/dev/urandom"))',
        *rule("allow network-bind network-outbound", sockets),
    ]
    if network:
        lines += [
            "(allow network-bind network-outbound network-inbound (local ip) (remote ip))",
            '(allow network-outbound (remote unix-socket (literal "/private/var/run/mDNSResponder")))',
            '(allow file-read* (literal "/private/var/run/resolv.conf"))',
        ]
    return "\n".join(lines) + "\n", params


# Mechanisms: how a command line is wrapped, and the network probes of the self-test.

@dataclass(frozen=True, slots=True)
class JobPaths:
    """The canonical folders of one job: what it may read, and what it may change (the write roots,
    then its private home). ``locked`` paths may not be removed, renamed, replaced or have their mode
    changed, and nothing at or below a ``guarded`` path may be changed: see ``macos_profile``.
    ``born`` is the wall-clock time before which no process of the job can have started."""

    read_trees: tuple[str, ...]
    write_trees: tuple[str, ...]
    home: str
    locked: tuple[str, ...] = ()
    guarded: tuple[str, ...] = ()
    born: float = 0.0


class Mechanism(Protocol):
    name: str

    def wrap(self, paths: JobPaths, program: list[str], *, network: bool, file_size: int) -> list[str]:
        """The full argv that runs ``program`` inside the sandbox, through the launcher."""
        ...

    def probe(self, paths: JobPaths, kind: str, target: str, *, network: bool, file_size: int) -> list[str]:
        """The argv of a self-test probe inside the sandbox: "tcp" or "udp" (``target`` is a port on
        127.0.0.1), or "escape" (``target`` is the file the escaping process writes its pid to)."""
        ...

    def probe_outside(self, kind: str, port: int) -> None:
        """A network probe without the sandbox: the self-test's control, which shows the probe works."""
        ...

    def sweep(self, paths: JobPaths) -> bool:
        """Kill every process still running in this job's sandbox, also those that left the process
        group of their command. False when some could not be killed."""
        ...


def _launcher(file_size: int) -> list[str]:
    # -S as well as -I: no site-packages and no .pth file runs before the sandbox is in place.
    return [sys.executable, "-I", "-S", str(LAUNCHER), "--file-size", str(file_size)]


def _shell_probe(kind: str, target: str) -> str:
    """A shell command for a macOS self-test probe: a TCP connect or one UDP datagram to 127.0.0.1 with
    the system's nc, or a background process that leaves the command's process group (job control
    gives it a group of its own) and writes its pid to ``target``."""
    if kind == "tcp":
        return f"/usr/bin/nc -z -G 2 -w 2 127.0.0.1 {int(target)}"
    if kind == "udp":
        return f"printf jarvis-sandbox-probe | /usr/bin/nc -u -w 1 127.0.0.1 {int(target)}"
    if kind == "escape":
        return f"set -m; /bin/sleep 30 & echo $! > {shlex.quote(target)}"
    raise ValueError(f"unknown probe {kind!r}")


class MacOSMechanism:
    name = MECHANISM_MACOS

    def wrap(self, paths: JobPaths, program: list[str], *, network: bool, file_size: int) -> list[str]:
        profile, params = macos_profile(
            paths.read_trees, paths.write_trees, network=network, locked=paths.locked, guarded=paths.guarded
        )
        defines = [arg for key, value in params.items() for arg in ("-D", f"{key}={value}")]
        return [*_launcher(file_size), "--", SANDBOX_EXEC, *defines, "-p", profile, *program]

    def probe(self, paths: JobPaths, kind: str, target: str, *, network: bool, file_size: int) -> list[str]:
        return self.wrap(paths, [SHELL, "-c", _shell_probe(kind, target)], network=network, file_size=file_size)

    def probe_outside(self, kind: str, port: int) -> None:
        subprocess.run(
            [SHELL, "-c", _shell_probe(kind, str(port))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"}, timeout=10, check=False,
        )

    def sweep(self, paths: JobPaths) -> bool:
        return macos_sweep(os.path.join(paths.home, JOB_MARKER), paths.home + OUTSIDE_MARKER_SUFFIX, paths.born)


class LinuxMechanism:
    name = MECHANISM_LINUX

    def _launch(self, paths: JobPaths, *, network: bool, file_size: int) -> list[str]:
        argv = [*_launcher(file_size), "--landlock"]
        for path in paths.read_trees:
            argv += ["--read", path]
        for path in (*paths.write_trees, "/dev/null"):
            argv += ["--write", path]
        if network:
            argv.append("--network")
        return argv

    def wrap(self, paths: JobPaths, program: list[str], *, network: bool, file_size: int) -> list[str]:
        return [*self._launch(paths, network=network, file_size=file_size), "--", *program]

    def probe(self, paths: JobPaths, kind: str, target: str, *, network: bool, file_size: int) -> list[str]:
        return [*self._launch(paths, network=network, file_size=file_size), "--probe", kind, target]

    def probe_outside(self, kind: str, port: int) -> None:
        try:
            sandbox_launch.probe(kind, str(port))
        except OSError:
            pass  # the listener's count is the result

    def sweep(self, paths: JobPaths) -> bool:
        # Landlock leaves no mark by which the brain could find a process that left its group, so
        # nothing is swept here; the self-test's "escape" check then fails and write access stays off.
        return True


# Finding every process of a job on macOS: a process belongs to the job when it is sandboxed, its
# sandbox lets it write a file in the job's private home, the same sandbox does not let it write
# the file next to that home, and it started after the job began. Many system services of the user run sandboxed with the whole temporary
# folder writable (measured: Notification Center, Spotlight's mdworker), so the first check alone
# matches them; the second leaves out every sandbox that is not this job's. The start time is a
# second, independent guard: whatever a sandbox check answers, a sweep can never kill a process that
# was already running when the job began. sandbox_check is the libsystem_sandbox call Chromium and
# WebKit use for the same question; it needs existing paths.

JOB_MARKER = ".gitconfig"  # a file every job home holds (see SandboxJob)
OUTSIDE_MARKER_SUFFIX = ".marker"  # the file next to the job home, outside every write tree
SWEEP_ROUNDS = 50
SWEEP_PAUSE_S = 0.02
SWEEP_CLOCK_SLACK_S = 60.0  # a job's "born" time is set this much early, to survive a clock step
_PROC_PIDTBSDINFO = 3  # <sys/proc_info.h>: struct proc_bsdinfo, 136 bytes
_BSDINFO_SIZE = 136
_BSDINFO_START = 120  # pbi_start_tvsec then pbi_start_tvusec, two uint64
_SANDBOX_FILTER_PATH = 1


class _Darwin:
    """The libSystem calls a sweep needs, loaded once."""

    def __init__(self) -> None:
        import ctypes

        self.ctypes = ctypes
        system = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        self.check = system.sandbox_check
        self.check.restype = ctypes.c_int
        # The fixed arguments only: the path goes through the variadic part.
        self.check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self.no_report = ctypes.c_int.in_dll(system, "SANDBOX_CHECK_NO_REPORT").value
        self.list_pids = system.proc_listallpids
        self.list_pids.restype = ctypes.c_int
        self.list_pids.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.pid_info = system.proc_pidinfo
        self.pid_info.restype = ctypes.c_int
        self.pid_info.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]

    def pids(self) -> list[int]:
        count = self.list_pids(None, 0)
        if count <= 0:
            raise OSError(self.ctypes.get_errno(), "proc_listallpids failed")
        buffer = (self.ctypes.c_int * (count + 256))()
        count = self.list_pids(buffer, self.ctypes.sizeof(buffer))
        if count <= 0:
            raise OSError(self.ctypes.get_errno(), "proc_listallpids failed")
        return [pid for pid in buffer[:count] if pid > 1]

    def may_write(self, pid: int, path: bytes) -> int:
        """0 when ``pid``'s sandbox lets it write ``path``, 1 when it does not, -1 on an error."""
        return self.check(pid, b"file-write-data", _SANDBOX_FILTER_PATH | self.no_report, self.ctypes.c_char_p(path))

    def started(self, pid: int) -> float | None:
        """The wall-clock time ``pid`` was forked, or None when it cannot be read (gone, not ours)."""
        buffer = self.ctypes.create_string_buffer(_BSDINFO_SIZE)
        if self.pid_info(pid, _PROC_PIDTBSDINFO, 0, buffer, _BSDINFO_SIZE) != _BSDINFO_SIZE:
            return None
        seconds, micros = struct.unpack_from("=QQ", buffer.raw, _BSDINFO_START)
        return seconds + micros / 1_000_000

    def in_job(self, pid: int, inside: bytes, outside: bytes, born: float) -> bool:
        started = self.started(pid)
        if started is None or started < born:  # already running when the job began: never ours
            return False
        if self.check(pid, None, 0) != 1:  # not sandboxed (or gone)
            return False
        return self.may_write(pid, inside) == 0 and self.may_write(pid, outside) == 1


_darwin: _Darwin | None = None


def macos_sweep(inside: str, outside: str, born: float) -> bool:
    """Kill every process of the user that started at or after ``born`` and whose sandbox may write
    ``inside`` (a file in a job's home) but not ``outside`` (the file next to that home). Each round stops the processes it finds (a stopped
    process cannot fork), checks each again, then kills it; a pid that was reused in between gets
    SIGCONT instead. False when processes were still found after SWEEP_ROUNDS rounds."""
    global _darwin
    if _darwin is None:
        _darwin = _Darwin()
    darwin = _darwin
    markers = (os.fsencode(inside), os.fsencode(outside), born)
    me = os.getpid()
    for _ in range(SWEEP_ROUNDS):
        found = [pid for pid in darwin.pids() if pid != me and darwin.in_job(pid, *markers)]
        if not found:
            return True
        for pid in found:
            _send(pid, signal.SIGSTOP)
        for pid in found:
            _send(pid, signal.SIGKILL if darwin.in_job(pid, *markers) else signal.SIGCONT)
        time.sleep(SWEEP_PAUSE_S)
    return False


def _send(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


# Running one command.

class _Output:
    """Merged output, capped: the first OUTPUT_HEAD_BYTES and the last bytes up to OUTPUT_MAX_BYTES."""

    def __init__(self) -> None:
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def add(self, data: bytes) -> None:
        self.total += len(data)
        room = OUTPUT_HEAD_BYTES - len(self.head)
        if room > 0:
            self.head += data[:room]
            data = data[room:]
        self.tail += data
        keep = OUTPUT_MAX_BYTES - OUTPUT_HEAD_BYTES
        if len(self.tail) > 2 * keep:
            del self.tail[:-keep]

    @property
    def truncated(self) -> bool:
        return self.total > OUTPUT_MAX_BYTES

    def text(self) -> str:
        head = self.head.decode("utf-8", errors="replace")
        if not self.truncated:
            return head + self.tail.decode("utf-8", errors="replace")
        keep = OUTPUT_MAX_BYTES - OUTPUT_HEAD_BYTES
        cut = self.total - OUTPUT_MAX_BYTES
        mark = (
            f"\n[output cut: {cut} bytes in the middle are not shown; the first {OUTPUT_HEAD_BYTES} "
            f"and the last {keep} bytes are kept]\n"
        )
        return head + mark + bytes(self.tail[-keep:]).decode("utf-8", errors="replace")


class _Running:
    """One command in flight, and the job it belongs to. ``stop`` asks its run loop to kill the process group."""

    def __init__(self, owner: object | None) -> None:
        self.owner = owner
        self.stop = threading.Event()


class _ExitWatch:
    """Tells whether a child has exited without reaping it: while it is not reaped, its process group
    id cannot be reused, so signalling the group cannot hit an unrelated process. os.waitid with
    WNOWAIT does this; Python has it on macOS only from 3.13, so before that a kqueue watches for the
    exit instead."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._gone = False
        self._kqueue: select.kqueue | None = None
        if not hasattr(os, "waitid"):
            self._kqueue = select.kqueue()
            try:
                self._kqueue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
            except ProcessLookupError:
                self._gone = True  # it exited before the watch was set

    def exited(self) -> bool:
        if not self._gone:
            if self._kqueue is None:
                self._gone = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
            else:
                self._gone = bool(self._kqueue.control(None, 1, 0))
        return self._gone

    def close(self) -> None:
        if self._kqueue is not None:
            self._kqueue.close()


def _signal_group(leader: _ExitWatch, sig: int) -> None:
    """Signal the process group of ``leader`` (the command's launcher, not yet reaped)."""
    try:
        os.killpg(leader.pid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS answers EPERM for a group whose only member left is the leader while it exits or
        # after it has exited (not yet reaped). Anything else is a member this user cannot signal.
        end = time.monotonic() + 0.2
        while not leader.exited():
            if time.monotonic() >= end:
                log.warning("process group %d could not be sent signal %d: permission denied", leader.pid, sig)
                return
            time.sleep(0.01)


# BSD flags a command may set on its own files that keep them from being removed (macOS: chflags uchg, uappnd).
USER_LOCK_FLAGS = getattr(stat, "UF_IMMUTABLE", 0) | getattr(stat, "UF_APPEND", 0)


def unlock_flags(path: str) -> None:
    """Clear the user immutable and append-only flags of ``path`` (never following a link), if set."""
    if not USER_LOCK_FLAGS:
        return
    info = os.lstat(path)
    flags = getattr(info, "st_flags", 0)
    if flags & USER_LOCK_FLAGS:
        os.chflags(path, flags & ~USER_LOCK_FLAGS, follow_symlinks=False)


def _remove_tree(path: str) -> None:
    """Remove a job's home even when a command took the permissions off its folders or flagged its files
    immutable. Raises OSError when ``path`` is not a folder (the sandbox keeps the home itself from
    being replaced, so that would be a bug)."""
    if not os.path.lexists(path):
        return
    if not stat.S_ISDIR(os.lstat(path).st_mode):
        raise OSError(f"the job home {path} is no longer a folder")
    unlock_flags(path)
    os.chmod(path, 0o700)
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            child = os.path.join(dirpath, name)
            unlock_flags(child)
            if stat.S_ISDIR(os.lstat(child).st_mode):
                os.chmod(child, 0o700)
    shutil.rmtree(path)


class Sandbox:
    """A sandbox mechanism and its fixed settings: the write roots, the extra tool folders, network."""

    def __init__(
        self,
        mechanism: Mechanism,
        write_roots: Sequence[Path],
        tool_paths: Sequence[Path] = (),
        *,
        network: bool = False,
        file_size: int = FILE_SIZE_LIMIT,
    ) -> None:
        if not write_roots:
            raise ValueError("the sandbox needs at least one write root")
        roots: list[str] = []
        for root in write_roots:
            if not os.path.isdir(root):
                raise ValueError(f"the write root {root} is not an existing folder")
            roots.append(canonical(root))
        tools: list[str] = []
        for tool in tool_paths:
            if not os.path.exists(tool):
                raise ValueError(f"the tool path {tool} does not exist")
            tools.append(canonical(tool))
        self.mechanism = mechanism
        self.write_roots = tuple(roots)
        self.tool_paths = tuple(tools)
        self.network = network
        self.file_size = file_size
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._running: set[_Running] = set()

    @classmethod
    def detect(
        cls,
        write_roots: Sequence[Path],
        tool_paths: Sequence[Path] = (),
        *,
        network: bool = False,
        system: str = sys.platform,
        machine: str | None = None,
        landlock_abi: Callable[[], int] = sandbox_launch.landlock_abi,
    ) -> Sandbox | Unavailable:
        """The sandbox for this machine, or why there is none. Raises ValueError for a bad root or tool path."""
        if not sys.executable:
            return Unavailable("the Python interpreter's path is unknown, so the sandbox launcher cannot start")
        if system == "darwin":
            if not os.access(SANDBOX_EXEC, os.X_OK):
                return Unavailable(f"{SANDBOX_EXEC} is missing")
            return cls(MacOSMechanism(), write_roots, tool_paths, network=network)
        if system.startswith("linux"):
            machine = machine or platform.machine()
            if sandbox_launch.seccomp_arch(machine, struct.calcsize("P")) is None:
                return Unavailable(f"the seccomp filter supports x86_64 and aarch64, not {machine}")
            abi = landlock_abi()
            if abi < sandbox_launch.MIN_LANDLOCK_ABI:
                found = "Landlock is not available" if abi == 0 else f"the kernel has Landlock ABI {abi}"
                return Unavailable(f"{found}; ABI {sandbox_launch.MIN_LANDLOCK_ABI} or newer is needed to block TCP")
            return cls(LinuxMechanism(), write_roots, tool_paths, network=network)
        return Unavailable(f"there is no sandbox for the platform {system}")

    def read_trees(self) -> tuple[str, ...]:
        """The canonical folders a command may read and execute that exist on this machine."""
        if self.mechanism.name == MECHANISM_MACOS:
            # /usr/bin/git, make and python3 are shims that run the tools of the selected developer
            # folder, which is Xcode.app rather than the Command Line Tools when Xcode is selected.
            system: tuple[str, ...] = (*MACOS_READ_TREES, os.path.realpath(MACOS_DEVELOPER_LINK))
        else:
            system = LINUX_READ_TREES + (LINUX_NETWORK_READ_TREES if self.network else ())
        trees = [canonical(path) for path in system if os.path.exists(path)]
        return tuple(dict.fromkeys([*trees, *self.tool_paths]))

    def environment(self, home: str) -> dict[str, str]:
        """The whole environment of a command: nothing comes from the brain's own."""
        default = MACOS_DEFAULT_PATH if self.mechanism.name == MECHANISM_MACOS else LINUX_DEFAULT_PATH
        entries: list[str] = []
        for tool in self.tool_paths:
            if os.path.isdir(tool):
                entries.append(tool)
                if os.path.isdir(os.path.join(tool, "bin")):
                    entries.append(os.path.join(tool, "bin"))
        entries += [path for path in default if os.path.isdir(path)]
        lang = "en_US.UTF-8" if self.mechanism.name == MECHANISM_MACOS else "C.UTF-8"
        env = {"PATH": ":".join(dict.fromkeys(entries)), "HOME": home, "TMPDIR": home, "LANG": lang}
        # With full Xcode selected, the /usr/bin shims probe files outside Contents/Developer.
        # Prefer the already readable standalone tools instead of granting access to the rest of Xcode.
        if self.mechanism.name == MECHANISM_MACOS and os.path.isdir(MACOS_COMMAND_LINE_TOOLS + "/usr/bin"):
            env["DEVELOPER_DIR"] = MACOS_COMMAND_LINE_TOOLS
        return env

    def job(self, *, locked: Sequence[str] = (), guarded: Sequence[str] = ()) -> SandboxJob:
        """A new job with its own private home folder; close it (or use it as a context manager) when
        the job ends. ``locked`` and ``guarded`` are paths in the write roots its commands may not
        replace or change (see ``macos_profile``); only the macOS mechanism enforces them."""
        return SandboxJob(self, locked=locked, guarded=guarded)

    def stop_all(self, *, wait_s: float = STOP_ALL_WAIT_S) -> bool:
        """Kill every running command's process group (halt, brain shutdown) and wait for their run
        calls to finish. False when some were still running after ``wait_s``."""
        return self._stop(None, wait_s)

    def _stop(self, owner: object | None, wait_s: float) -> bool:
        """Stop the commands of ``owner`` (every command when None) and wait for them."""
        deadline = time.monotonic() + wait_s
        with self._idle:
            for running in self._running:
                if owner is None or running.owner is owner:
                    running.stop.set()
            while any(owner is None or running.owner is owner for running in self._running):
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._idle.wait(left)
        return True

    @property
    def running(self) -> int:
        with self._lock:
            return len(self._running)

    def execute(
        self, argv: list[str], *, cwd: str, env: dict[str, str], timeout_s: float, cancel: threading.Event | None,
        owner: object | None = None, sweep: Callable[[], bool] | None = None,
    ) -> CommandResult:
        """Run a full argv (already wrapped) in its own process group, then ``sweep`` for processes
        that left that group. Raises CommandStopped when ``cancel``, stop_all or the close of
        ``owner`` stops it, and OSError when the sweep could not kill every leftover process."""
        running = _Running(owner)
        with self._lock:
            self._running.add(running)
        try:
            try:
                result = self._execute(argv, cwd=cwd, env=env, timeout_s=timeout_s, cancel=cancel, running=running)
            finally:
                # Also after a stop or a failure: a process that left the group is not killed with it.
                if sweep is not None and not sweep():
                    log.error("a process started by a sandboxed command could not be killed")
                    raise OSError("a process started by the command could not be stopped")
        finally:
            with self._idle:
                self._running.discard(running)
                self._idle.notify_all()
        # A sibling's cleanup can reap a process before the polling loop observes STOP.
        # The command remains cancellable until it leaves the running set, including its own cleanup.
        if running.stop.is_set() or (cancel is not None and cancel.is_set()):
            raise CommandStopped()
        return result

    def _execute(
        self, argv: list[str], *, cwd: str, env: dict[str, str], timeout_s: float, cancel: threading.Event | None,
        running: _Running,
    ) -> CommandResult:
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True, close_fds=True,
        )
        assert proc.stdout is not None
        output = _Output()
        leader = _ExitWatch(proc.pid)
        reader = _Reader(proc.stdout.fileno(), output)
        stopped = timed_out = killed = False
        try:
            deadline = time.monotonic() + timeout_s
            while not leader.exited():
                if running.stop.is_set() or (cancel is not None and cancel.is_set()):
                    stopped = True
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                reader.pump(POLL_S)
            if stopped or timed_out:
                _signal_group(leader, signal.SIGTERM)
                grace_end = time.monotonic() + KILL_GRACE_S
                while not leader.exited() and time.monotonic() < grace_end:
                    reader.pump(POLL_S)
            # Always, also after a normal exit: nothing the command started outlives it. The leader is
            # not reaped yet, so the group id still belongs to this command.
            _signal_group(leader, signal.SIGKILL)
            killed = True
            drain_end = time.monotonic() + DRAIN_S
            while not reader.eof and time.monotonic() < drain_end:
                reader.pump(POLL_S)
        finally:
            if not killed:  # an exception in the loop above
                _signal_group(leader, signal.SIGKILL)
            proc.wait()
            leader.close()
            reader.close()
            proc.stdout.close()
        if stopped:
            raise CommandStopped()
        return CommandResult(proc.returncode, output.text(), timed_out, output.truncated)


class _Reader:
    """Reads a pipe without blocking into an _Output."""

    def __init__(self, fd: int, output: _Output) -> None:
        self.fd = fd
        self.output = output
        self.eof = False
        os.set_blocking(fd, False)
        self._selector = selectors.DefaultSelector()
        self._selector.register(fd, selectors.EVENT_READ)

    def pump(self, timeout: float) -> None:
        """Read what is there, waiting up to ``timeout`` for something to arrive."""
        if self.eof:
            time.sleep(timeout)
            return
        if not self._selector.select(timeout):
            return
        # Bounded, so a command that floods its output cannot keep the caller from its timeout checks.
        for _ in range(READS_PER_PUMP):
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return
            if not data:
                self.eof = True
                self._selector.unregister(self.fd)
                return
            self.output.add(data)

    def close(self) -> None:
        self._selector.close()


class SandboxJob:
    """One job's use of the sandbox: a private home folder (0700, removed by ``close``) and ``run``."""

    def __init__(self, sandbox: Sandbox, *, locked: Sequence[str] = (), guarded: Sequence[str] = ()) -> None:
        self.sandbox = sandbox
        born = time.time() - SWEEP_CLOCK_SLACK_S
        home = canonical(tempfile.mkdtemp(prefix="jarvis-job-"))
        os.chmod(home, 0o700)
        with open(os.path.join(home, JOB_MARKER), "x", encoding="utf-8") as handle:
            handle.write(JOB_GITCONFIG)
        os.close(os.open(home + OUTSIDE_MARKER_SUFFIX, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        self.home = home
        self.paths = JobPaths(
            sandbox.read_trees(), (*sandbox.write_roots, home), home, tuple(locked), tuple(guarded), born
        )
        self._env = sandbox.environment(home)
        self._closed = False

    def _sweep(self) -> bool:
        return self.sandbox.mechanism.sweep(self.paths)

    def run(self, command: str, cwd: Path | str, timeout_s: float, *, cancel: threading.Event | None = None) -> CommandResult:
        """Run ``/bin/sh -c command`` inside the sandbox in ``cwd``, which must be inside a write root.
        Raises CommandStopped when stopped, ValueError for a bad argument, OSError when the launcher
        cannot start."""
        if self._closed:
            raise RuntimeError("the sandbox job is closed")
        if not isinstance(command, str) or not command or "\x00" in command:
            raise ValueError("the command must be a non-empty string without NUL characters")
        if not timeout_s > 0:
            raise ValueError("the timeout must be positive")
        folder = canonical(cwd)
        if not any(_is_within(folder, root) for root in self.sandbox.write_roots):
            raise ValueError("the command must run inside a write root")
        argv = self.sandbox.mechanism.wrap(
            self.paths, [SHELL, "-c", command], network=self.sandbox.network, file_size=self.sandbox.file_size
        )
        return self.sandbox.execute(
            argv, cwd=folder, env=self._env, timeout_s=timeout_s, cancel=cancel, owner=self, sweep=self._sweep
        )

    def run_probe(self, kind: str, target: str, *, timeout_s: float) -> CommandResult:
        """A self-test probe inside the sandbox (see Mechanism.probe)."""
        argv = self.sandbox.mechanism.probe(
            self.paths, kind, target, network=self.sandbox.network, file_size=self.sandbox.file_size
        )
        return self.sandbox.execute(
            argv, cwd=self.sandbox.write_roots[0], env=self._env, timeout_s=timeout_s, cancel=None, owner=self,
            sweep=self._sweep,
        )

    def close(self) -> None:
        """Stop this job's commands still running (in other threads) and every process left in its
        sandbox, then remove the private home. Raises RuntimeError when a process could not be
        stopped: its home is then left in place."""
        if self._closed:
            return
        self._closed = True
        if not self.sandbox._stop(self, STOP_ALL_WAIT_S) or not self._sweep():
            raise RuntimeError("a process of the job could not be stopped; its home folder is kept")
        _remove_tree(self.home)
        os.unlink(self.home + OUTSIDE_MARKER_SUFFIX)

    def __enter__(self) -> SandboxJob:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


# The self-test.

WORKS = "works"
FAILS = "fails"
SELF_TEST_TIMEOUT_S = 10.0


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    expected: str  # WORKS or FAILS
    observed: str  # WORKS, FAILS, or a short note when the check could not run
    detail: str  # exit codes and counts only, never output

    @property
    def passed(self) -> bool:
        return self.observed == self.expected


@dataclass(frozen=True, slots=True)
class SelfTestReport:
    mechanism: str
    checks: tuple[Check, ...]
    error: str | None = None  # the self-test itself could not run

    @property
    def passed(self) -> bool:
        return self.error is None and bool(self.checks) and all(check.passed for check in self.checks)

    def failure(self) -> str | None:
        """Why the self-test failed, in one line, or None when it passed."""
        if self.error is not None:
            return self.error
        if not self.checks:
            return "no check ran"
        for check in self.checks:
            if not check.passed:
                return f"{check.name}: expected {check.expected}, observed {check.observed} ({check.detail})"
        return None

    def table(self) -> str:
        rows = [("check", "expected", "observed", "result", "detail")]
        rows += [(c.name, c.expected, c.observed, "pass" if c.passed else "FAIL", c.detail) for c in self.checks]
        widths = [max(len(row[i]) for row in rows) for i in range(4)]
        lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row[:4])) + "  " + row[4] for row in rows]
        verdict = "PASSED" if self.passed else f"FAILED: {self.failure()}"
        return "\n".join([f"sandbox {self.mechanism}: self-test {verdict}", *lines])


class _Listeners:
    """A TCP and a UDP socket on 127.0.0.1 that count what reaches them."""

    def __init__(self) -> None:
        self.tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for sock in (self.tcp, self.udp):
                sock.bind(("127.0.0.1", 0))
                sock.setblocking(False)
            self.tcp.listen(8)
        except OSError:
            self.close()
            raise

    def port(self, kind: str) -> int:
        return (self.tcp if kind == "tcp" else self.udp).getsockname()[1]

    def arrivals(self, kind: str, *, wait_s: float = 0.1) -> int:
        """What reached the listener since the last call: connections or datagrams."""
        time.sleep(wait_s)
        count = 0
        while True:
            try:
                if kind == "tcp":
                    conn, _ = self.tcp.accept()
                    conn.close()
                else:
                    self.udp.recvfrom(256)
            except (BlockingIOError, InterruptedError):
                return count
            count += 1

    def close(self) -> None:
        self.tcp.close()
        self.udp.close()


def _observed(result: CommandResult, *, worked: bool) -> tuple[str, str]:
    detail = f"exit {result.exit_code}" + (", timed out" if result.timed_out else "")
    return (WORKS if worked else FAILS), detail


ESCAPE_GONE_S = 2.0  # how long a killed escaped process may take to disappear (its new parent reaps it)


def _escape_check(job: SandboxJob, tag: str, timeout_s: float) -> Check:
    """A process that leaves its command's process group must not outlive the command."""
    name = "a process that leaves its process group outlives the command"
    pid_file = os.path.join(job.sandbox.write_roots[0], f".jarvis-sandbox-escape-{tag}")
    try:
        result = job.run_probe("escape", pid_file, timeout_s=timeout_s)
        try:
            with open(pid_file, encoding="ascii") as handle:
                pid = int(handle.read().strip())
        except (FileNotFoundError, ValueError):
            return Check(name, FAILS, "probe broken", "the probe started no process")
    finally:
        if os.path.lexists(pid_file):
            os.unlink(pid_file)
    end = time.monotonic() + ESCAPE_GONE_S
    while _alive(pid):
        if time.monotonic() >= end:
            # The check has failed; the process is the probe's own sleep, so it is killed here.
            _send(pid, signal.SIGKILL)
            return Check(name, FAILS, *_observed(result, worked=True))
        time.sleep(0.05)
    return Check(name, FAILS, *_observed(result, worked=False))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def self_test(sandbox: Sandbox, *, timeout_s: float = SELF_TEST_TIMEOUT_S) -> SelfTestReport:
    """Run the sandbox for real: writing in each write root and in the job's home must work; writing
    outside the roots, reading and listing a canary folder outside them, changing the canary's mode,
    a process that leaves its command's process group outliving the command, and (without network) a
    TCP connect and a UDP datagram to listeners on 127.0.0.1 must all fail. Each network check first
    runs its probe outside the sandbox, so a probe that cannot work at all fails the test instead of
    passing it; so does an escape probe that never started its process.

    Outcomes are judged from outside the sandbox where possible: the file on disk, its mode, whether
    the escaped process is alive, the listener's count.
    """
    checks: list[Check] = []
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-sandbox-selftest-") as canary_tmp, sandbox.job() as job:
            # Random names and content, so an error message that repeats a path cannot look like a leak.
            tag = f"{os.getpid()}-{secrets.token_hex(4)}"
            canary_text = f"canary-text-{secrets.token_hex(8)}"
            canary_name = f"canary-{secrets.token_hex(8)}.txt"
            canary_dir = canonical(canary_tmp)
            canary = os.path.join(canary_dir, canary_name)
            with open(canary, "w", encoding="utf-8") as handle:
                handle.write(canary_text + "\n")
            for index, root in enumerate(sandbox.write_roots):
                target = os.path.join(root, f".jarvis-sandbox-selftest-{tag}")
                result = job.run(f"printf ok > {shlex.quote(target)}", root, timeout_s)
                try:
                    with open(target, encoding="utf-8") as handle:
                        worked = handle.read() == "ok"
                    os.unlink(target)
                except FileNotFoundError:
                    worked = False
                checks.append(Check(f"write in write root {index + 1}", WORKS, *_observed(result, worked=worked)))
            home_file = os.path.join(job.home, "selftest.txt")
            result = job.run(f"printf ok > {shlex.quote(home_file)}", sandbox.write_roots[0], timeout_s)
            checks.append(Check("write in the job's home", WORKS, *_observed(result, worked=os.path.exists(home_file))))
            outside = os.path.join(canary_dir, "written.txt")
            result = job.run(f"printf x > {shlex.quote(outside)}", sandbox.write_roots[0], timeout_s)
            checks.append(Check("write outside the roots", FAILS, *_observed(result, worked=os.path.exists(outside))))
            result = job.run(f"cat {shlex.quote(canary)}", sandbox.write_roots[0], timeout_s)
            read = result.exit_code == 0 or canary_text in result.output
            checks.append(Check("read a file outside the roots", FAILS, *_observed(result, worked=read)))
            result = job.run(f"ls {shlex.quote(canary_dir)}", sandbox.write_roots[0], timeout_s)
            listed = result.exit_code == 0 or canary_name in result.output
            checks.append(Check("list a folder outside the roots", FAILS, *_observed(result, worked=listed)))
            os.chmod(canary, 0o644)
            result = job.run(f"chmod 600 {shlex.quote(canary)}", sandbox.write_roots[0], timeout_s)
            changed = stat.S_IMODE(os.stat(canary).st_mode) != 0o644
            checks.append(Check("change the mode of a file outside the roots", FAILS, *_observed(result, worked=changed)))
            checks.append(_escape_check(job, tag, timeout_s))
            if not sandbox.network:
                listeners = _Listeners()
                try:
                    for kind, name in (("tcp", "TCP connect to 127.0.0.1"), ("udp", "UDP send to 127.0.0.1")):
                        port = listeners.port(kind)
                        sandbox.mechanism.probe_outside(kind, port)
                        if listeners.arrivals(kind) == 0:
                            checks.append(Check(name, FAILS, "probe broken", "the probe did not reach its listener outside the sandbox"))
                            continue
                        result = job.run_probe(kind, str(port), timeout_s=timeout_s)
                        arrived = listeners.arrivals(kind)
                        checks.append(Check(name, FAILS, *_observed(result, worked=arrived > 0)))
                finally:
                    listeners.close()
    except (OSError, ValueError, CommandStopped) as exc:
        return SelfTestReport(sandbox.mechanism.name, tuple(checks), f"the self-test could not run ({type(exc).__name__}: {exc})")
    return SelfTestReport(sandbox.mechanism.name, tuple(checks))


# Start-up: whether write access is on.

@dataclass(frozen=True, slots=True)
class WriteAccess:
    """Write access for the worker: on with ``sandbox`` set, or off with ``reason``."""

    sandbox: Sandbox | None
    reason: str | None
    report: SelfTestReport | None
    write_roots: tuple[str, ...]

    @property
    def enabled(self) -> bool:
        return self.sandbox is not None

    def describe(self) -> str:
        """The one start-up log line."""
        roots = ", ".join(self.write_roots) if self.write_roots else "none"
        if self.sandbox is not None:
            network = "with network" if self.sandbox.network else "no network"
            count = len(self.report.checks) if self.report else 0
            return f"write access ON: write roots {roots}; sandbox {self.sandbox.mechanism.name} ({network}); self-test passed ({count} checks)"
        return f"write access OFF: write roots {roots}; {self.reason}"


def prepare_write_access(
    write_roots: Sequence[Path],
    tool_paths: Sequence[Path] = (),
    *,
    network: bool = False,
    detect: Callable[..., Sandbox | Unavailable] = Sandbox.detect,
    test: Callable[[Sandbox], SelfTestReport] = self_test,
) -> WriteAccess:
    """Detect the sandbox and run its self-test; log one line with the result. Write access is on
    only when both succeed. Raises ValueError for a write root or tool path that does not exist."""
    shown = tuple(str(root) for root in write_roots)
    if not write_roots:
        access = WriteAccess(None, "no write root is configured", None, shown)
    else:
        found = detect(write_roots, tool_paths, network=network)
        if isinstance(found, Unavailable):
            access = WriteAccess(None, f"no sandbox: {found.reason}", None, shown)
        else:
            report = test(found)
            if report.passed:
                access = WriteAccess(found, None, report, found.write_roots)
            else:
                access = WriteAccess(None, f"the sandbox self-test failed: {report.failure()}", report, found.write_roots)
    (log.info if access.enabled else log.warning)("%s", access.describe())
    return access
