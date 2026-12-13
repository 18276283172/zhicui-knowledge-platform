"""Cache immutable graph bytes by file revision; never rebuild a graph on a GET."""
import hashlib
import threading


class GraphDataCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._signature = None
        self._body = b'{"nodes":[],"edges":[]}'
        self._etag = '"' + hashlib.sha256(self._body).hexdigest() + '"'

    def get(self, path):
        with self._lock:
            try:
                stat = path.stat()
                signature = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                signature = (str(path.resolve()), None, None)
            if signature != self._signature:
                try:
                    body = path.read_bytes()
                except FileNotFoundError:
                    body = b'{"nodes":[],"edges":[]}'
                self._body = body
                self._etag = '"' + hashlib.sha256(body).hexdigest() + '"'
                self._signature = signature
            return self._body, self._etag
