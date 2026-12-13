import json
import threading
import time
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.models import SearchResult
from src.search.favorites import UNTITLED_NOTE, _favorites_profile_url, favorite_note_url
from webui.favorites_sync import FavoritesInbox, sync_enabled
from webui.pipeline_jobs import PipelineJobs


def note(number):
    note_id = f"{number:024x}"
    return SearchResult(f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token=sample",
                        note_id, f"Note {number}", "Author")


def wait_for_sync(inbox, predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        snapshot = inbox.get()
        if not snapshot["syncing"] and predicate(snapshot):
            return snapshot
        time.sleep(.02)
    pytest.fail("Sync did not finish in time")


def test_sync_persists_review_queue_without_importing_and_only_confirms_selected(tmp_path):
    first, second = note(1), note(2)
    browser = SimpleNamespace(login_active=False, favorites=Mock(return_value=("user", [first, second])))
    jobs = PipelineJobs(threading.Lock(), tmp_path / "jobs.json", browser=browser)
    jobs._run = Mock()
    inbox = FavoritesInbox(tmp_path, browser, jobs)
    try:
        assert not sync_enabled(tmp_path)
        inbox.set_enabled(True)
        snapshot = wait_for_sync(inbox, lambda data: data["total"] == 2)
        assert [row["post_id"] for row in snapshot["items"]] == [first.post_id, second.post_id]
        assert jobs.get() is None
        jobs._run.assert_not_called()
        inbox.sync_now()
        wait_for_sync(inbox, lambda data: data["last_success"] > snapshot["last_success"])
        assert inbox.get()["total"] == 2
        assert sync_enabled(tmp_path)
        inbox.set_enabled(False)
        assert not sync_enabled(tmp_path)
        with pytest.raises(ValueError, match="只能确认"):
            inbox.confirm([note(3).post_id])
        job = jobs.get(inbox.confirm([second.post_id])["id"])
        assert job["source"] == "favorites"
        assert job["selected_ids"] == [second.post_id]
        assert [row["post_id"] for row in job["results"]] == [second.post_id]
        with pytest.raises(RuntimeError, match="正在同步或入库"):
            inbox.confirm([second.post_id])
        jobs.update(job["id"], status="completed", documents=[{"post_id": second.post_id}])
        assert [row["post_id"] for row in inbox.get()["items"]] == [first.post_id]
    finally:
        inbox.close()
        if inbox.thread:
            inbox.thread.join(timeout=3)
    reopened = FavoritesInbox(tmp_path, browser, jobs)
    assert reopened.get()["total"] == 1
    assert not reopened.get()["enabled"]


def test_sync_skips_knowledge_base_duplicates(tmp_path):
    saved, new = note(1), note(2)
    document = tmp_path / "output/knowledge_base/categories/test/saved.md"
    document.parent.mkdir(parents=True)
    document.write_text(f'---\npost_id: "{saved.post_id}"\n---\n正文', encoding="utf-8")
    browser = SimpleNamespace(login_active=False, favorites=lambda _: ("user", [saved, new]))
    jobs = PipelineJobs(threading.Lock(), browser=browser)
    inbox = FavoritesInbox(tmp_path, browser, jobs)
    try:
        inbox.set_enabled(True)
        snapshot = wait_for_sync(inbox, lambda data: data["last_success"] is not None)
        assert [row["post_id"] for row in snapshot["items"]] == [new.post_id]
        assert json.loads(inbox.path.read_text(encoding="utf-8"))["imported"] == [saved.post_id]
    finally:
        inbox.close()
        if inbox.thread:
            inbox.thread.join(timeout=3)


def test_sync_backfills_title_and_does_not_replace_it_with_a_placeholder(tmp_path):
    named = note(1)
    unnamed = SearchResult(named.url, named.post_id, UNTITLED_NOTE, "")
    browser = SimpleNamespace(login_active=False,
                              favorites=Mock(side_effect=[("user", [unnamed]), ("user", [named]), ("user", [unnamed])]))
    jobs = PipelineJobs(threading.Lock(), browser=browser)
    inbox = FavoritesInbox(tmp_path, browser, jobs)
    try:
        inbox.set_enabled(True)
        state = wait_for_sync(inbox, lambda data: data["last_success"] is not None)
        assert state["items"][0]["title"] == UNTITLED_NOTE
        for expected_scan in (2, 3):
            last_success = state["last_success"]
            inbox.sync_now()
            state = wait_for_sync(inbox, lambda data: data["last_success"] > last_success)
            assert browser.favorites.call_count == expected_scan
            assert state["items"][0]["title"] == named.title
            assert state["items"][0]["author_name"] == named.author_name
    finally:
        inbox.close()
        if inbox.thread:
            inbox.thread.join(timeout=3)


def test_favorite_links_are_limited_to_original_xiaohongshu_notes():
    original = note(1)
    assert favorite_note_url(original.url) == (original.post_id, original.url)
    assert favorite_note_url(f"/discovery/item/{original.post_id}") is not None
    profile_link = f"/user/profile/{note(2).post_id}/{original.post_id}?xsec_token=sample"
    assert favorite_note_url(profile_link)[0] == original.post_id
    assert favorite_note_url(original.url.replace("www.xiaohongshu.com", "example.com")) is None
    assert favorite_note_url("https://www.xiaohongshu.com/user/profile/" + original.post_id) is None


def test_profile_route_opens_favorite_notes_and_keeps_existing_link_parameters():
    from urllib.parse import parse_qs, urlsplit

    url = "https://www.xiaohongshu.com/user/profile/" + note(1).post_id
    opened = urlsplit(_favorites_profile_url(url + "?xsec_source=pc_feed&tab=note&subTab=board"))
    assert opened.path == urlsplit(url).path
    assert parse_qs(opened.query) == {"xsec_source": ["pc_feed"], "tab": ["fav"], "subTab": ["note"]}


def test_confirmed_favorite_is_fetched_by_original_link_and_written(tmp_path, monkeypatch):
    from src.knowledge_base.builder import build_knowledge_base
    from src.models import ClassifiedPost, XHSPost

    selected = note(1)
    post = XHSPost(selected.url, selected.post_id, selected.title, "Sample text " * 15, selected.author_name)
    root = tmp_path / "output/knowledge_base"
    browser = Mock()
    browser.scrape_favorites.return_value = [post]
    graph = Mock()
    graph._export_from_files.return_value = {"nodes": [], "edges": []}
    monkeypatch.setattr("webui.pipeline_jobs.PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "fixture-key")
    monkeypatch.setattr("src.classify.formatter.format_posts", lambda posts, **kwargs: posts)
    monkeypatch.setattr("src.classify.classifier.classify_posts", lambda *_args, **_kwargs: [ClassifiedPost(post, "示例")])
    monkeypatch.setattr("src.knowledge_base.builder.build_knowledge_base",
                        lambda posts, **kwargs: build_knowledge_base(posts, root, **kwargs))
    monkeypatch.setattr("src.kb_agent.indexer.build_index", lambda *_args, **_kwargs: {"chunks_added": 1})
    monkeypatch.setattr("src.kb_agent.image_indexer.build_image_index", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr("src.knowledge_base.graph.KnowledgeGraph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr("src.knowledge_base.graph.GRAPH_JSON_PATH", root / "graph_viz.json")
    jobs = PipelineJobs(threading.Lock(), browser=browser)
    job = jobs.import_favorites([asdict(selected)])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = jobs.get(job["id"])
        if job.get("finished_at"):
            break
        time.sleep(.02)
    assert job["status"] == "completed", job["failure"]
    browser.search.assert_not_called()
    browser.scrape.assert_not_called()
    assert browser.scrape_favorites.call_args.args[0] == [selected]
    assert (tmp_path / job["documents"][0]["path"]).is_file()
