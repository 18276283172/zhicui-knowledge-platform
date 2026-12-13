"""Persist a personal review inbox and poll favorites without starting imports."""
import json
import threading
import time
from dataclasses import asdict
from pathlib import Path

from src.knowledge_base.note_identity import existing_notes
from src.logger import get_logger
from src.search.favorites import FavoritesUnavailable, UNTITLED_NOTE

STATE_PATH = Path("output/xhs_favorites.json")
SYNC_INTERVAL = 300
ERROR_INTERVAL = 900
BUSY_INTERVAL = 20
PAGE_SIZE = 20
MAX_BATCH = 10
ACTIVE_JOB_STATES = {"queued", "running", "cancelling"}
log = get_logger(__name__)


def sync_enabled(root):
    path = Path(root) / STATE_PATH
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("enabled") is True
    except (OSError, ValueError, AttributeError):
        return False


class FavoritesInbox:
    def __init__(self, root, browser, jobs):
        self.root = Path(root)
        self.path = self.root / STATE_PATH
        self.browser = browser
        self.jobs = jobs
        self.condition = threading.Condition()
        self.thread = None
        self.closed = False
        self.syncing = False
        self.generation = 0
        self.next_sync = 0
        self.state = {"enabled": False, "last_success": None, "error": "", "notes": {}, "imported": []}
        if self.path.is_file():
            self.state.update(json.loads(self.path.read_text(encoding="utf-8")))

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)

    def resume(self):
        with self.condition:
            if self.state["enabled"] and self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name="xhs-favorites-sync")
                self.thread.start()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("请选择开启或暂停自动同步。")
        with self.condition:
            if self.state["enabled"] != enabled:
                self.generation += 1
                self.state.update(enabled=enabled, error="")
                self.next_sync = 0
                self._save()
                self.condition.notify_all()
        self.resume()
        return self.get()

    def sync_now(self):
        with self.condition:
            if not self.state["enabled"]:
                raise ValueError("请先开启自动同步。")
            if not self.syncing:
                self.next_sync = 0
                self.condition.notify_all()
        self.resume()
        return self.get()

    def _run(self):
        while True:
            with self.condition:
                while not self.closed:
                    if not self.state["enabled"]:
                        self.condition.wait()
                    elif self.next_sync > time.monotonic():
                        self.condition.wait(self.next_sync - time.monotonic())
                    else:
                        break
                if self.closed:
                    return
                if self.jobs.active_id or self.browser.login_active or not self.jobs.browser_lock.acquire(blocking=False):
                    self.next_sync = time.monotonic() + BUSY_INTERVAL
                    continue
                self.syncing = True
                generation = self.generation
                known_ids = set(self.state["notes"]) | set(self.state["imported"])
            delay = ERROR_INTERVAL
            error = ""
            try:
                try:
                    _, results = self.browser.favorites(known_ids)
                finally:
                    self.jobs.browser_lock.release()
                inventory = existing_notes(self.root / "output/knowledge_base")
                delay = SYNC_INTERVAL
            except FavoritesUnavailable as exc:
                error = str(exc)
            except Exception as exc:
                log.warning("Favorites sync failed: %s", type(exc).__name__)
                error = "收藏同步失败，请检查小红书连接和网络后重试。"
            with self.condition:
                self.syncing = False
                if self.closed or generation != self.generation:
                    continue
                self.next_sync = time.monotonic() + delay
                self.state["error"] = error
                if not error:
                    notes = self.state["notes"]
                    imported = set(self.state["imported"])
                    imported.update(note_id for note_id in notes if note_id in inventory)
                    for result in reversed(results):
                        note_id = result.post_id
                        if note_id in inventory:
                            imported.add(note_id)
                        elif note_id not in imported:
                            entry = asdict(result)
                            previous = notes.get(note_id, {})
                            if entry["title"] in ("", UNTITLED_NOTE):
                                entry["title"] = previous.get("title") or UNTITLED_NOTE
                            if not entry["author_name"]:
                                entry["author_name"] = previous.get("author_name", "")
                            notes[note_id] = entry
                    self._mark_imported(imported)
                    self.state["last_success"] = time.time()
                try:
                    self._save()
                except OSError:
                    self.state["error"] = "无法保存收藏同步记录，请检查项目输出目录。"

    def _mark_imported(self, imported):
        self.state["imported"] = sorted(imported)
        for note_id in imported:
            self.state["notes"].pop(note_id, None)

    def _job(self):
        job = self.jobs.latest_favorites_job()
        if not job:
            return None
        saved = {item["post_id"] for key in ("documents", "skipped_documents") for item in job.get(key, [])}
        notes = self.state["notes"]
        if saved.intersection(notes):
            self._mark_imported(saved | set(self.state["imported"]))
            self._save()
        return {"id": job["id"], "status": job["status"], "failure": job["failure"],
                "saved": len(saved), "count": len(job["selected_ids"])}

    def get(self, page=1):
        with self.condition:
            job = self._job()
            notes = self.state["notes"]
            pages = max(1, (len(notes) + PAGE_SIZE - 1) // PAGE_SIZE)
            page = max(1, min(int(page), pages))
            visible = list(reversed(notes.values()))[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
            return {"enabled": self.state["enabled"], "syncing": self.syncing,
                    "last_success": self.state["last_success"], "sync_error": self.state["error"],
                    "items": [{key: item[key] for key in ("post_id", "title", "author_name", "url")} for item in visible],
                    "total": len(notes), "page": page, "pages": pages, "job": job,
                    "interval_seconds": SYNC_INTERVAL, "max_batch": MAX_BATCH}

    def confirm(self, selected_ids):
        if not isinstance(selected_ids, list) or not 1 <= len(selected_ids) <= MAX_BATCH:
            raise ValueError(f"每次请选择 1 到 {MAX_BATCH} 篇收藏笔记。")
        with self.condition:
            job = self._job()
            if self.syncing or (job and job["status"] in ACTIVE_JOB_STATES):
                raise RuntimeError("收藏正在同步或入库，请稍后确认。")
            notes = self.state["notes"]
            if any(not isinstance(note_id, str) or note_id not in notes for note_id in selected_ids):
                raise ValueError("只能确认当前待入库的收藏。请刷新列表后重试。")
            chosen = [notes[note_id] for note_id in dict.fromkeys(selected_ids)]
            job = self.jobs.import_favorites(chosen)
            return {"id": job["id"], "status": job["status"]}
