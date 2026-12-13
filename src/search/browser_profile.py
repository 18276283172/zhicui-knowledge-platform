"""Coordinate exclusive access to the project's persistent Chromium profile."""
import os
import json
from pathlib import Path

BUSY_MESSAGE = "小红书登录浏览器正在使用登录资料。扫码完成后，请在 PyCharm 的 login_xhs 运行窗口按回车，保存并关闭浏览器，再回到网页重新搜索。"
LOCK_PATH = Path(__file__).resolve().parents[2] / "output" / "xhs_browser.lock"


class BrowserProfileLease:
    def __init__(self, path=LOCK_PATH, owner=None):
        self.path = Path(path)
        self.file = None
        self.owner = owner

    def acquire(self):
        if self.file is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise RuntimeError(BUSY_MESSAGE) from exc
        self.file = handle
        if self.owner:
            try:
                self.set_owner(self.owner)
            except Exception:
                self.release()
                raise
        return self

    def set_owner(self, owner):
        if self.file is None:
            raise RuntimeError("浏览器资料尚未取得使用权。")
        self.owner = owner
        path = self.path.with_suffix(".owner.json")
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"owner": owner, "pid": os.getpid()}), encoding="utf-8")
        temporary.replace(path)

    def release(self):
        if self.file is None:
            return
        handle, self.file = self.file, None
        try:
            if self.owner:
                self.path.with_suffix(".owner.json").unlink(missing_ok=True)
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *args):
        self.release()
