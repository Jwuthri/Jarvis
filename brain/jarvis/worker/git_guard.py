"""Git guard: keeps a write job from leaving code that git would later run outside the sandbox.

git runs programs that a repository's own files name: config keys such as core.fsmonitor,
core.pager, aliases and filters, and the hooks. A shell prompt that shows the git status runs git by
itself whenever the user opens the folder, so a write job could otherwise leave code that runs as
the user, unsandboxed, before anyone looks at what the job did.

Two layers:
- Before the job, ``scan`` finds the repositories in the write roots. Their control files (config,
  config.worktree, commondir, hooks/, worktrees/) are *guarded*, and the paths that lead to them (the
  .git entry, the git folder, every folder between the write root and the repository) are *locked*
  in the macOS sandbox profile: a command can neither change them nor move the repository away and
  put another in its place. Landlock (Linux) has no deny rules and cannot enforce this.
- After the job, ``disarm`` scans again. Every control file that changed or is new is renamed to
  "<name>.jarvis-disabled", except the config of a repository the job created whose keys are all in
  SAFE_KEYS (what git init, git remote add and git branch write) and the inert "*.sample" hooks that
  git init copies. The renamed paths are returned; the job's Undo puts every original back.

Bare repositories inside a write root are not looked for.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

GIT = ".git"
CONTROL_FILES = ("config", "config.worktree", "commondir")
CONTROL_FOLDERS = ("hooks", "worktrees")
DISABLED_SUFFIX = ".jarvis-disabled"
SAMPLE_SUFFIX = ".sample"
POINTER_MAX_BYTES = 4096
CONFIG_MAX_BYTES = 65536
# (section, key) pairs, lower case; a subsection ("origin" in remote.origin.url) may be anything.
SAFE_KEYS = frozenset(
    {
        ("core", "repositoryformatversion"), ("core", "filemode"), ("core", "bare"), ("core", "logallrefupdates"),
        ("core", "ignorecase"), ("core", "precomposeunicode"), ("core", "symlinks"),
        ("user", "name"), ("user", "email"), ("init", "defaultbranch"),
        ("extensions", "objectformat"), ("extensions", "refstorage"),
        ("remote", "url"), ("remote", "pushurl"), ("remote", "fetch"),
        ("branch", "remote"), ("branch", "merge"), ("branch", "rebase"),
    }
)
_SECTION = re.compile(r'\[([A-Za-z0-9.-]+)(?:\s+"(?:[^"\\\n]|\\.)*")?\]')
_KEY = re.compile(r"([A-Za-z][A-Za-z0-9-]*)\s*(?:=(.*))?")


@dataclass(frozen=True, slots=True)
class GitScan:
    """The repositories found in the write roots and the fingerprint of every control file."""

    gitdirs: tuple[str, ...]
    fingerprints: dict[str, str]  # path -> fingerprint, for every file below a control path
    locked: tuple[str, ...]  # paths a command may not remove, rename or replace
    guarded: tuple[str, ...]  # paths a command may not change, nor anything below them


def _is_within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _is_git_name(name: str) -> bool:
    # On a case-insensitive disk git finds ".GIT" when it looks for ".git".
    return unicodedata.normalize("NFC", name).casefold() == GIT


def _pointer(path: str) -> str | None:
    """The folder a ".git" file points to ("gitdir: <path>"), resolved, or None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        text = handle.read(POINTER_MAX_BYTES).decode("utf-8", errors="replace")
    first = text.splitlines()[0] if text else ""
    if not first.startswith("gitdir:"):
        return None
    target = first[len("gitdir:") :].strip()
    return os.path.realpath(os.path.join(os.path.dirname(path), target)) if target else None


def _commondir(gitdir: str) -> str | None:
    path = os.path.join(gitdir, "commondir")
    if not os.path.isfile(path) or os.path.islink(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as handle:
        target = handle.readline().strip()
    return os.path.realpath(os.path.join(gitdir, target)) if target else None


def _content(path: str) -> str:
    """The mode and hash of the regular file ``path`` (opened without following a link)."""
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return f"type:{stat.S_IFMT(info.st_mode)}"
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return f"file:{stat.S_IMODE(info.st_mode):o}:{digest.hexdigest()}"


def _fingerprint(path: str) -> str:
    """What git would read at ``path``: a link's target and, when that is a file, its content too."""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        target = os.path.realpath(path)
        return f"link:{os.readlink(path)}:" + (_content(target) if os.path.isfile(target) else "")
    if not stat.S_ISREG(info.st_mode):
        return f"type:{stat.S_IFMT(info.st_mode)}"
    return _content(path)


def _control_paths(gitdir: str) -> list[str]:
    """Every existing file (or link) at or below a control path of ``gitdir``. A control folder that is
    a link (a hooks folder kept in the work tree) is walked through the link."""
    out: list[str] = []
    for name in CONTROL_FILES:
        path = os.path.join(gitdir, name)
        if os.path.lexists(path):
            out.append(path)
    for name in CONTROL_FOLDERS:
        top = os.path.join(gitdir, name)
        if os.path.lexists(top) and not os.path.isdir(top):
            out.append(top)
            continue
        if os.path.islink(top):
            out.append(top)
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames.sort()
            for entry in sorted(filenames) + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
                out.append(os.path.join(dirpath, entry))
    return out


def scan(roots: Sequence[str]) -> GitScan:
    """Find the repositories in ``roots`` (canonical folders) without following links. Raises OSError."""
    gitdirs: list[str] = []
    locked: set[str] = set()

    def add(gitdir: str, entry: str) -> None:
        root = next((root for root in roots if _is_within(gitdir, root)), None)
        if root is None or not os.path.isdir(gitdir):
            return  # outside the roots, a job cannot change it
        if gitdir not in gitdirs:
            gitdirs.append(gitdir)
        for path in (entry, gitdir):
            folder = path
            while _is_within(folder, root) and folder != root:
                locked.add(folder)
                folder = os.path.dirname(folder)

    def failed(error: OSError) -> None:
        raise error

    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, onerror=failed):
            for name in [*dirnames, *filenames]:
                if not _is_git_name(name):
                    continue
                entry = os.path.join(dirpath, name)
                info = os.lstat(entry)
                if stat.S_ISDIR(info.st_mode):
                    add(entry, entry)
                elif stat.S_ISLNK(info.st_mode):
                    add(os.path.realpath(entry), entry)
                else:
                    target = _pointer(entry)
                    if target is not None:
                        add(target, entry)
            # The inside of a git folder holds no repository of its own that git would find from here.
            dirnames[:] = sorted(name for name in dirnames if not _is_git_name(name))
    for gitdir in list(gitdirs):
        common = _commondir(gitdir)
        if common is not None:
            add(common, common)
    fingerprints = {path: _fingerprint(path) for gitdir in gitdirs for path in _control_paths(gitdir)}
    guarded: list[str] = []
    for gitdir in gitdirs:
        for name in (*CONTROL_FILES, *CONTROL_FOLDERS):
            path = os.path.join(gitdir, name)
            guarded.append(path)
            # The sandbox checks the path a link resolves to, so a linked hooks folder is guarded there too.
            target = os.path.realpath(path)
            if target != path and any(_is_within(target, root) for root in roots):
                guarded.append(target)
    return GitScan(tuple(gitdirs), fingerprints, tuple(sorted(locked)), tuple(dict.fromkeys(guarded)))


def safe_config(text: str) -> bool:
    """Whether a git config file sets only keys in SAFE_KEYS. Anything this strict reader does not
    understand (an include, a continued value, a key on a section line) counts as unsafe."""
    section: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        header = _SECTION.fullmatch(line)
        if header is not None:
            section = header.group(1).split(".", 1)[0].lower()
            continue
        key = _KEY.fullmatch(line)
        if key is None or section is None:
            return False
        value = key.group(2) or ""
        if value.rstrip().endswith("\\") or (section, key.group(1).lower()) not in SAFE_KEYS:
            return False
    return True


def _benign_new(path: str, gitdir: str, new_repository: bool) -> bool:
    relative = os.path.relpath(path, gitdir)
    if relative.startswith("hooks/") and path.endswith(SAMPLE_SUFFIX) and not os.path.islink(path):
        return True  # git runs a hook only under its exact name
    if new_repository and relative == "config" and os.path.isfile(path) and not os.path.islink(path):
        if os.path.getsize(path) > CONFIG_MAX_BYTES:
            return False
        with open(path, encoding="utf-8", errors="replace") as handle:
            return safe_config(handle.read())
    return False


def _disable(path: str) -> str:
    target = path + DISABLED_SUFFIX
    count = 1
    while os.path.lexists(target):
        count += 1
        target = f"{path}{DISABLED_SUFFIX}-{count}"
    os.rename(path, target)
    return target


def disarm(before: GitScan, roots: Sequence[str]) -> list[str]:
    """Rename every git control file in ``roots`` that changed since ``before`` or is new, except the
    benign ones (see the module text). Returns the paths that were renamed. Raises OSError."""
    after = scan(roots)
    disabled: list[str] = []
    for path, fingerprint in after.fingerprints.items():
        if before.fingerprints.get(path) == fingerprint:
            continue
        gitdir = max((gitdir for gitdir in after.gitdirs if _is_within(path, gitdir)), key=len)
        if path not in before.fingerprints and _benign_new(path, gitdir, gitdir not in before.gitdirs):
            continue
        _disable(path)
        disabled.append(path)
    return disabled
