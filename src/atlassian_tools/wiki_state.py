"""Сохранённые базы слияния для локальной копии Confluence."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import stat
import tempfile
import urllib.parse


ASSET_PATH = re.compile(r"_assets/[^/\\]+/[0-9]+\.[a-z0-9]+")


class StateError(Exception):
    pass


@contextmanager
def lock(root):
    """Разрешает менять копию только одному процессу за раз."""
    location = os.path.normcase(os.path.realpath(root))
    key = hashlib.sha256(os.fsencode(location)).hexdigest()
    path = os.path.join(tempfile.gettempdir(), f"atlassian-wiki-sync-{key}.lock")
    with open(path, "a+b") as file:
        try:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise StateError("локальная копия занята другим процессом wiki-sync") from error
        yield


def _path(root, pid, version):
    return os.path.join(root, ".wiki-sync", "page-" + urllib.parse.quote(str(pid), safe=""),
                        urllib.parse.quote(str(version), safe="") + ".json")


def write(path, content):
    """Записывает файл через временный файл в той же папке."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
        if os.path.isfile(path):
            os.chmod(temporary, stat.S_IMODE(os.stat(path).st_mode))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load(root, pid, version):
    if not version:
        return None
    try:
        with open(_path(root, pid, version), encoding="utf-8") as file:
            state = json.load(file)
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise StateError(f"не удалось прочитать базу слияния страницы {pid}, версия {version}") from error
    if (not isinstance(state, dict) or not isinstance(state.get("markdown"), str)
            or not isinstance(state.get("images"), dict)
            or not all(isinstance(path, str) and ASSET_PATH.fullmatch(path) and path.split("/")[1] not in (".", "..")
                       for path in state["images"].values())):
        raise StateError(f"некорректная база слияния страницы {pid}, версия {version}")
    return state


def save(root, pid, version, markdown, images):
    content = json.dumps({"markdown": markdown, "images": images}, ensure_ascii=False, indent=2, sort_keys=True)
    write(_path(root, pid, version), (content + "\n").encode("utf-8"))


def discard(root, pid, version):
    if version:
        try:
            os.unlink(_path(root, pid, version))
        except FileNotFoundError:
            pass


def rewrite(root, path, transform, pid=None, version=None):
    """Применяет служебное изменение ссылок к документу и его базе."""
    full = os.path.join(root, path)
    with open(full, encoding="utf-8") as file:
        text = file.read()
    updated = transform(text)
    base = load(root, pid, version)
    if base:
        markdown = transform(base["markdown"])
        if markdown != base["markdown"]:
            save(root, pid, version, markdown, base["images"])
    if updated != text:
        write(full, updated.encode("utf-8"))
