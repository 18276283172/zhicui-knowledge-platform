"""Refresh catalogs from every currently stored document."""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from src.knowledge_base.frontmatter import decode_frontmatter_value

def refresh_catalog(root):
    """Include old and new documents without rewriting their contents."""
    groups, keywords, recent = defaultdict(list), Counter(), []
    scores, sentiments = [], Counter()
    for path in (root / "categories").rglob("*.md"):
        if path.name.startswith("_"):
            continue
        text = path.read_text(encoding="utf-8")
        meta = {}
        if text.startswith("---"):
            for line in text[3:text.find("---", 3)].splitlines():
                key, sep, value = line.partition(":")
                if sep:
                    meta[key.strip()] = decode_frontmatter_value(value)
        score = re.search(r"质量评分\*\*: ([0-9.]+)", text)
        scores.append(float(score.group(1)) if score else 0.0)
        sentiment = re.search(r"情感\*\*: (positive|neutral|negative)", text)
        sentiments[sentiment.group(1) if sentiment else "neutral"] += 1
        title = meta.get("title", path.stem)
        groups[path.parent].append((title, path))
        keywords.update(k.strip().strip('"') for k in meta.get("keywords", "").strip("[]").split(",") if k.strip())
        recent.append((path.stat().st_mtime, title, path))
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    categories = {}
    links = []
    for directory, items in sorted(groups.items()):
        label = directory.name
        categories[label] = {"label": label, "count": len(items)}
        (directory / "_index.md").write_text(
            f"# {label}\n\n> 帖子数量: {len(items)}\n> 最后更新: {now}\n\n## 帖子列表\n\n" +
            "\n".join(f"- [{title}]({path.name})" for title, path in items), encoding="utf-8")
        links.append(f"- [{label}]({(directory / '_index.md').relative_to(root).as_posix()}) ({len(items)} 篇)")
    total = sum(len(items) for items in groups.values())
    recent_links = [f"- [{title}]({path.relative_to(root).as_posix()})" for _, title, path in sorted(recent, reverse=True)[:20]]
    (root / "INDEX.md").write_text(
        f"# 小红书知识库 — 总索引\n\n> 最后更新: {now}\n> 帖子总数: {total}\n\n## 按分类浏览\n\n" +
        "\n".join(links) + "\n\n## 按关键词索引\n\n" +
        "\n".join(f"- **{key}** ({count})" for key, count in keywords.most_common(30)) +
        "\n\n## 按时间索引（最近20篇）\n\n" + "\n".join(recent_links), encoding="utf-8")
    (root / "metadata.json").write_text(json.dumps({
        "updated_at": datetime.now().isoformat(), "total_posts": total, "total_files": total,
        "categories": categories, "top_keywords": keywords.most_common(20),
        "quality_stats": {"avg": round(sum(scores) / max(len(scores), 1), 1), "max": max(scores, default=0), "min": min(scores, default=0)},
        "sentiment_stats": {name: sentiments[name] for name in ("positive", "neutral", "negative")},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

