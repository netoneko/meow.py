"""read_file and edit_file for meow.py (MEOW_TOOLS=..+read+edit), and the same for a sandbox: python3 filetools.py NAME < ARGUMENTS.json.

An edit replaces one exact text that is there once, or changes nothing and says why. It proves that a file was changed, not that the
change is right. What keeps the tools inside a folder is the sandbox they run in, not they themselves. Needs only the standard library.
read_file also runs on MicroPython; edit_file needs lstat, chmod and exclusive creation and refuses where they are missing."""
import json
import os
import sys

LINES = 400            # the most lines of one read
CHARS = 4000           # and characters; MEOW_TOOL_MAX_CHARS changes it
LARGEST = 4 * 1024 * 1024   # the largest file that is edited, in bytes
SHOWN = 400            # of the lines that an edit changed


class No(Exception):
    """Why a tool did nothing."""


def _reason(e):
    return {1: "not permitted", 2: "no such file", 13: "permission denied", 20: "a part of the path is no folder", 21: "it is a folder",
            28: "no space left", 30: "the file system is read-only", 40: "too many links"}.get(e.errno, getattr(e, "strerror", None) or str(e))


def _path(path):
    if not isinstance(path, str) or not path or "\0" in path:
        raise No("refused: the path is empty or not valid")


def _regular(st, path):
    kind = st[0] & 0o170000
    if kind != 0o100000:
        what = {0o040000: "a folder", 0o120000: "a symbolic link", 0o010000: "a pipe", 0o140000: "a socket"}.get(kind, "a device")
        raise No(f"refused: {path} is {what}, not a regular file")


def _text(data, path):
    if b"\0" in data:
        raise No(f"refused: {path} is binary")
    try:
        return data.decode("utf-8")
    except (UnicodeError, ValueError):
        raise No(f"refused: {path} is not UTF-8 text")


def read_file(path, offset=None, limit=None):
    """Lines `offset` (from 0) and following, exactly as they are, then a line in brackets that says what was shown."""
    _path(path)
    offset, limit = offset or 0, LINES if limit is None else limit
    if offset < 0 or limit < 1:
        raise No("refused: offset must be 0 or more and limit 1 or more")
    most = int(os.getenv("MEOW_TOOL_MAX_CHARS") or 0) or CHARS
    try:
        _regular(os.stat(path), path)
        shown, size, at, more, cut = [], 0, 0, False, False
        with open(path, "rb") as f:
            while True:
                line = f.readline()
                if not line:
                    break
                if at >= offset:
                    if len(shown) >= min(limit, LINES):
                        more = True
                        break
                    text = _text(line, path)
                    if size + len(text) > most:
                        more = True
                        if not shown:   # one line longer than a whole answer
                            shown, cut, at = [text[:most]], True, at + 1
                            more = bool(f.readline())
                        break
                    shown.append(text)
                    size += len(text)
                at += 1
    except OSError as e:
        raise No(f"failed: {path}: {_reason(e)}")
    if offset and not shown:
        raise No(f"refused: offset {offset} is past the end, {path} has {at} lines")
    body = "".join(shown)
    notes = [f"lines {offset} to {offset + len(shown) - 1}" if shown else "the file is empty"]
    if cut:
        notes.append(f"line {offset} is longer than {most} characters and was cut: the rest of it needs another tool")
    notes.append(f"truncated, next_offset {at}" if more else "end of file")
    if "\r\n" in body:
        notes.append("lines end with \\r\\n")
    if body and not body.endswith("\n"):
        body += "\n"
        if not cut:
            notes.append("no newline at the end")
    return f"{body}[{path}: {'; '.join(notes)}]"


def _places(data, old):
    found, i = [], data.find(old)
    while i >= 0:
        found.append(i)
        i = data.find(old, i + 1)   # from the next byte: texts that overlap are two places
    return found


def _same(a, b):
    return all(getattr(a, k) == getattr(b, k) for k in ("st_ino", "st_dev", "st_mode", "st_size", "st_mtime_ns", "st_uid", "st_gid"))


def _load(path):
    """(state, content) of a regular file that is no link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        _regular(st, path)
        if st.st_size > LARGEST:
            raise No(f"refused: {path} has {st.st_size} bytes, at most {LARGEST} can be edited")
        return st, f.read()


def edit_file(path, old_text, new_text, before_commit=None):
    """`before_commit` is for the tests: it is called when the new file is ready and not yet in place."""
    _path(path)
    if not all(hasattr(os, k) for k in ("lstat", "O_NOFOLLOW", "fchmod", "fchown", "replace", "fsync")):
        raise No("refused: edit_file is not supported on this system")
    if not old_text:
        raise No("refused: old_text is empty")
    if old_text == new_text:
        raise No("unchanged: old_text and new_text are the same")
    try:
        old, new = old_text.encode("utf-8"), new_text.encode("utf-8")
    except UnicodeError:
        raise No("refused: the text is not valid Unicode")
    if b"\0" in new:
        raise No("refused: new_text contains a NUL character")
    temp = None
    try:
        _regular(os.lstat(path), path)
        st, data = _load(path)
        _text(data, path)
        if st.st_nlink > 1:
            raise No(f"refused: {path} has {st.st_nlink} names (hard links)")
        if not st.st_mode & 0o222 or not os.access(path, os.W_OK):
            raise No(f"refused: {path} is read-only")
        at = _places(data, old)
        if not at:
            crlf = b"\r\n" in data and b"\n" in old and b"\r\n" not in old
            raise No(f"absent: old_text is not in {path}, 0 matches" + ("; lines there end with \\r\\n" if crlf else "")
                     + ". Nothing was changed. Read the file and copy the text exactly.")
        if len(at) > 1:
            lines = ", ".join(str(data.count(b"\n", 0, i)) for i in at[:8])
            raise No(f"ambiguous: old_text is in {path} {len(at)} times, at line {lines}{' and more' if len(at) > 8 else ''} (from 0). "
                     "Nothing was changed. Give more of the text around it.")
        i = at[0]
        result = data[:i] + new + data[i + len(old):]
        folder, name = os.path.split(path)
        where = os.path.join(folder, f".{name[:80]}.edit-{os.getpid()}-{os.urandom(4).hex()}")
        fd = os.open(where, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        temp = where
        with os.fdopen(fd, "wb") as f:
            f.write(result)
            f.flush()
            if (os.fstat(fd).st_uid, os.fstat(fd).st_gid) != (st.st_uid, st.st_gid):
                os.fchown(fd, st.st_uid, st.st_gid)
            os.fchmod(fd, st.st_mode & 0o7777)
            os.fsync(fd)
        if before_commit:
            before_commit()
        try:
            now, still = _load(path)
            stale = not _same(now, st) or still != data
        except (OSError, No):
            stale = True
        if stale:
            raise No(f"stale: {path} was changed by something else meanwhile. Nothing was changed. Read it again.")
        os.replace(temp, path)
        temp = None
    except OSError as e:
        raise No(f"failed: {path}: {_reason(e)}. Nothing was changed.")
    finally:
        if temp:
            try:
                os.remove(temp)
            except OSError:
                pass
    first = data.count(b"\n", 0, i)
    a = result.rfind(b"\n", 0, i) + 1
    b = result.find(b"\n", i + len(new))
    back = result[a:len(result) if b < 0 else b].decode("utf-8")
    if len(back) > SHOWN:
        back = f"{back[:SHOWN // 2]}\n[... {len(back) - SHOWN} characters not shown ...]\n{back[-SHOWN // 2:]}"
    return f"edited {path}: 1 match, at line {first} (from 0), {len(data)} -> {len(result)} bytes. It now reads:\n{back}"


def run(name, params):
    """The receipt, as the other tools give it. Exit status 1: nothing was done."""
    try:
        return f"{ {'read_file': read_file, 'edit_file': edit_file}[name](**params)}\nExit status: 0"
    except No as e:
        return f"{e}\nExit status: 1"


SPEC = {
    "read_file": ("Reads a text file exactly as it is. offset is the first line, counted from 0. If the answer says truncated, go on at next_offset.",
                  {"path": {"type": "string"}, "offset": {"type": "integer", "description": "first line, from 0; 0 if left out"},
                   "limit": {"type": "integer", "description": f"how many lines; {LINES} if left out, which is also the most"}}, ["path"], "look"),
    "edit_file": ("Replaces one exact text in an existing file. Nothing is changed if old_text is not there or is there more than once.",
                  {"path": {"type": "string"}, "old_text": {"type": "string", "description": "copied exactly from the file, with enough around it to be there only once"},
                   "new_text": {"type": "string", "description": "what stands there afterwards; empty deletes old_text"}}, ["path", "old_text", "new_text"], "change"),
}


if __name__ == "__main__":
    sys.stdout.write(run(sys.argv[1], json.loads(sys.stdin.read())))
