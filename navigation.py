import ctypes
import fnmatch
import os
import stat
import string
from datetime import datetime
from functools import lru_cache
from typing import Any, Dict, FrozenSet, List, Optional, Tuple, Generator

import utils


_LONG_PATH_THRESHOLD = 248
_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT",
                                   0xA0000003)
_MAX_TREE_DEPTH = 900


def _is_link_or_junction(path: str) -> bool:
    """Проверяет, является ли путь символической ссылкой или junction-точкой."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return _read_attributes(info)["link"]


def get_current_drive(path: str = "") -> str:
    """
    Возвращает диск, на котором находится указанный путь.

    Args:
        path: путь, диск которого нужен

    Returns:
        Диск
    """
    source = path or os.getcwd()

    drive = os.path.splitdrive(source)[0]

    if not drive:
        drive = os.environ.get("SystemDrive", "C:")

    if len(drive) == 2 and drive[1] == ":":
        drive = drive.upper()

    return drive


def list_available_drives() -> List[str]:
    """
    Возвращает список доступных дисков Windows.

    Returns:
        Список вида ["C:", "D:"]. Вне Windows - пустой список.
    """
    if not utils.is_windows_os():
        return []

    try:
        bitmask = int(ctypes.windll.kernel32.GetLogicalDrives())
    except (AttributeError, OSError, ValueError):
        bitmask = 0

    drives = [f"{string.ascii_uppercase[i]}:"
              for i in range(26) if bitmask & (1 << i)]
    if not drives:
        drives = [f"{letter}:" for letter in string.ascii_uppercase
                  if os.path.exists(f"{letter}:\\")]
    return drives


def _is_absolute(path: str) -> bool:
    """
    Проверка, является ли путь абсолютным.
    """
    if path.startswith("\\\\"):
        return True
    drive, tail = os.path.splitdrive(path)
    return bool(drive) and tail[:1] in ("\\", "/")


def normalize_path(path: str) -> str:
    """
    Приводит путь к каноническому виду Windows.

    Args:
        path: исходный путь.

    Returns:
        Нормализованный путь. Пустая строка возвращается без изменений.
    """
    if not path:
        return path

    prefix = utils.EXTENDED_PATH_PREFIX
    plain = path
    if path.startswith(prefix):
        body = path[len(prefix):]
        if body[:4].upper() == "UNC\\":
            plain = "\\\\" + body[4:]
        else:
            plain = body

    plain = os.path.normpath(plain)
    drive, tail = os.path.splitdrive(plain)
    if drive and not tail and not drive.startswith("\\\\"):
        plain = drive + "\\"

    if len(plain) < _LONG_PATH_THRESHOLD or not _is_absolute(plain):
        return plain
    if plain.startswith("\\\\"):
        return prefix + "UNC\\" + plain[2:]
    return prefix + plain


def _read_attributes(info: Optional[os.stat_result]) -> Dict[str, bool]:
    """
    Определяет флаги атрибутов элемента по результату os.lstat() (system"
    (системный), "readonly" (только для чтения) и "link"
    (symlink или junction point))

    Args:
        info: результат os.lstat()

    Returns:
        Словарь с флагами "system" (системный), "readonly" (только
        для чтения) и "link" (symlink или junction point). Если
        метаданные недоступны, все флаги равны False.
    """
    flags = {"system": False, "readonly": False, "link": False}
    if info is None:
        return flags

    attrs = getattr(info, "st_file_attributes", None)

    flags["system"] = bool(attrs & stat.FILE_ATTRIBUTE_SYSTEM)
    flags["readonly"] = bool(attrs & stat.FILE_ATTRIBUTE_READONLY)
    is_junction = (
        bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        and getattr(info, "st_reparse_tag", 0) == _REPARSE_TAG_MOUNT_POINT
    )
    flags["link"] = stat.S_ISLNK(info.st_mode) or is_junction
    return flags


# def _build_item(directory: str, name: str) -> Dict[str, Any]:
#     """
#     Собирает словарь с информацией об одном элементе каталога.
#
#     Args:
#         directory: каталог, в котором лежит элемент.
#         name: имя элемента.
#
#     Returns:
#         Словарь в формате, описанном в list_directory().
#     """
#     full_path = normalize_path(os.path.join(directory, name))
#     try:
#         info: Optional[os.stat_result] = os.lstat(full_path)
#     except OSError:
#         info = None
#
#     is_dir = os.path.isdir(full_path)
#     modified = ""
#     size = 0
#     if info is not None:
#         try:
#             modified = datetime.fromtimestamp(info.st_mtime).strftime(
#                 "%Y-%m-%d")
#         except (OSError, OverflowError, ValueError):
#             modified = ""
#         if not is_dir:
#             size = info.st_size
#
#     item: Dict[str, Any] = {
#         "name": name,
#         "type": "dir" if is_dir else "file",
#         "size": size,
#         "modified": modified,
#         "hidden": utils.is_hidden_windows_file(full_path),
#         "path": full_path,
#     }
#     item.update(_read_attributes(info))
#     return item


def _build_item(directory: str, entry: os.DirEntry[str]) -> Dict[str, Any]:
    full_path = normalize_path(entry.path)  # было: os.path.join(directory, name)
    try:
        info: Optional[os.stat_result] = entry.stat(follow_symlinks=False)  # было: os.lstat(full_path)
    except OSError:
        info = None

    is_dir = entry.is_dir()  # было: os.path.isdir(full_path)
    modified = ""
    size = 0
    if info is not None:
        try:
            modified = datetime.fromtimestamp(info.st_mtime).strftime(
                "%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            modified = ""
        if not is_dir:
            size = info.st_size

    item: Dict[str, Any] = {
        "name": entry.name,  # было: name
        "type": "dir" if is_dir else "file",
        "size": size,
        "modified": modified,
        "hidden": utils.is_hidden_windows_file(full_path),
        "path": full_path,
    }
    item.update(_read_attributes(info))
    return item


# def list_directory(path: str) -> Tuple[bool, List[Dict[str, Any]]]:
#     """
#     Возвращает содержимое каталога Windows.
#
#     Args:
#         path: путь к каталогу. Длинные пути поддерживаются.
#
#     Returns:
#         (True, список_элементов) при успехе, (False, []) если путь
#         некорректен, не является каталогом или нет доступа.
#     """
#     target = normalize_path(path)
#     valid, message = utils.validate_windows_path(target)
#     if not valid or not os.path.isdir(target):
#         return False, []
#
#     names = utils.safe_windows_listdir(target)
#     if not names:
#         return False, []
#
#     items = [_build_item(target, name) for name in names]
#     items.sort(key=lambda item: (item["type"] != "dir",
#                                  item["name"].casefold()))
#     return True, items


def list_directory(path: str) -> Tuple[bool, List[Dict[str, Any]]]:
    target = normalize_path(path)
    valid, message = utils.validate_windows_path(target)
    if not valid or not os.path.isdir(target):
        return False, []

    try:  # вместо names = utils.safe_windows_listdir(target)
        with os.scandir(target) as it:
            items = [_build_item(target, entry) for entry in it]
    except OSError:
        return False, []

    if not items:
        return False, []

    items.sort(key=lambda item: (item["type"] != "dir",
                                 item["name"].casefold()))
    return True, items



def _is_root(path: str) -> bool:
    """Проверяет, что путь - корень диска или сетевой папки."""
    drive, tail = os.path.splitdrive(normalize_path(path))
    return bool(drive) and tail in ("", "\\", "/")


def format_directory_output(items: List[Dict[str, Any]],
                            current_path: str = "") -> None:
    """
    Печатает содержимое каталога в виде таблицы.

    Колонка «HS»: H - скрытый элемент, S - системный, "-" - флаг
    не установлен.

    Args:
        items: данные, полученные от list_directory().
        current_path: текущий каталог.
    """
    if current_path and _is_root(current_path):
        print("Доступные диски:", "  ".join(list_available_drives()))

    print(f"{'Изменён':<11}{'Тип':<7}{'Размер':>10}  {'HS':<2}  Имя")
    for item in items:
        is_dir = item["type"] == "dir"
        kind = "<DIR>" if is_dir else ""
        size = "" if is_dir else utils.format_size(item["size"])
        flags = ("H" if item["hidden"] else "-") + \
                ("S" if item.get("system") else "-")
        print(f"{item['modified'] or '-':<11}{kind:<7}{size:>10}  "
              f"{flags}  {item['name']}")

    if not items:
        print("(каталог пуст)")
    dirs = sum(1 for i in items if i["type"] == "dir")
    print(f"Папок: {dirs}, файлов: {len(items) - dirs}")


def move_up(current_path: str) -> str:
    """
    Возвращает родительский каталог для указанного пути.

    Args:
        current_path: текущий путь.

    Returns:
        Путь к родительскому каталогу.
    """
    current = normalize_path(current_path)
    parent = normalize_path(utils.get_parent_path(current))

    if not parent or parent == current:
        return current

    valid, _ = utils.validate_windows_path(parent)
    if not valid:
        return current

    try:
        os.listdir(parent)
    except OSError:
        return current
    return parent


def move_down(current_path: str, target_dir: str) -> Tuple[bool, str]:
    """
    Переходит в указанный подкаталог (или по абсолютному пути).

    Args:
        current_path: текущий каталог.
        target_dir: имя подкаталога или абсолютный путь.

    Returns:
        (True, новый_путь) при успехе, (False, current_path) если
        каталог не найден, это файл или путь некорректен.
    """
    target = target_dir.strip().strip('"').strip()
    current = normalize_path(current_path)

    if _is_absolute(target):
        new_path = normalize_path(target)
    else:
        wanted = os.path.normcase(target)
        real_name = None
        for name in utils.safe_windows_listdir(current):
            if os.path.normcase(name) == wanted:
                real_name = name
                break
        if real_name is None:
            return False, current_path
        new_path = normalize_path(os.path.join(current, real_name))

    valid, _ = utils.validate_windows_path(new_path)
    if not valid or not os.path.isdir(new_path):
        return False, current_path
    try:
        with os.scandir(new_path):
            pass
    except OSError:
        return False, current_path
    return True, new_path


def get_windows_special_folders() -> Dict[str, str]:
    """
    Возвращает пути к специальным папкам Windows.

    Returns:
        Словарь «название -> путь». Возможные ключи: "Home",
        "AppData", "Temp", "Windows", "Program Files",
        "Program Files (x86)", "ProgramData", "Desktop", "Documents",
        "Downloads", "System32".
    """
    env = os.environ
    home = env.get("USERPROFILE", "")
    system_root = env.get("SystemRoot", "")

    candidates = {
        "Home": home,
        "AppData": env.get("APPDATA", ""),
        "Temp": env.get("TEMP", ""),
        "Windows": system_root,
        "Program Files": env.get("ProgramFiles", ""),
        "Program Files (x86)": env.get("ProgramFiles(x86)", ""),
        "ProgramData": env.get("ProgramData", ""),
    }
    if home:
        for name in ("Desktop", "Documents", "Downloads"):
            candidates[name] = os.path.join(home, name)
    if system_root:
        candidates["System32"] = os.path.join(system_root, "System32")

    return {name: path for name, path in candidates.items()
            if path and os.path.isdir(path)}


@lru_cache(maxsize=None)
def _system_directories() -> FrozenSet[str]:
    folders = get_windows_special_folders()
    names = ("Windows", "Program Files", "Program Files (x86)",
             "ProgramData")
    return frozenset(os.path.normcase(normalize_path(folders[name]))
                     for name in names if name in folders)


def build_windows_tree_recursive(path: utils.PathString, depth: int = 0, max_depth: int = 5) -> Dict[str, Any]:
    """
    Рекурсивное построение дерева каталогов Windows с визуализацией
    """
    # TODO: Рекурсивно строить дерево в формате:
    # {
    #   "name": "Folder",
    #   "type": "directory",
    #   "children": [
    #       {"name": "file.txt", "type": "file"},
    #       {"name": "Subfolder", "type": "directory", "children": [...]}
    #   ]
    # }
    # Учитывать max_depth для ограничения рекурсии
    # Пропускать системные каталоги Windows для безопасности
    path = normalize_path(os.fspath(path))
    max_depth = min(max_depth, _MAX_TREE_DEPTH) if max_depth > 0 else _MAX_TREE_DEPTH
    if depth == 0:
        valid, _ = utils.validate_windows_path(path)
        if not valid or not os.path.isdir(path) or _is_link_or_junction(path):
            return {}

    name = os.path.basename(path) or path
    node: Dict[str, Any] = {"name": name, "type": "directory",
                            "children": []}

    if depth >= max_depth:
        return node

    ok, items = list_directory(path)
    if not ok:
        return node

    system_dirs = _system_directories()
    for item in items:
        if item["type"] == "dir" and (
                item["system"]
                or os.path.normcase(item["path"]) in system_dirs):
            continue

        if item["type"] != "dir":
            node["children"].append({"name": item["name"],
                                     "type": "file"})
        elif item["link"]:
            node["children"].append({"name": item["name"],
                                     "type": "directory",
                                     "children": [], "link": True})
        else:
            node["children"].append(
                build_windows_tree_recursive(item["path"], depth + 1,
                                             max_depth))
    return node


def _walk_directories(path: str, history: List[str], depth: int = 0
                      ) -> Generator[str, None, None]:
    ok, items = list_directory(path)
    if not ok:
        return

    history.append(path)
    yield path

    if depth >= _MAX_TREE_DEPTH:
        return

    for item in items:
        if item["type"] == "dir" and not item["link"]:
            yield from _walk_directories(item["path"], history, depth + 1)


def recursive_path_explorer(start_path: utils.PathString,
                            history: Optional[List[str]] = None
                            ) -> Generator[Tuple[str, List[str]],
                                           Optional[str], None]:
    if history is None:
        history = []

    walker = _walk_directories(normalize_path(os.fspath(start_path)),
                               history)
    cursor = len(history) - 1
    command: Optional[str] = None

    while True:
        if command == "back":
            cursor = max(cursor - 1, 0)
        elif command is None or command == "forward":
            if cursor + 1 >= len(history):
                try:
                    next(walker)
                except StopIteration:
                    return
            cursor += 1
        command = yield history[cursor], list(history)


def _entry_type(item: Dict[str, Any]) -> str:
    if item["system"]:
        return "SYSTEM"
    if item["hidden"]:
        return "HIDDEN"
    return "DIR" if item["type"] == "dir" else "FILE"


def analyze_windows_structure_recursive(path: str, pattern: str = "*", level: int = 0) -> List[Tuple[int, str, str]]:
    """
    Рекурсивный анализ структуры каталогов с поиском по шаблонам
    """
    # TODO: Рекурсивно анализировать структуру и возвращать:
    # [(уровень, тип, путь), ...]
    # 1. Определять тип элемента (файл, папка, системный, скрытый)
    # 2. Использовать pattern для фильтрации (например, "*.exe")
    # 3. Учитывать уровень вложенности для форматирования вывода
    # 4. Рекурсивно обрабатывать подкаталоги с увеличением level
    # Пример вывода: [(0, 'DIR', 'C:\Windows'), (1, 'FILE', 'C:\Windows\notepad.exe')]
    if level >= _MAX_TREE_DEPTH:
        return []

    path = normalize_path(os.fspath(path))
    ok, items = list_directory(path)
    if not ok:
        return []

    result: List[Tuple[int, str, str]] = []
    if level == 0:
        result.append((0, "DIR", path))

    for item in items:
        if fnmatch.fnmatch(item["name"], pattern):
            result.append((level + 1, _entry_type(item), item["path"]))
        if item["type"] == "dir" and not item["link"]:
            result += analyze_windows_structure_recursive(
                item["path"], pattern, level + 1)
    return result
