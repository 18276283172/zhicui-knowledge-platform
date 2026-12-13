"""Read-only note comparison and portable exports from selected revisions."""
import csv
import hashlib
import io
import json
import posixpath
import re
import zipfile
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import unquote, urlsplit

from src.knowledge_base.note_identity import note_id
from webui.kb_manager import split_document, meta_string
from webui.kb_annotations import annotation_fields

MAX_EXPORT_BYTES = 64 * 1024 * 1024
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024


class SelectionConflict(ValueError):
    def __init__(self, message, document_id):
        super().__init__(message)
        self.document_id = document_id


def _snapshot(manager, selected, minimum, maximum):
    if not isinstance(selected, list) or not minimum <= len(selected) <= maximum:
        raise ValueError(f"请选择 {minimum}–{maximum} 篇笔记。")
    seen, documents, total = set(), [], 0
    for selection in selected:
        if not isinstance(selection, dict):
            raise ValueError("无效笔记选择。")
        try:
            path = manager._path(selection.get('id'))
        except ValueError as exc:
            raise SelectionConflict(str(exc), selection.get('id')) from exc
        if path in seen:
            raise ValueError("选择中有重复笔记，请重新选择。")
        seen.add(path)
        if path.stat().st_size > MAX_DOCUMENT_BYTES:
            raise ValueError("所选笔记过大，请减少选择后重试。")
        raw = path.read_text(encoding='utf-8')
        total += len(raw.encode('utf-8'))
        if total > MAX_DOCUMENT_BYTES:
            raise ValueError("所选正文合计超过 20 MB，请分批导出。")
        revision = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        if selection.get('revision') != revision:
            raise SelectionConflict("笔记已被修改，请刷新知识库并重新勾选后再对比或导出。", selection['id'])
        meta, body, _ = split_document(raw)
        meta = json.loads(json.dumps(meta, ensure_ascii=False, default=str))
        summary = re.search(r'^## 摘要\s*\n(.*?)(?=^## |\Z)', body, re.M | re.S)
        documents.append({'id':path.relative_to(manager.categories).as_posix(), 'revision':revision,
            'title':meta_string(meta.get('title')) or path.stem, 'category':meta_string(meta.get('category')) or path.parent.name,
            'author':meta_string(meta.get('author')), 'url':meta_string(meta.get('url')),
            'post_id':note_id(meta.get('post_id'), meta.get('url')),
            'summary':summary.group(1).strip() if summary else '', 'body':body, 'markdown':raw,
            'keywords':meta.get('keywords', []), 'tags':meta.get('tags', []),
            'metadata':json.loads(json.dumps(meta, ensure_ascii=False, default=str)),
            'updated_at':datetime.fromtimestamp(path.stat().st_mtime).isoformat(), **annotation_fields(meta)})
    return documents


def compare_notes(manager, selected):
    if not manager.lock.acquire(blocking=False):
        raise RuntimeError("知识库正在更新或采集入库，请稍后对比。")
    try:
        documents = _snapshot(manager, selected, 2, 4)
    finally:
        manager.lock.release()
    # Work only on the captured revisions after releasing the KB lock.
    all_lines = [doc['body'].splitlines() for doc in documents]
    if any(len(doc['body']) > 200_000 or len(lines) > 5000 for doc, lines in zip(documents, all_lines)):
        raise ValueError("对比支持每篇 20 万字符、5000 行以内的笔记；长文可先导出全文。")
    marks = [set() for _ in documents]
    documents[0]['difference'] = None
    for index, lines in enumerate(all_lines[1:], 1):
        matcher = SequenceMatcher(None, all_lines[0], lines, autojunk=True)
        added, removed = 0, 0
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == 'equal':
                continue
            marks[0].update(range(i1, i2)); marks[index].update(range(j1, j2))
            added += j2-j1; removed += i2-i1
        documents[index]['difference'] = {'added_lines':added, 'removed_lines':removed,
            'line_match_percent':round(matcher.ratio()*100, 1)}
    for doc, lines, changed in zip(documents, all_lines, marks):
        doc['lines'] = [{'number':i+1, 'text':line, 'changed':i in changed} for i, line in enumerate(lines)]
    return {'documents':documents, 'baseline_id':documents[0]['id']}


def _csv_safe(value):
    value = meta_string(value)
    if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')):
        return "'" + value
    return value


def _image_path(manager, source, reference):
    try:
        parsed = urlsplit(reference.strip().strip('<>'))
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    value = unquote(parsed.path)
    if value.startswith('/images/'):
        candidate = manager.root / 'images' / value[len('/images/'):]
    elif Path(value).is_absolute():
        return None
    else:
        candidate = source.parent / value
    images = (manager.root / 'images').resolve()
    if not images.is_relative_to(manager.root.resolve()):
        return None
    resolved = candidate.resolve()
    return resolved if resolved.is_relative_to(images) and resolved.is_file() else None


def _markdown_zip(manager, documents, include_images):
    archive, images, missing = io.BytesIO(), {}, []
    total = sum(len(doc['markdown'].encode('utf-8')) for doc in documents)
    notes = []
    for doc in documents:
        name = 'categories/' + doc['id']
        source = manager.categories / doc['id']
        def replace_image(match):
            nonlocal total
            original = match.group(2)
            parts = re.fullmatch(r'(.*?)(\s+["\x27].*["\x27])?', original)
            reference, title = (parts.group(1), parts.group(2) or '') if parts else (original, '')
            path = _image_path(manager, source, reference)
            if path is None:
                try:
                    remote = urlsplit(reference).scheme in ('https', 'http') or reference.startswith('//')
                except ValueError:
                    remote = False
                if not remote:
                    missing.append({'document':doc['title'], 'reference':reference})
                return match.group(0)
            target = 'images/' + path.relative_to((manager.root/'images').resolve()).as_posix()
            if include_images and target not in images:
                size = path.stat().st_size
                if total + size > MAX_EXPORT_BYTES:
                    raise ValueError("正文和本地图片超过 64 MB，请减少笔记或取消包含图片后再导出。")
                content = path.read_bytes(); total += len(content)
                if total > MAX_EXPORT_BYTES:
                    raise ValueError("导出内容超过 64 MB，请分批导出。")
                images[target] = content
            relative = posixpath.relpath(target, posixpath.dirname(name))
            return '![' + match.group(1) + '](' + relative + title + ')'
        markdown = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', replace_image, doc['markdown'])
        notes.append((name, markdown))
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as zipped:
        for name, markdown in notes:
            zipped.writestr(name, markdown.encode('utf-8'))
        for name, content in images.items():
            zipped.writestr(name, content)
        index = '# 知识库导出\n\n' + '\n'.join('- ['+doc['title'].replace('\n', ' ').replace('[', '\\[').replace(']', '\\]')+'](categories/'+doc['id'].replace(' ', '%20')+')' for doc in documents)
        zipped.writestr('INDEX.md', index.encode('utf-8'))
        info = f'# 导出说明\n\n笔记：{len(documents)} 篇\n\n本地图片：{len(images)} 张\n\n保留原文档元数据和 Markdown 正文；解压后从 INDEX.md 查看。\n'
        if not include_images:
            info += '\n此次未包含本地图片。图片链接保留，本地图片需要另外复制到 images 目录。\n'
        if missing:
            info += '\n## 无法找到的本地图片\n\n' + '\n'.join('- '+item['document']+'：'+item['reference'] for item in missing)
        zipped.writestr('README.md', info.encode('utf-8'))
    return archive.getvalue(), len(images), len(missing)


def export_notes(manager, selected, format='markdown', include_images=True):
    if format not in ('markdown', 'json', 'csv') or not isinstance(include_images, bool):
        raise ValueError("请选择 Markdown、JSON 或 CSV 导出格式。")
    if not manager.lock.acquire(blocking=False):
        raise RuntimeError("知识库正在更新或采集入库，请稍后导出。")
    try:
        documents = _snapshot(manager, selected, 1, 100)
        images = missing = 0
        if format == 'markdown':
            data, images, missing = _markdown_zip(manager, documents, include_images)
            extension, mime = 'zip', 'application/zip'
        elif format == 'json':
            data = json.dumps({'schema_version':1, 'exported_at':datetime.now().isoformat(), 'documents':documents}, ensure_ascii=False, indent=2).encode('utf-8')
            extension, mime = 'json', 'application/json; charset=utf-8'
        else:
            stream = io.StringIO(newline='')
            writer = csv.writer(stream)
            fields = ('title','category','author','post_id','keywords','tags','summary','body','url','updated_at','favorite','custom_tags')
            writer.writerow(('标题','分类','作者','笔记ID','关键词','标签','摘要','正文','原文链接','更新时间','收藏','自定义标签'))
            for doc in documents:
                writer.writerow([_csv_safe(('是' if doc[field] else '否') if field=='favorite' else doc[field]) for field in fields])
            data = stream.getvalue().encode('utf-8-sig')
            extension, mime = 'csv', 'text/csv; charset=utf-8'
        if len(data)>MAX_EXPORT_BYTES:
            raise ValueError("导出文件超过 64 MB，请分批导出。")
    finally:
        manager.lock.release()
    return {'data':data, 'mime':mime, 'filename':'知识库-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.'+extension,
            'documents':len(documents), 'images':images, 'missing_images':missing}
