"""The sandbox launcher: ``python -I sandbox_launch.py [options] -- program [args...]``.

It runs between the brain and every worker command. It sets the resource limits (no core files, a
file size cap), applies the Linux sandbox when asked (Landlock for the file system and TCP, a seccomp
filter for every other socket), and then replaces itself with the program, so the limits and the
sandbox hold for the program and for every child it starts. On macOS the program is
/usr/bin/sandbox-exec, which applies the macOS sandbox itself; the launcher only sets the limits there.

The brain runs this file by path with ``-I``: it imports nothing outside the standard library, and
it must not, because the brain's own package is not on the path of an isolated interpreter. The
brain imports the same file as ``jarvis.worker.sandbox_launch`` for its pure functions.

Every struct and BPF program is built by a pure function with exact-byte unit tests; the part that
talks to the kernel is the few calls in ``_landlock_syscall``, ``apply_landlock`` and
``apply_seccomp``. Constants are cited from the kernel's UAPI headers.

A failure to apply the sandbox exits with LAUNCH_FAILED and one line on stderr; the program never
runs without the sandbox it was asked for.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import resource
import socket
import stat
import struct
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass

LAUNCH_FAILED = 125  # the exit code when the launcher could not set up the sandbox

# include/uapi/linux/landlock.h
LANDLOCK_CREATE_RULESET_VERSION = 1 << 0
LANDLOCK_RULE_PATH_BENEATH = 1
ACCESS_FS_EXECUTE = 1 << 0
ACCESS_FS_WRITE_FILE = 1 << 1
ACCESS_FS_READ_FILE = 1 << 2
ACCESS_FS_READ_DIR = 1 << 3
ACCESS_FS_REMOVE_DIR = 1 << 4
ACCESS_FS_REMOVE_FILE = 1 << 5
ACCESS_FS_MAKE_CHAR = 1 << 6
ACCESS_FS_MAKE_DIR = 1 << 7
ACCESS_FS_MAKE_REG = 1 << 8
ACCESS_FS_MAKE_SOCK = 1 << 9
ACCESS_FS_MAKE_FIFO = 1 << 10
ACCESS_FS_MAKE_BLOCK = 1 << 11
ACCESS_FS_MAKE_SYM = 1 << 12
ACCESS_FS_REFER = 1 << 13  # ABI 2
ACCESS_FS_TRUNCATE = 1 << 14  # ABI 3
ACCESS_FS_IOCTL_DEV = 1 << 15  # ABI 5
ACCESS_NET_BIND_TCP = 1 << 0  # ABI 4
ACCESS_NET_CONNECT_TCP = 1 << 1  # ABI 4
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0  # ABI 6
SCOPE_SIGNAL = 1 << 1  # ABI 6
# The rights the kernel allows in a rule on a file that is not a directory (security/landlock/fs.c, ACCESS_FILE).
FILE_RIGHTS = ACCESS_FS_EXECUTE | ACCESS_FS_WRITE_FILE | ACCESS_FS_READ_FILE | ACCESS_FS_TRUNCATE | ACCESS_FS_IOCTL_DEV
READ_RIGHTS = ACCESS_FS_EXECUTE | ACCESS_FS_READ_FILE | ACCESS_FS_READ_DIR
# TCP rules need ABI 4; below it there is no sandbox at all.
MIN_LANDLOCK_ABI = 4

# Syscall numbers. Landlock's are the same on every architecture (include/uapi/asm-generic/unistd.h).
SYS_LANDLOCK_CREATE_RULESET = 444
SYS_LANDLOCK_ADD_RULE = 445
SYS_LANDLOCK_RESTRICT_SELF = 446

# include/uapi/linux/prctl.h
PR_SET_SECCOMP = 22
PR_SET_NO_NEW_PRIVS = 38
# include/uapi/linux/seccomp.h
SECCOMP_MODE_FILTER = 2
SECCOMP_RET_KILL_PROCESS = 0x80000000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_DATA_NR = 0  # offsetof(struct seccomp_data, nr)
SECCOMP_DATA_ARCH = 4  # offsetof(struct seccomp_data, arch)
SECCOMP_DATA_ARG0 = 16  # offsetof(struct seccomp_data, args[0]); the low 32 bits on a little-endian machine
SECCOMP_DATA_ARG1 = 24  # offsetof(struct seccomp_data, args[1]); the low 32 bits
EPERM = 1
# include/uapi/linux/bpf_common.h
BPF_LD_W_ABS = 0x00 | 0x00 | 0x20  # BPF_LD | BPF_W | BPF_ABS
BPF_ALU_AND_K = 0x04 | 0x50 | 0x00  # BPF_ALU | BPF_AND | BPF_K
BPF_JEQ_K = 0x05 | 0x10 | 0x00  # BPF_JMP | BPF_JEQ | BPF_K
BPF_JGE_K = 0x05 | 0x30 | 0x00  # BPF_JMP | BPF_JGE | BPF_K
BPF_RET_K = 0x06 | 0x00  # BPF_RET | BPF_K
# include/linux/socket.h
AF_UNIX = 1
AF_INET = 2
AF_INET6 = 10
# include/linux/net.h: SOCK_DGRAM, and SOCK_TYPE_MASK, which leaves out SOCK_NONBLOCK and SOCK_CLOEXEC
SOCK_DGRAM = 2
SOCK_TYPE_MASK = 0xF


@dataclass(frozen=True, slots=True)
class SeccompArch:
    """What the filter needs to know about one architecture."""

    name: str
    audit_arch: int  # include/uapi/linux/audit.h: EM_* | __AUDIT_ARCH_64BIT | __AUDIT_ARCH_LE
    socket: int
    socketpair: int
    connect: int
    io_uring_setup: int
    x32_bit: int | None  # x86_64 only: syscalls with this bit set are the x32 ABI


SECCOMP_ARCHES = {
    # arch/x86/entry/syscalls/syscall_64.tbl; EM_X86_64 = 62; __X32_SYSCALL_BIT = 0x40000000
    "x86_64": SeccompArch(
        "x86_64", 0xC000003E, socket=41, socketpair=53, connect=42, io_uring_setup=425, x32_bit=0x40000000
    ),
    # include/uapi/asm-generic/unistd.h; EM_AARCH64 = 183
    "aarch64": SeccompArch("aarch64", 0xC00000B7, socket=198, socketpair=199, connect=203, io_uring_setup=425, x32_bit=None),
}


# Pure builders.

def handled_fs(abi: int) -> int:
    """Every file system right the kernel of this Landlock ABI knows; all of them are handled."""
    rights = (1 << 13) - 1  # ABI 1: EXECUTE through MAKE_SYM
    if abi >= 2:
        rights |= ACCESS_FS_REFER
    if abi >= 3:
        rights |= ACCESS_FS_TRUNCATE
    if abi >= 5:
        rights |= ACCESS_FS_IOCTL_DEV
    return rights


def ruleset_attr(abi: int, *, network: bool) -> bytes:
    """struct landlock_ruleset_attr {__u64 handled_access_fs; __u64 handled_access_net; __u64 scoped;}, cut
    to the size this ABI knows. Raises ValueError below MIN_LANDLOCK_ABI.

    Without network, TCP bind and connect are handled and no rule allows them. With network, TCP is
    not handled at all. From ABI 6, abstract unix sockets and signals are scoped to the sandbox.
    """
    if abi < MIN_LANDLOCK_ABI:
        raise ValueError(f"Landlock ABI {abi} has no TCP rules; at least {MIN_LANDLOCK_ABI} is needed")
    net = 0 if network else ACCESS_NET_BIND_TCP | ACCESS_NET_CONNECT_TCP
    if abi < 6:
        return struct.pack("<QQ", handled_fs(abi), net)
    return struct.pack("<QQQ", handled_fs(abi), net, SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL)


def path_rights(abi: int, *, writable: bool, is_dir: bool) -> int:
    """The rights of one rule: read and execute, or everything handled; only file rights on a file."""
    rights = handled_fs(abi) if writable else READ_RIGHTS
    return rights if is_dir else rights & FILE_RIGHTS


def path_beneath_attr(allowed_access: int, parent_fd: int) -> bytes:
    """struct landlock_path_beneath_attr {__u64 allowed_access; __s32 parent_fd;} __attribute__((packed))."""
    return struct.pack("<Qi", allowed_access, parent_fd)


def _insn(code: int, jt: int, jf: int, k: int) -> bytes:
    """struct sock_filter {__u16 code; __u8 jt; __u8 jf; __u32 k;} (include/uapi/linux/filter.h)."""
    return struct.pack("<HBBI", code, jt, jf, k)


def seccomp_filter(arch: SeccompArch, *, network: bool) -> bytes:
    """The seccomp BPF program, as the bytes of its struct sock_filter array.

    - Another architecture (a 32-bit compat call, for example) kills the process: its syscall numbers
      differ, and i386 can make sockets through socketcall.
    - x32 calls on x86_64 and io_uring_setup fail with EPERM: io_uring can open sockets without socket().
    - socket() fails with EPERM for every family except AF_UNIX; with network, AF_INET and AF_INET6 too.
    - Without network, connect() fails with EPERM. The only sockets left are unix sockets, and Landlock
      does not check a connect to a socket file, so this is what keeps the command from reaching a
      stream service of the user's session (D-Bus, Docker, an agent).
    - socket() and socketpair() fail with EPERM for an AF_UNIX datagram socket, with or without
      network: a datagram needs no connect(), so sendto() could reach any datagram service (the
      journal, syslog) otherwise. Stream socketpairs still work.
    """
    # Instructions as (code, jump-if-true label, jump-if-false label, k); a label is a string entry
    # that names the position of the next instruction. Labels are resolved below.
    program: list[tuple[int, str | None, str | None, int] | str] = [
        (BPF_LD_W_ABS, None, None, SECCOMP_DATA_ARCH),
        (BPF_JEQ_K, None, "kill", arch.audit_arch),
        (BPF_LD_W_ABS, None, None, SECCOMP_DATA_NR),
    ]
    if arch.x32_bit is not None:
        program.append((BPF_JGE_K, "deny", None, arch.x32_bit))
    program.append((BPF_JEQ_K, "deny", None, arch.io_uring_setup))
    if not network:
        program.append((BPF_JEQ_K, "deny", None, arch.connect))
    program.append((BPF_JEQ_K, "type", None, arch.socketpair))
    program.append((BPF_JEQ_K, None, "allow", arch.socket))
    program.append((BPF_LD_W_ABS, None, None, SECCOMP_DATA_ARG0))
    for family in [AF_INET, AF_INET6] if network else []:
        program.append((BPF_JEQ_K, "allow", None, family))
    program.append((BPF_JEQ_K, None, "deny", AF_UNIX))
    program += [
        "type",
        (BPF_LD_W_ABS, None, None, SECCOMP_DATA_ARG1),
        (BPF_ALU_AND_K, None, None, SOCK_TYPE_MASK),
        (BPF_JEQ_K, "deny", "allow", SOCK_DGRAM),
        "deny",
        (BPF_RET_K, None, None, SECCOMP_RET_ERRNO | EPERM),
        "allow",
        (BPF_RET_K, None, None, SECCOMP_RET_ALLOW),
        "kill",
        (BPF_RET_K, None, None, SECCOMP_RET_KILL_PROCESS),
    ]
    labels: dict[str, int] = {}
    instructions: list[tuple[int, str | None, str | None, int]] = []
    for entry in program:
        if isinstance(entry, str):
            labels[entry] = len(instructions)
        else:
            instructions.append(entry)
    out = bytearray()
    for index, (code, jt, jf, k) in enumerate(instructions):
        # A jump offset counts the instructions skipped after this one; no label means the next one.
        jump_true = 0 if jt is None else labels[jt] - index - 1
        jump_false = 0 if jf is None else labels[jf] - index - 1
        out += _insn(code, jump_true, jump_false, k)
    return bytes(out)


def seccomp_arch(machine: str, pointer_bytes: int) -> SeccompArch | None:
    """The filter's architecture for ``platform.machine()`` and the interpreter's pointer size, or None
    when the filter does not support it (then there is no sandbox)."""
    names = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
    name = names.get(machine.lower())
    if name is None or pointer_bytes != 8:
        return None
    return SECCOMP_ARCHES[name]


# The kernel-facing part (Linux only).

def _libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    libc.prctl.restype = ctypes.c_int
    return libc


def _check(result: int, what: str) -> int:
    if result < 0:
        errno = ctypes.get_errno()
        raise OSError(errno, f"{what}: {os.strerror(errno)}")
    return result


def landlock_abi() -> int:
    """The kernel's Landlock ABI version; 0 when Landlock is missing or disabled, or not on Linux
    (syscall number 444 means something else on other kernels)."""
    if not sys.platform.startswith("linux"):
        return 0
    libc = _libc()
    result = libc.syscall(
        ctypes.c_long(SYS_LANDLOCK_CREATE_RULESET), ctypes.c_void_p(None), ctypes.c_size_t(0),
        ctypes.c_uint32(LANDLOCK_CREATE_RULESET_VERSION),
    )
    return max(int(result), 0)


def apply_landlock(abi: int, *, read_paths: Sequence[str], write_paths: Sequence[str], network: bool) -> None:
    """Restrict this process and its future children. Read paths that do not exist are skipped (not
    every system has /lib32); a missing write path raises."""
    libc = _libc()
    attr = ruleset_attr(abi, network=network)
    buffer = ctypes.create_string_buffer(attr, len(attr))
    ruleset = _check(
        libc.syscall(ctypes.c_long(SYS_LANDLOCK_CREATE_RULESET), buffer, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0)),
        "landlock_create_ruleset",
    )
    try:
        rules = [(path, False) for path in read_paths] + [(path, True) for path in write_paths]
        for path, writable in rules:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                if writable:
                    raise
                continue
            try:
                is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
                rule = path_beneath_attr(path_rights(abi, writable=writable, is_dir=is_dir), fd)
                rule_buffer = ctypes.create_string_buffer(rule, len(rule))
                _check(
                    libc.syscall(
                        ctypes.c_long(SYS_LANDLOCK_ADD_RULE), ctypes.c_int(ruleset),
                        ctypes.c_int(LANDLOCK_RULE_PATH_BENEATH), rule_buffer, ctypes.c_uint32(0),
                    ),
                    f"landlock_add_rule {path}",
                )
            finally:
                os.close(fd)
        _check(libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "prctl(PR_SET_NO_NEW_PRIVS)")
        _check(
            libc.syscall(ctypes.c_long(SYS_LANDLOCK_RESTRICT_SELF), ctypes.c_int(ruleset), ctypes.c_uint32(0)),
            "landlock_restrict_self",
        )
    finally:
        os.close(ruleset)


class _SockFprog(ctypes.Structure):
    """struct sock_fprog {unsigned short len; struct sock_filter *filter;} (include/uapi/linux/filter.h)."""

    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def apply_seccomp(program: bytes) -> None:
    """Install ``program`` (from seccomp_filter) on this process; it is inherited by every child."""
    libc = _libc()
    buffer = ctypes.create_string_buffer(program, len(program))
    fprog = _SockFprog(len(program) // 8, ctypes.cast(buffer, ctypes.c_void_p))
    _check(libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "prctl(PR_SET_NO_NEW_PRIVS)")
    _check(libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0), "prctl(PR_SET_SECCOMP)")


# Probes for the self-test: the same function runs inside the sandbox (``--probe``) and, as the
# control of the network probes, in the brain without it.

PROBE_PAYLOAD = b"jarvis-sandbox-probe"
ESCAPE_SLEEP_S = 30


def probe(kind: str, target: str) -> None:
    """Connect over TCP, or send one UDP datagram, to 127.0.0.1:``target`` (a port); or ("escape")
    start a process in a new session, so outside the caller's process group, that writes its pid to
    the file ``target`` and sleeps. Raises OSError on failure."""
    if kind == "tcp":
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(3)
            sock.connect(("127.0.0.1", int(target)))
    elif kind == "udp":
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(PROBE_PAYLOAD, ("127.0.0.1", int(target)))
    elif kind == "escape":
        child = os.fork()
        if child == 0:
            try:
                os.setsid()
                grandchild = os.fork()
                if grandchild == 0:
                    time.sleep(ESCAPE_SLEEP_S)
                    os._exit(0)
                with open(target, "w", encoding="ascii") as handle:
                    handle.write(f"{grandchild}\n")
            finally:
                os._exit(0)
        os.waitpid(child, 0)
    else:
        raise ValueError(f"unknown probe {kind!r}")


# The launcher.

def _parse(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="sandbox_launch", description="Run a program with limits and a sandbox.")
    parser.add_argument("--file-size", type=int, required=True, help="RLIMIT_FSIZE in bytes")
    parser.add_argument("--landlock", action="store_true", help="apply the Linux sandbox before the program starts")
    parser.add_argument("--read", action="append", default=[], help="a path the program may read and execute")
    parser.add_argument("--write", action="append", default=[], help="a folder the program may read and change")
    parser.add_argument("--network", action="store_true", help="leave TCP and UDP open")
    parser.add_argument("--probe", nargs=2, metavar=("KIND", "TARGET"), help="run a self-test probe instead of a program")
    parser.add_argument("program", nargs="*", help="the program and its arguments, after --")
    args = parser.parse_args(argv)
    if bool(args.probe) == bool(args.program):
        parser.error("give either --probe or a program")
    if args.probe and not args.landlock:
        parser.error("--probe only runs inside the Linux sandbox")
    return args


def main(argv: Sequence[str]) -> int:
    args = _parse(argv)
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (args.file_size, args.file_size))
        if args.landlock:
            import platform

            arch = seccomp_arch(platform.machine(), struct.calcsize("P"))
            if arch is None:
                raise OSError(f"the seccomp filter does not support {platform.machine()}")
            abi = landlock_abi()
            if abi < MIN_LANDLOCK_ABI:
                raise OSError(f"Landlock ABI {abi} is too old; {MIN_LANDLOCK_ABI} or newer is needed")
            apply_landlock(abi, read_paths=args.read, write_paths=args.write, network=args.network)
            apply_seccomp(seccomp_filter(arch, network=args.network))
    except Exception as exc:  # whatever went wrong, the program must not start without its sandbox
        print(f"jarvis sandbox: {type(exc).__name__}: {exc}", file=sys.stderr)
        return LAUNCH_FAILED
    if args.probe:
        kind, target = args.probe
        try:
            probe(kind, target)
        except OSError as exc:
            print(f"probe {kind} failed: {exc.strerror or exc}", file=sys.stderr)
            return 1
        return 0
    try:
        os.execv(args.program[0], args.program)
    except OSError as exc:
        print(f"jarvis sandbox: cannot start {args.program[0]}: {exc.strerror}", file=sys.stderr)
        return LAUNCH_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
