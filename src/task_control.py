"""Cooperative cancellation shared by a job and its owning browser thread."""
import threading
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed

_local = threading.local()


class TaskCancelled(Exception):
    pass


class TaskControl:
    def __init__(self, progress=None):
        self.event=threading.Event()
        self.progress=progress

    def check(self):
        if self.event.is_set():
            raise TaskCancelled('任务已取消。')


def current_control():
    return getattr(_local,'control',None)


@contextmanager
def control_scope(control):
    previous=current_control()
    _local.control=control
    try:
        yield
    finally:
        _local.control=previous


def check_cancelled():
    control=current_control()
    if control:
        control.check()


def controlled_sleep(seconds):
    control=current_control()
    if control:
        if control.event.wait(seconds):
            control.check()
    else:
        time.sleep(seconds)


def report_progress(label,current,total):
    control=current_control()
    if control and control.progress:
        control.progress(label,current,total)


def controlled_batch(items,function,max_workers,label,fallback):
    """Finish running requests, cancel pending calls, and preserve result order."""
    control=current_control()
    def run(item):
        with control_scope(control):
            check_cancelled()
            result=function(item)
            check_cancelled()
            return result
    results=[None]*len(items)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures={executor.submit(run,item):i for i,item in enumerate(items)}
        completed=0
        try:
            for future in as_completed(futures):
                check_cancelled()
                i=futures[future]
                try:
                    results[i]=future.result()
                except TaskCancelled:
                    raise
                except Exception:
                    results[i]=fallback(items[i])
                completed+=1
                report_progress(label,completed,len(items))
        except TaskCancelled:
            executor.shutdown(wait=True,cancel_futures=True)
            raise
    return results
