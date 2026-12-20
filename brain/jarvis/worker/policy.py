"""ReadPolicy: the only place that decides whether the worker may read or list a path.

Every file tool asks ``check`` for every path it opens or lists, including each entry met while
walking a tree. The path is resolved first (symlinks followed), and every rule is checked on the
resolved path, so a symlink inside a root cannot reach a denied or outside file. A symlink can still
change between the check and the open; the tools open files with O_NOFOLLOW and check the file type
again on the open descriptor, and file permissions stay the main barrier.

Reasons are short and safe to show to a model: they name the rule, never the denied name.
"""

from __future__ import annotations

import fnmatch
import os
import site
import stat
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# Rule (b): a path component with one of these names (compared folded, see fold), or starting with ".env.".
DENIED_COMPONENTS = frozenset(
    {
        ".ssh", ".gnupg", ".aws", ".kube", ".docker", ".azure", "gcloud",
        ".git-credentials", ".netrc", ".npmrc", ".pypirc", ".env",
    }
)
DENIED_COMPONENT_PREFIX = ".env."
# Rule (c): file names that may hold secrets (fnmatch patterns, compared folded).
SECRET_NAME_PATTERNS = (
    "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "*.jks",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*",
    "*credential*", "*secret*", "*.token", "token.json", "*_token", "*-token",
    "*.kdbx", ".htpasswd", "shadow",
)
# Rule (d): system and device trees.
SYSTEM_TREES = ("/proc", "/sys", "/dev", "/run", "/var/run")

ALLOWED = "allowed"
EMPTY_PATH = "the path is empty"
INVALID_PATH = "the path is not valid"
OUTSIDE_ROOTS = "the path is outside the readable folders"
HOME_HIDDEN = "hidden files and folders in the home directory are off limits"
CREDENTIAL_STORE = "credential folders and files are off limits"
SECRET_FILE = "files whose names suggest secrets are off limits"
SYSTEM_PATH = "system and device paths are off limits"
NOT_REGULAR = "only regular files and folders can be read"


@dataclass(frozen=True, slots=True)
class Verdict:
    allowed: bool
    path: Path | None  # the resolved path when allowed
    reason: str


def fold(text: str) -> str:
    """``text`` in the form the deny rules compare: compatibility characters replaced by their plain
    form, accents dropped, and case folded.

    realpath keeps the name as it was asked for, not as it is on disk, and a case-insensitive file
    system folds more than str.lower() does: on APFS ".\u017fsh" (long s) and ".\u00dfh" (sharp s)
    open ".ssh", and an accent or a ligature can name the same file too. Folding further than any
    file system does only denies more.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return unicodedata.normalize("NFKC", plain.casefold())


def _folded_parts(path: str) -> list[str]:
    return [fold(part) for part in Path(path).parts if part != os.sep]


def _is_within(path: str, folder: str) -> bool:
    if folder == os.sep:
        return True
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def denial_reason(resolved: str, home: str) -> str | None:
    """The hard-deny rule that ``resolved`` breaks, or None. ``resolved`` and ``home`` are real paths.

    Every comparison is made on folded text (see ``fold``), so a case-insensitive file system cannot
    slip a variant of a denied name past it.
    """
    folded, folded_home = fold(resolved), fold(home)
    if any(_is_within(folded, tree) for tree in SYSTEM_TREES):
        return SYSTEM_PATH
    if _is_within(folded, folded_home) and folded != folded_home:
        below_home = folded[len(folded_home.rstrip(os.sep)) + 1 :]
        if below_home.startswith("."):
            return HOME_HIDDEN
    parts = _folded_parts(resolved)
    for part in parts:
        if part in DENIED_COMPONENTS or part.startswith(DENIED_COMPONENT_PREFIX):
            return CREDENTIAL_STORE
    # Applied to every component, so a folder named like a secret store hides everything below it.
    for part in parts:
        if any(fnmatch.fnmatchcase(part, pattern) for pattern in SECRET_NAME_PATTERNS):
            return SECRET_FILE
    return None


class ReadPolicy:
    """Read roots and the deny rules. Raises ValueError for a root that is "/", denied, or not a folder."""

    def __init__(self, roots: list[Path], home: Path) -> None:
        if not roots:
            raise ValueError("at least one read root is required")
        self.home = os.path.realpath(home)
        resolved_roots: list[str] = []
        for root in roots:
            resolved = os.path.realpath(root)
            if resolved == os.sep:
                raise ValueError("the read root must not be the file system root /")
            reason = denial_reason(resolved, self.home)
            if reason is not None:
                raise ValueError(f"the read root {root} is not allowed: {reason}")
            if not os.path.isdir(resolved):
                raise ValueError(f"the read root {root} is not an existing folder")
            if resolved not in resolved_roots:
                resolved_roots.append(resolved)
        self._roots = resolved_roots

    @property
    def roots(self) -> list[Path]:
        """The resolved roots, in the order given."""
        return [Path(root) for root in self._roots]

    @property
    def base(self) -> Path:
        """The folder relative paths start from: the first root."""
        return Path(self._roots[0])

    def check(self, path: str, *, base: Path) -> Verdict:
        if not isinstance(path, str) or not path.strip():
            return Verdict(False, None, EMPTY_PATH)
        if "\x00" in path:
            return Verdict(False, None, INVALID_PATH)
        if path == "~" or path.startswith("~/"):
            path = os.path.join(self.home, path[2:])
        try:
            resolved = os.path.realpath(os.path.join(base, path))
        except ValueError:
            # A lone surrogate, which JSON allows, cannot be encoded as a file name.
            return Verdict(False, None, INVALID_PATH)
        reason = denial_reason(resolved, self.home)
        if reason is not None:
            return Verdict(False, None, reason)
        # Exact on purpose: a case variant of a root is treated as outside, which is stricter.
        if not any(_is_within(resolved, root) for root in self._roots):
            return Verdict(False, None, OUTSIDE_ROOTS)
        try:
            mode = os.stat(resolved).st_mode
        except FileNotFoundError:
            # Not a policy matter: the tool reports the missing path as an error.
            return Verdict(True, Path(resolved), ALLOWED)
        except OSError:
            return Verdict(False, None, INVALID_PATH)
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            return Verdict(False, None, NOT_REGULAR)
        return Verdict(True, Path(resolved), ALLOWED)

    def display(self, path: Path) -> str:
        """``path`` as the model should see it: relative to the first root when inside it, else absolute."""
        return _display(path, self._roots[0])


def _display(path: Path, base: str) -> str:
    text = str(path)
    if text == base:
        return "."
    if text.startswith(base + os.sep):
        return text[len(base) + 1 :]
    return text


# Write access (M3b).

OUTSIDE_WRITE_ROOTS = "the path is outside the write folders"
GIT_FOLDER = "files inside a .git folder cannot be changed with the file tools"
LINK_LEAVES = "a symbolic link in the path leads out of the write folders"
NOT_A_FILE = "only regular files can be written"
GIT = ".git"


def default_protected(state_dir: Path) -> list[Path]:
    """The folders no write root or tool path may overlap: the brain's state folder (audit log, undo
    archives) and the checkout that holds the brain's code (brain/, web/, scripts/, the venv), because
    the user runs that code later without any sandbox."""
    return [state_dir.expanduser(), Path(__file__).resolve().parents[3]]


def write_protected(state_dir: Path) -> list[Path]:
    """The folders no write root may overlap: ``default_protected`` and the Python that runs the brain
    (its prefixes, its folder and site-packages). The sandbox launcher starts on that Python before the
    sandbox is in place, so a .pth file planted there would run unsandboxed. Commands may still read it."""
    interpreter = {sys.prefix, sys.base_prefix, sys.exec_prefix, os.path.dirname(os.path.realpath(sys.executable))}
    interpreter.update(site.getsitepackages())
    return [*default_protected(state_dir), *(Path(path) for path in sorted(interpreter) if path)]


def _overlaps(path: str, folder: str) -> bool:
    return _is_within(path, folder) or _is_within(folder, path)


class WritePolicy:
    """The folders the worker may change, and the check for every path a write tool changes.

    A path may be written when its resolved location is inside a write root, no ReadPolicy deny rule
    matches it, no component of it is a .git folder, and no symbolic link met along the given path,
    inside a write root, leads out of the write roots. The tools then open every folder below the
    root with O_NOFOLLOW, so a link swapped in after the check is refused too.

    Raises ValueError for a root that does not exist, is not a folder, is "/", is or holds the home
    folder, is denied, lies in a .git folder, overlaps a protected folder (``default_protected``), or
    overlaps another root.
    """

    def __init__(self, roots: list[Path], home: Path, *, protected: list[Path]) -> None:
        if not roots:
            raise ValueError("at least one write root is required")
        self.home = os.path.realpath(home)
        guarded = [os.path.realpath(folder) for folder in protected]
        resolved_roots: list[str] = []
        for root in roots:
            resolved = os.path.realpath(root)
            if not os.path.isdir(resolved):
                raise ValueError(f"the write root {root} is not an existing folder")
            if resolved == os.sep:
                raise ValueError("the write root must not be the file system root /")
            if _is_within(self.home, resolved):
                raise ValueError(f"the write root {root} must not be the home folder or a folder that holds it")
            reason = denial_reason(resolved, self.home)
            if reason is not None:
                raise ValueError(f"the write root {root} is not allowed: {reason}")
            if GIT in _folded_parts(resolved):
                raise ValueError(f"the write root {root} is not allowed: it is inside a .git folder")
            for folder in guarded:
                if _overlaps(resolved, folder):
                    raise ValueError(f"the write root {root} must not overlap {folder}, which holds Jarvis's own code or state")
            for other in resolved_roots:
                # Nested roots would be archived twice and could not be restored by renames.
                if other != resolved and _overlaps(resolved, other):
                    raise ValueError(f"the write root {root} must not overlap the write root {other}; give only the outer one")
            if resolved not in resolved_roots:
                resolved_roots.append(resolved)
        self._roots = resolved_roots

    @property
    def roots(self) -> list[Path]:
        """The resolved roots, in the order given."""
        return [Path(root) for root in self._roots]

    @property
    def base(self) -> Path:
        """The folder relative paths start from, and where commands run: the first root."""
        return Path(self._roots[0])

    def root_of(self, resolved: Path) -> Path:
        """The write root that holds ``resolved`` (a path this policy allowed); the innermost one."""
        text = str(resolved)
        return Path(max((root for root in self._roots if _is_within(text, root)), key=len))

    def check(self, path: str, *, base: Path) -> Verdict:
        if not isinstance(path, str) or not path.strip():
            return Verdict(False, None, EMPTY_PATH)
        if "\x00" in path:
            return Verdict(False, None, INVALID_PATH)
        if path == "~" or path.startswith("~/"):
            path = os.path.join(self.home, path[2:])
        try:
            joined = os.path.join(base, path)
            resolved = os.path.realpath(joined)
            if self._link_leaves(joined):
                return Verdict(False, None, LINK_LEAVES)
        except (ValueError, OSError):
            # A lone surrogate, which JSON allows, cannot be encoded as a file name.
            return Verdict(False, None, INVALID_PATH)
        reason = denial_reason(resolved, self.home)
        if reason is not None:
            return Verdict(False, None, reason)
        if not any(_is_within(resolved, root) for root in self._roots):
            return Verdict(False, None, OUTSIDE_WRITE_ROOTS)
        if GIT in _folded_parts(resolved):
            return Verdict(False, None, GIT_FOLDER)
        try:
            mode = os.lstat(resolved).st_mode
        except FileNotFoundError:
            return Verdict(True, Path(resolved), ALLOWED)
        except OSError:
            return Verdict(False, None, INVALID_PATH)
        if not stat.S_ISREG(mode):
            return Verdict(False, None, NOT_A_FILE)
        return Verdict(True, Path(resolved), ALLOWED)

    def _link_leaves(self, joined: str) -> bool:
        """Whether a symbolic link inside a write root, met while walking ``joined`` component by
        component, resolves to a place outside every write root."""
        current = os.sep
        for part in Path(joined).parts[1:]:
            current = os.path.join(current, part)
            if part in (".", ".."):
                current = os.path.normpath(current)
                continue
            if not os.path.islink(current):
                continue
            target = os.path.realpath(current)
            inside_root = any(_is_within(os.path.realpath(os.path.dirname(current)), root) for root in self._roots)
            if inside_root and not any(_is_within(target, root) for root in self._roots):
                return True
            current = target
        return False

    def display(self, path: Path) -> str:
        """``path`` as the model should see it: relative to the first root when inside it, else absolute."""
        return _display(path, self._roots[0])


def check_tool_paths(paths: list[Path], home: Path, *, protected: list[Path]) -> list[Path]:
    """The resolved tool folders that sandboxed commands may read and run programs from. Raises
    ValueError for one that does not exist, is "/", is or holds the home folder, overlaps a protected
    folder, or breaks a deny rule. Hidden folders in the home folder are refused too, tool managers
    such as ~/.pyenv included: a hidden folder there can hold credentials next to the programs."""
    home_real = os.path.realpath(home)
    guarded = [os.path.realpath(folder) for folder in protected]
    out: list[Path] = []
    for path in paths:
        resolved = os.path.realpath(path)
        if not os.path.exists(resolved):
            raise ValueError(f"the tool path {path} does not exist")
        if resolved == os.sep or _is_within(home_real, resolved):
            raise ValueError(f"the tool path {path} must not be / or the home folder or a folder that holds it")
        reason = denial_reason(resolved, home_real)
        if reason is not None:
            raise ValueError(f"the tool path {path} is not allowed: {reason}")
        for folder in guarded:
            if _overlaps(resolved, folder):
                raise ValueError(f"the tool path {path} must not overlap {folder}, which holds Jarvis's own code or state")
        if Path(resolved) not in out:
            out.append(Path(resolved))
    return out
