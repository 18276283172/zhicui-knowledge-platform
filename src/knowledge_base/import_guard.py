"""Serialize document writers across CLI and web processes."""
import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def import_guard(kb_root):
    root=Path(kb_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock_path=root.parent/('.'+root.name+'-import.lock')
    if lock_path.is_symlink():
        raise ValueError('知识库写入锁不能是符号链接。')
    with lock_path.open('a+b') as stream:
        stream.seek(0,2)
        if stream.tell()==0:
            stream.write(b'0');stream.flush()
        stream.seek(0)
        if os.name=='nt':
            import msvcrt
            # Nonblocking: fail clearly instead of starting a second writer.
            try:msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            except OSError as exc:raise RuntimeError('另一个进程正在保存知识库，请等待完成后重试。') from exc
        else:
            import fcntl
            try:fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError as exc:raise RuntimeError('另一个进程正在保存知识库，请等待完成后重试。') from exc
        try:yield
        finally:
            stream.seek(0)
            if os.name=='nt':msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
