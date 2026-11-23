import os
import platform
import ctypes
import ntpath
import stat
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

PathString = Union[str, Path]

# Maximum length of a regular Windows path (MAX_PATH)
MAX_PATH_LENGTH = 260

# Maximum length of an extended Windows path ("\\?\" prefix)
MAX_EXTENDED_PATH_LENGTH = 32767

# Extended-length path prefix ("\\?\")
EXTENDED_PATH_PREFIX = "\\\\?\\"

# Characters forbidden in Windows file and folder names
FORBIDDEN_CHARS = '/:*?"<>|'

# Hidden file attribute FILE_ATTRIBUTE_HIDDEN (WinAPI value)
FILE_ATTRIBUTE_HIDDEN = 0x2

# Invalid result of GetFileAttributesW (INVALID_FILE_ATTRIBUTES)
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def is_windows_os() -> bool:
    """Check whether the program is running on Windows.

    Returns:
        True if the operating system is Windows, False otherwise.
    """
    return platform.system() == "Windows"


def validate_windows_path(path: PathString,
                          check_exists: bool = True) -> Tuple[bool, str]:
    """Validate a Windows path.

    The following are checked:
    * forbidden characters in names: / : * ? " < > |
      (the drive letter "C:" and the extended prefix "\\?\"
      are allowed exceptions);
    * path length: at most 260 characters for regular paths
      (up to 32767 for extended paths "\\?\\...");
    * existence of the path on disk (when check_exists=True).

    Args:
        path: the path to validate (str or pathlib.Path).
        check_exists: whether to check that the path actually
            exists. Defaults to True. On non-Windows systems the
            existence check uses the host file system, so Windows
            paths will be reported as non-existent there.

    Returns:
        (True, "") if the path is valid;
        (False, "error message") otherwise.
    """
    if isinstance(path, Path):
        path_str = str(path)
    elif isinstance(path, str):
        path_str = path
    else:
        return False, f"Invalid path type: {type(path).__name__}"

    if not path_str:
        return False, "Path must not be empty"

    is_extended = path_str.startswith(EXTENDED_PATH_PREFIX)

    if not is_extended and len(path_str) > MAX_PATH_LENGTH:
        return False, (f"Path length exceeded: "
                       f"{len(path_str)} > {MAX_PATH_LENGTH} characters")
    if len(path_str) > MAX_EXTENDED_PATH_LENGTH:
        return False, (f"Extended path length exceeded: "
                       f"{len(path_str)} > {MAX_EXTENDED_PATH_LENGTH} "
                       f"characters")

    # String used for character checks: without the "\\?\" prefix;
    # a UNC path is normalized to the regular "\\server\share" form
    check_str = path_str
    if is_extended:
        body = path_str[len(EXTENDED_PATH_PREFIX):]
        if body[:4].upper() == "UNC\\":
            check_str = "\\\\" + body[4:]
        else:
            check_str = body

    # Forbidden characters are checked in every name segment.
    # The first segment may carry a drive letter ("C:", "C:folder");
    # UNC segments ("\\server\share\...") are checked in full.
    for index, segment in enumerate(check_str.split("\\")):
        name = segment
        if (index == 0 and len(segment) >= 2 and segment[1] == ":"
                and segment[0].isalpha()):
            # Drive letter "C:" — check only the part after ":"
            name = segment[2:]
        if not name:
            continue
        for char in FORBIDDEN_CHARS:
            if char in name:
                message = (f"Forbidden character '{char}' "
                           f"in name '{segment}'")
                if char == "/":
                    message += " (Windows path separator is '\\')"
                return False, message

    if check_exists and not os.path.exists(path_str):
        return False, f"Path does not exist: {path_str}"

    return True, ""


def format_size(size_bytes: int) -> str:
    """Format a file size in a human-readable Windows-style form.

    Windows units are used: bytes, KB, MB, GB, TB
    (division by 1024, but labels are KB/MB/GB without the "Ki" prefix).

    Examples: 1024 -> "1.0 KB", 1500000 -> "1.4 MB", 512 -> "512 bytes".

    Args:
        size_bytes: file size in bytes (non-negative integer).

    Returns:
        A string with the size and the unit of measurement.

    Raises:
        ValueError: if size_bytes is negative.
    """
    if size_bytes < 0:
        raise ValueError("File size must not be negative")

    units = ["bytes", "KB", "MB", "GB", "TB"]
    value = float(size_bytes)
    unit_index = 0

    while value >= 1024.0 and unit_index < len(units) - 1:
        value /= 1024.0
        unit_index += 1

    if unit_index == 0:
        # Bytes are printed as an integer: 0 bytes, 1 byte, 512 bytes
        if size_bytes == 1:
            return "1 byte"
        return f"{size_bytes} bytes"

    rounded = round(value, 1)
    # Rounding up to 1024.0 KB and the like moves to the next unit
    if rounded >= 1024.0 and unit_index < len(units) - 1:
        rounded /= 1024.0
        unit_index += 1

    return f"{rounded:.1f} {units[unit_index]}"


def get_parent_path(path: PathString) -> str:
    """Get the parent directory with Windows path semantics.

    Peculiarities (os.path/ntpath semantics on Windows):
    * "C:\\" -> "C:\\" (drive root is its own parent);
    * "C:\\Users" -> "C:\\";
    * "C:\\Users\\Admin" -> "C:\\Users";
    * "C:folder" -> "C:\\" (drive-relative path);
    * "\\\\server\\share\\dir" -> "\\\\server\\share" (UNC);
    * "folder" -> "" (relative path without a parent).

    Args:
        path: the path (str or pathlib.Path).

    Returns:
        The parent directory path in Windows format.
    """
    path_str = str(path) if isinstance(path, Path) else path
    parent = ntpath.dirname(path_str)

    if parent.endswith(":"):
        # "C:" (path relative to the drive's current dir) -> "C:\\"
        parent += "\\"
    elif not parent:
        drive, _rest = ntpath.splitdrive(path_str)
        if drive and not drive.startswith("\\\\"):
            # "C:" -> "C:\\" (drive root)
            parent = drive + "\\"
        elif drive:
            # UNC root "\\server\share" stays as is
            parent = drive
    elif (parent.startswith("\\\\")
          and not parent.startswith(EXTENDED_PATH_PREFIX)
          and parent.endswith("\\")):
        # UNC root "\\server\share\\" -> "\\server\share"
        stripped = parent.rstrip("\\")
        if stripped.startswith("\\\\"):
            parent = stripped

    return parent


def safe_windows_listdir(path: PathString) -> List[str]:
    """Safely list the contents of a Windows directory.

    Args:
        path: path to the directory (str or pathlib.Path).

    Returns:
        A list of directory item names, or an empty list on error:
        PermissionError (access denied),
        FileNotFoundError (directory not found),
        OSError (long paths and other OS errors).
    """
    try:
        return os.listdir(os.fspath(path))
    except OSError:
        # PermissionError, FileNotFoundError and other OSError cases
        # return an empty list so the navigator keeps working
        return []


def is_hidden_windows_file(path: PathString) -> bool:
    """Check whether a file is hidden on Windows.

    On Windows the FILE_ATTRIBUTE_HIDDEN attribute is checked:
    first via ctypes (GetFileAttributesW), falling back to
    os.stat (st_file_attributes) on failure.

    Fallback for non-Windows systems and cases where attributes
    are unavailable: a file whose name starts with a dot is
    considered hidden (POSIX convention).

    Args:
        path: path to the file or directory (str or pathlib.Path).

    Returns:
        True if the file is hidden, False otherwise.
    """
    path_str = str(path) if isinstance(path, Path) else path

    if is_windows_os():
        # Primary method: GetFileAttributesW via ctypes
        try:
            get_attrs = ctypes.windll.kernel32.GetFileAttributesW
            get_attrs.argtypes = [ctypes.c_wchar_p]
            get_attrs.restype = ctypes.c_uint32
            attrs = get_attrs(path_str)
            if attrs != INVALID_FILE_ATTRIBUTES:
                return bool(attrs & FILE_ATTRIBUTE_HIDDEN)
        except (AttributeError, OSError, ValueError):
            pass  # ctypes is unavailable or the call failed

        # Fallback method: attributes via os.stat
        try:
            attrs = os.stat(path_str).st_file_attributes
            return bool(attrs & FILE_ATTRIBUTE_HIDDEN)
        except (OSError, AttributeError):
            return False

    # Fallback for non-Windows systems: name starts with a dot
    trimmed = path_str.rstrip("\\/")
    return ntpath.basename(trimmed).startswith(".")

# =====================================================================
# Stage 2: recursive utilities
# =====================================================================

# Hard recursion limit for every function below (stack safety)
MAX_RECURSION_DEPTH = 256

# File attribute constants (WinAPI values)
FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _strip_extended_prefix(path_str: str) -> str:
    """Return the path without the extended prefix for name checks.

    Extended UNC paths ("\\?\\UNC\\server\\share") are normalized
    to the regular UNC form ("\\\\server\\share").
    """
    if not path_str.startswith(EXTENDED_PATH_PREFIX):
        return path_str
    body = path_str[len(EXTENDED_PATH_PREFIX):]
    if body[:4].upper() == "UNC\\":
        return "\\\\" + body[4:]
    return body


@lru_cache(maxsize=4096)
def _segment_problem(name: str) -> Optional[str]:
    """Describe the Windows naming problem of a segment (memoized).

    Returns None for valid names. Empty segments (drive roots, UNC
    double separators) are treated as valid as well.
    """
    if not name:
        return None
    for char in FORBIDDEN_CHARS:
        if char in name:
            problem = f"forbidden character '{char}'"
            if char == "/":
                problem += " (Windows path separator is '\\')"
            return problem
    return None


def _core_problem(check_str: str) -> Optional[str]:
    """Check the path core: a drive letter or a UNC server/share.

    Drive letters ("C:") are allowed; UNC server and share names
    must not contain forbidden characters.
    """
    core, _rest = ntpath.splitdrive(check_str)
    if not core:
        return None
    if not core.startswith("\\\\"):
        # A drive core is valid only in the "<letter>:" form
        if len(core) == 2 and core[1] == ":" and core[0].isalpha():
            return None
        problem = _segment_problem(core)
        return f"'{core}': {problem}" if problem else None
    for segment in core.split("\\"):
        if not segment:
            continue
        problem = _segment_problem(segment)
        if problem:
            return f"'{segment}': {problem}"
    return None


def validate_windows_path_recursive(
        path: PathString, depth: int = 0) -> Tuple[bool, List[str]]:
    """Recursively validate a Windows path and all its parents.

    Every recursion level checks the name segment added at this
    level for forbidden characters, then the parent directory is
    validated recursively (depth grows by one). The path core
    (drive letter or UNC server/share) is checked once at depth 0.
    Problems are reported from the deepest level up to the root.

    Example: for "C:\\bad\\fl*ag" the levels "fl*ag", "bad" and
    "C:\\" are checked and the two bad names are reported.

    Args:
        path: the path to validate (str or pathlib.Path).
        depth: current recursion depth; keep the default 0 when
            calling the function from outside.

    Returns:
        (True, []) when the path and all its parents are valid;
        (False, problems) with one message per problematic segment.
    """
    if isinstance(path, Path):
        path_str = str(path)
    elif isinstance(path, str):
        path_str = path
    else:
        return False, [f"Invalid path type: {type(path).__name__}"]

    if not path_str:
        return False, ["Path must not be empty"]

    if depth > MAX_RECURSION_DEPTH:
        return False, [f"Maximum recursion depth ({MAX_RECURSION_DEPTH}) "
                       f"exceeded at '{path_str}'"]

    check_str = _strip_extended_prefix(path_str)
    problems: List[str] = []

    if depth == 0:
        problem = _core_problem(check_str)
        if problem:
            problems.append(problem)

    # Only the name added at this level is checked here; parents
    # are covered by the recursive call below
    core, _rest = ntpath.splitdrive(check_str)
    name = check_str[len(core):].rsplit("\\", 1)[-1]
    problem = _segment_problem(name)
    if problem:
        problems.append(f"'{name}': {problem}")

    parent = get_parent_path(path_str)
    if parent and parent != path_str:
        _valid, parent_problems = validate_windows_path_recursive(
            parent, depth + 1)
        problems.extend(parent_problems)

    return (not problems), problems


def _item_flags(info: os.stat_result, name: str) -> Dict[str, bool]:
    """Detect hidden/system/readonly flags of a directory item.

    On Windows the file attribute bits are used; on other systems
    the POSIX conventions are applied (hidden = dot-prefixed name,
    read-only = no write bits in the file mode).
    """
    attrs = getattr(info, "st_file_attributes", 0) or 0
    if is_windows_os():
        return {
            "hidden": bool(attrs & FILE_ATTRIBUTE_HIDDEN),
            "system": bool(attrs & FILE_ATTRIBUTE_SYSTEM),
            "readonly": bool(attrs & FILE_ATTRIBUTE_READONLY),
        }
    return {
        "hidden": name.startswith("."),
        "system": False,
        "readonly": (info.st_mode & 0o222) == 0,
    }


def collect_windows_metadata_recursive(
        path: PathString,
        max_depth: int = 10,
        cancel_event: Optional[threading.Event] = None) -> Dict[str, Any]:
    """Recursively collect Windows file system metadata.

    Walks the tree and builds a nested dictionary with:
    * the directory tree with nesting levels ("children", "depth");
    * hidden/system/readonly statistics at every level
      ("attributes" for direct items, "summary" for the subtree);
    * file type distribution per level and with depth
      ("extensions", "summary" -> "extensions_by_depth").

    Symlinks and junction points are skipped to avoid cycles and
    scanned directories are tracked by their real paths as an extra
    cycle guard. Recursion stops at max_depth (hard-capped by
    MAX_RECURSION_DEPTH); nodes whose children were not scanned are
    marked "truncated": True.

    Args:
        path: directory (or file) to analyze (str or pathlib.Path).
        max_depth: maximum nesting level to scan (0 = root only).
        cancel_event: optional threading.Event; when it is set the
            walk stops and the partial result is marked "cancelled".

    Returns:
        A nested dictionary with the metadata of the path. On an
        access error the dictionary contains an "error" key.
    """
    if isinstance(path, Path):
        path_str = str(path)
    elif isinstance(path, str):
        path_str = path
    else:
        return {"path": str(path),
                "error": f"Invalid path type: {type(path).__name__}"}

    depth_limit = max(0, min(max_depth, MAX_RECURSION_DEPTH))
    visited: Set[str] = set()

    def empty_summary() -> Dict[str, Any]:
        return {"files": 0, "dirs": 0, "size": 0,
                "extensions": {}, "extensions_by_depth": {},
                "attributes": {"hidden": 0, "system": 0, "readonly": 0}}

    def make_node(target: str, depth: int, kind: str) -> Dict[str, Any]:
        trimmed = target.rstrip("\\/")
        return {
            "path": target,
            "name": ntpath.basename(trimmed) or target,
            "type": kind,
            "depth": depth,
            "files": 0,
            "dirs": 0,
            "size": 0,
            "attributes": {"hidden": 0, "system": 0, "readonly": 0},
            "extensions": {},
            "children": [],
            "truncated": False,
            "cancelled": False,
            "cycle": False,
            "skipped_links": 0,
            "summary": empty_summary(),
        }

    def merge_extension_maps(target: Dict[str, Any],
                             source: Dict[str, Any]) -> None:
        for ext, data in source.items():
            slot = target.setdefault(ext, {"count": 0, "size": 0})
            slot["count"] += data["count"]
            slot["size"] += data["size"]

    def merge_summary(node: Dict[str, Any]) -> None:
        """Fill "summary" with subtree totals (children first)."""
        summary = empty_summary()
        summary["files"] = node["files"]
        summary["dirs"] = node["dirs"]
        summary["size"] = node["size"]
        merge_extension_maps(summary["extensions"], node["extensions"])
        summary["extensions_by_depth"] = {
            node["depth"]: {ext: dict(data)
                            for ext, data in node["extensions"].items()}}
        for key in summary["attributes"]:
            summary["attributes"][key] = node["attributes"][key]
        for child in node["children"]:
            child_summary = child["summary"]
            summary["files"] += child_summary["files"]
            summary["dirs"] += child_summary["dirs"]
            summary["size"] += child_summary["size"]
            merge_extension_maps(summary["extensions"],
                                 child_summary["extensions"])
            for key in summary["attributes"]:
                summary["attributes"][key] += (
                    child_summary["attributes"][key])
            for dep, exts in child_summary[
                    "extensions_by_depth"].items():
                slot = summary["extensions_by_depth"].setdefault(dep, {})
                merge_extension_maps(slot, exts)
        node["summary"] = summary

    def walk(target: str, depth: int) -> Dict[str, Any]:
        """Build the metadata node of one path (recursive core)."""
        if cancel_event is not None and cancel_event.is_set():
            node = make_node(target, depth, "directory")
            node["cancelled"] = True
            merge_summary(node)
            return node

        sys_target = target
        if is_windows_os():
            sys_target = resolve_long_paths_recursive(target)

        try:
            info = os.lstat(sys_target)
        except OSError as error:
            node = make_node(target, depth, "error")
            node["error"] = str(error)
            merge_summary(node)
            return node

        is_dir = stat.S_ISDIR(info.st_mode)
        node = make_node(target, depth,
                         "directory" if is_dir else "file")
        flags = _item_flags(info, node["name"])
        for key in flags:
            if flags[key]:
                node["attributes"][key] += 1

        if not is_dir:
            size = info.st_size if info.st_size > 0 else 0
            node["files"] = 1
            node["size"] = size
            ext = os.path.splitext(node["name"])[1].lower()
            node["extensions"][ext] = {"count": 1, "size": size}
            merge_summary(node)
            return node

        # Cycle guard: remember every scanned directory by its
        # real path (links are skipped below as well)
        real = os.path.realpath(target)
        if real in visited:
            node["cycle"] = True
            merge_summary(node)
            return node
        visited.add(real)

        subdirs: List[str] = []
        for name in safe_windows_listdir(sys_target):
            if cancel_event is not None and cancel_event.is_set():
                node["cancelled"] = True
                break
            full = os.path.join(target, name)
            sys_full = full
            if is_windows_os():
                sys_full = resolve_long_paths_recursive(full)
            try:
                child_info = os.lstat(sys_full)
            except OSError:
                continue
            # Skip symlinks and junction points (cycle safety)
            attrs = getattr(child_info, "st_file_attributes", 0) or 0
            if (os.path.islink(sys_full)
                    or attrs & FILE_ATTRIBUTE_REPARSE_POINT):
                node["skipped_links"] += 1
                continue
            child_flags = _item_flags(child_info, name)
            for key in child_flags:
                if child_flags[key]:
                    node["attributes"][key] += 1
            if stat.S_ISDIR(child_info.st_mode):
                node["dirs"] += 1
                subdirs.append(name)
            else:
                size = child_info.st_size if child_info.st_size > 0 else 0
                node["files"] += 1
                node["size"] += size
                ext = os.path.splitext(name)[1].lower()
                slot = node["extensions"].setdefault(
                    ext, {"count": 0, "size": 0})
                slot["count"] += 1
                slot["size"] += size

        # Recursion into subdirectories
        if depth < depth_limit and not node["cancelled"]:
            child_nodes = [
                walk(os.path.join(target, name), depth + 1)
                for name in subdirs]
            node["children"] = sorted(
                child_nodes, key=lambda item: item["name"].lower())
        elif subdirs and not node["cancelled"]:
            node["truncated"] = True

        merge_summary(node)
        return node

    return walk(path_str, 0)


def _resolve_long_paths(path_str: str, prefix: str, depth: int) -> str:
    """Recursive core of resolve_long_paths_recursive (see it)."""
    if depth > MAX_RECURSION_DEPTH:
        return path_str
    if not path_str or (prefix and path_str.startswith(prefix)):
        return path_str

    # Resolve the parent chain first, then rebuild this level
    parent = get_parent_path(path_str)
    if parent and parent != path_str:
        resolved_parent = _resolve_long_paths(parent, prefix, depth + 1)
        tail = ntpath.basename(path_str)
        if not tail:
            rebuilt = resolved_parent
        elif resolved_parent.endswith("\\"):
            rebuilt = resolved_parent + tail
        else:
            rebuilt = resolved_parent + "\\" + tail
    else:
        rebuilt = path_str

    # Apply the extended prefix when the path is too long
    if (prefix and len(rebuilt) > MAX_PATH_LENGTH
            and not rebuilt.startswith(prefix)):
        if rebuilt.startswith("\\\\") and prefix == EXTENDED_PATH_PREFIX:
            return prefix + "UNC\\" + rebuilt[2:]
        return prefix + rebuilt
    return rebuilt


@lru_cache(maxsize=2048)
def _resolve_cached(path_str: str, prefix: str) -> str:
    """Memoized wrapper around _resolve_long_paths."""
    return _resolve_long_paths(path_str, prefix, 0)


def resolve_long_paths_recursive(path: PathString,
                                 prefix: str = "\\\\?\\") -> str:
    """Convert a long Windows path, recursively, with UNC support.

    The parent chain is resolved first (recursively, with a depth
    guard), then the extended prefix is applied when the path is
    longer than MAX_PATH_LENGTH (260):
    * "C:\\very\\long\\..." -> "\\?\\C:\\very\\long\\...";
    * "\\\\server\\share\\..." -> "\\?\\UNC\\server\\share\\...".

    Already extended paths are returned unchanged (idempotency) and
    repeated calls are memoized (LRU cache). The hard limit
    MAX_RECURSION_DEPTH protects against pathological inputs, which
    are converted best-effort.

    Args:
        path: the path to convert (str or pathlib.Path).
        prefix: extended prefix to apply; the standard Windows
            extended prefix is used by default.

    Returns:
        The path with the extended prefix added when needed.

    Raises:
        TypeError: if path is neither str nor Path.
    """
    if isinstance(path, Path):
        path_str = str(path)
    elif isinstance(path, str):
        path_str = path
    else:
        raise TypeError(f"Invalid path type: {type(path).__name__}")
    return _resolve_cached(path_str, prefix)
