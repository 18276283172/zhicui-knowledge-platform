"""Identify notes from complete IDs or legacy Xiaohongshu source URLs."""
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlparse

from src.knowledge_base.frontmatter import decode_frontmatter_value


def note_id(post_id="", url=""):
    value = str(post_id or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        return value.lower()
    try:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme not in ("https", "http") or parsed.hostname not in ("xiaohongshu.com", "www.xiaohongshu.com"):
            return ""
        match = re.fullmatch(r"/(?:explore|discovery/item)/([A-Za-z0-9_-]{1,64})/?", unquote(parsed.path))
        return match.group(1).lower() if match else ""
    except ValueError:
        return ""


@lru_cache(maxsize=4096)
def _read_metadata(path, modified_ns, size):
    # Reading each scalar independently also supports old, imperfect YAML titles.
    text = Path(path).read_text(encoding="utf-8-sig")
    match = re.match(r"\A---\s*\n(.*?)\n---(?:\n|$)", text, re.S)
    meta = {}
    if match:
        for line in match.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip()] = decode_frontmatter_value(value)
    return meta


def existing_notes(kb_root):
    """Read current documents, never infer identity from an eight-character suffix."""
    root = Path(kb_root).resolve()
    categories = root / "categories"
    if not categories.resolve().is_relative_to(root):
        raise ValueError("知识库分类目录不在知识库内。")
    notes = {}
    for path in sorted(categories.rglob("*.md")):
        if path.name.startswith(("_", ".")) or not path.resolve().is_relative_to(categories.resolve()):
            continue
        try:
            stat = path.stat()
            meta = _read_metadata(str(path.resolve()), stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            continue
        identity = note_id(meta.get("post_id"), meta.get("url"))
        if identity and identity not in notes:
            notes[identity] = {"post_id": identity, "title": meta.get("title") or path.stem,
                "category": meta.get("category") or path.parent.name, "url": meta.get("url", ""),
                "path": path.resolve()}
    return notes


def unique_new(items, known, post=lambda item:item):
    """Return new items and skipped IDs without comparing titles or text."""
    fresh, skipped, seen = [], [], set()
    for item in items:
        value = post(item)
        identity = note_id(value.post_id, value.url)
        if not identity:
            raise ValueError("笔记缺少有效的完整 ID，已停止入库，避免覆盖其他文档。")
        if identity in known or identity in seen:
            skipped.append(identity)
        else:
            fresh.append(item)
        seen.add(identity)
    return fresh, skipped
