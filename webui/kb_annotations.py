"""Fast, revision-checked favorites and user tags, without touching content indexes."""
import json
import re
import uuid
from datetime import datetime

import yaml
from src.knowledge_base.import_guard import import_guard

MAX_TAGS = 20
MAX_TAG_LENGTH = 30


class AnnotationConflict(ValueError):
    def __init__(self, message, document_id):
        super().__init__(message)
        self.document_id = document_id


def normalize_tags(value, strict=True):
    if not isinstance(value, list):
        if strict:
            raise ValueError('标签必须是列表。')
        value = re.split(r'[,，;；\n]', value) if isinstance(value, str) else []
    result, seen = [], set()
    for item in value:
        valid = isinstance(item, str)
        tag = item.strip() if valid else ''
        valid = valid and bool(tag) and len(tag) <= MAX_TAG_LENGTH and not re.search(r'[\x00-\x1f\x7f,，;；]', tag)
        if not valid:
            if strict:
                raise ValueError('每个标签须为 1–30 个字符，不能包含逗号、分号或控制字符。')
            continue
        key = tag.casefold()
        if key not in seen:
            seen.add(key); result.append(tag)
    if len(result) > MAX_TAGS:
        if strict:
            raise ValueError('每篇笔记最多添加 20 个自定义标签。')
        result = result[:MAX_TAGS]
    return result


def annotation_fields(meta):
    return {'favorite': meta.get('favorite') is True, 'custom_tags': normalize_tags(meta.get('custom_tags', []), strict=False)}


def patch_document(raw, favorite, tags):
    """Change only our two YAML fields, keeping the body and other header fields verbatim."""
    match = re.match(r'\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)', raw, re.S)
    newline = '\r\n' if '\r\n' in raw else '\n'
    header = match.group(1) if match else ''
    if match:
        try:
            values = yaml.safe_load(header)
            tree = yaml.compose(header)
        except yaml.YAMLError as exc:
            raise ValueError('笔记元数据格式不正确，请先修复 frontmatter 后再添加收藏或标签。') from exc
        if values is not None and not isinstance(values, dict):
            raise ValueError('笔记元数据必须为键值格式。')
        if tree:
            if not isinstance(tree, yaml.MappingNode):
                raise ValueError('笔记元数据必须为键值格式。')
            spans = []
            for index, (key, value) in enumerate(tree.value):
                if key.value in ('favorite', 'custom_tags'):
                    end = tree.value[index+1][0].start_mark.index if index+1 < len(tree.value) else len(header)
                    spans.append((key.start_mark.index, end))
            for start, end in reversed(spans):
                header = header[:start] + header[end:]
    header = header.rstrip('\r\n')
    if header:
        header += newline
    header += 'favorite: ' + ('true' if favorite else 'false') + newline + 'custom_tags: ' + json.dumps(tags, ensure_ascii=False)
    try:
        yaml.safe_load(header)
    except yaml.YAMLError as exc:
        raise ValueError('收藏或标签元数据被其他字段引用，请先移除相关 YAML 别名后重试。') from exc
    suffix = raw[match.end():] if match else raw
    return '---' + newline + header + newline + '---' + newline + suffix


def _atomic_write(path, content):
    temporary = path.with_name(path.name + '.organizing-' + uuid.uuid4().hex[:8])
    try:
        with temporary.open('xb') as stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def organize(manager, documents, favorite=None, tags=None, tag_action='keep'):
    if not isinstance(documents, list) or not 1 <= len(documents) <= 100:
        raise ValueError('请选择 1–100 篇笔记。')
    if favorite is not None and not isinstance(favorite, bool):
        raise ValueError('收藏状态必须为 true 或 false。')
    if tag_action not in ('keep', 'add', 'remove', 'replace', 'clear'):
        raise ValueError('无效标签操作。')
    if tag_action in ('add', 'remove', 'replace'):
        tags = normalize_tags(tags)
        if tag_action in ('add', 'remove') and not tags:
            raise ValueError('请至少输入一个标签。')
    elif tags not in (None, []):
        raise ValueError('当前标签操作无需提供标签。')
    if favorite is None and tag_action == 'keep':
        raise ValueError('请选择收藏或标签操作。')
    if not manager.lock.acquire(blocking=False):
        raise RuntimeError('知识库正在更新或采集入库，请稍后整理。')
    try:
        with import_guard(manager.root):
            if not manager.categories.resolve().is_relative_to(manager.root.resolve()) or not manager.root.resolve().is_relative_to(manager.project_root) or not manager.backups.resolve().is_relative_to(manager.project_root):
                raise ValueError('知识库或备份目录不在项目内。')
            planned, seen, results = [], set(), []
            for item in documents:
                if not isinstance(item, dict):
                    raise ValueError('无效笔记选择。')
                try:
                    path = manager._path(item.get('id'))
                    doc = manager._read(path)
                except ValueError as exc:
                    raise AnnotationConflict(str(exc), item.get('id')) from exc
                if path in seen:
                    raise ValueError('选择中有重复笔记。')
                seen.add(path)
                if item.get('revision') != doc['revision']:
                    raise AnnotationConflict('笔记已被修改，请刷新后重新选择。', item.get('id'))
                new_favorite = doc['favorite'] if favorite is None else favorite
                current = doc['custom_tags']
                if tag_action == 'add':
                    new_tags = normalize_tags(current + tags)
                elif tag_action == 'remove':
                    remove = {tag.casefold() for tag in tags}
                    new_tags = [tag for tag in current if tag.casefold() not in remove]
                elif tag_action == 'replace':
                    new_tags = tags
                elif tag_action == 'clear':
                    new_tags = []
                else:
                    new_tags = current
                results.append(path)
                if new_favorite != doc['favorite'] or new_tags != current:
                    original = path.read_bytes()
                    content = patch_document(original.decode('utf-8'), new_favorite, new_tags).encode('utf-8')
                    planned.append((path, original, content))
            if not planned:
                return {'updated':0, 'documents':[manager._read(path) for path in results], 'message':'收藏和标签已经是所选状态，无需修改。'}
            # Lightweight backups contain only changed documents; vectors and images are unaffected.
            backup = manager.backups / ('kb-organize-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
            backup.mkdir(parents=True, exist_ok=False)
            manifest = {'operation':'organize', 'scope':'selected_documents_only', 'status':'prepared',
                'documents':[path.relative_to(manager.categories).as_posix() for path, _, _ in planned]}
            for path, original, _ in planned:
                saved = backup / 'knowledge_base/categories' / path.relative_to(manager.categories)
                saved.parent.mkdir(parents=True, exist_ok=True); saved.write_bytes(original)
            operation = backup / 'operation.json'
            operation.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
            written = []
            try:
                for path, original, content in planned:
                    _atomic_write(path, content); written.append((path, original))
                manifest['status'] = 'completed'
                operation.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
            except Exception as exc:
                try:
                    for path, original in written:
                        _atomic_write(path, original)
                    manifest['status'] = 'rolled_back'
                    operation.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
                except Exception as rollback_error:
                    raise RuntimeError('恢复未完成，请保留备份：' + str(backup)) from rollback_error
                raise RuntimeError('整理未完成，已恢复原笔记：' + str(exc)) from exc
            return {'updated':len(planned), 'documents':[manager._read(path) for path in results],
                'backup':str(backup), 'message':f'已更新 {len(planned)} 篇笔记的收藏或标签。'}
    finally:
        manager.lock.release()
