"""Resolve an answer excerpt against a current KB document without guessing stale locations."""
import hashlib
from pathlib import Path
from webui.kb_annotations import AnnotationConflict
from src.knowledge_base.note_identity import existing_notes, note_id
from src.kb_agent.evidence import parse_document


def resolve_source(manager, source):
    if not isinstance(source,dict):
        raise ValueError('无效来源。')
    excerpt = source.get('excerpt')
    if not isinstance(excerpt,str) or not excerpt or len(excerpt)>2000:
        raise ValueError('无效引用片段。')
    start, end = source.get('start_line'), source.get('end_line')
    if type(start) is not int or type(end) is not int or start<1 or end<start:
        raise ValueError('无效引用位置。')
    if not manager.lock.acquire(blocking=False):
        raise RuntimeError('知识库正在更新或采集入库，请稍后查看来源。')
    try:
        if not manager.categories.resolve().is_relative_to(manager.root.resolve()) or not manager.root.resolve().is_relative_to(manager.project_root):
            raise ValueError('知识库目录不在项目内。')
        original_id=source.get('document_id')
        # Validate the original id even when trying to recover a moved document.
        if not isinstance(original_id,str) or not original_id or Path(original_id).is_absolute() or any(part in ('.','..') or part.startswith('.') for part in original_id.replace('\\','/').split('/')):
            raise ValueError('无效来源笔记路径。')
        candidate=(manager.categories/original_id).resolve()
        if not candidate.is_relative_to(manager.categories.resolve()) or candidate.suffix.lower()!='.md' or candidate.name.startswith('_'):
            raise ValueError('无效来源笔记路径。')
        moved=False
        identity=note_id(source.get('post_id'))
        same_note=True
        if candidate.is_file() and identity:
            meta,_=parse_document(candidate.read_text(encoding='utf-8'))
            same_note=note_id(meta.get('post_id'),meta.get('url'))==identity
        if not candidate.is_file() or not same_note:
            previous=existing_notes(manager.root).get(identity) if identity else None
            if previous:
                candidate=manager._path(previous['path'].relative_to(manager.categories.resolve()).as_posix());moved=True
            else:
                raise AnnotationConflict('来源笔记已删除或移动，无法打开当前文档；原引用片段仍可核对。',original_id)
        doc=manager._read(candidate,content=True)
        body=doc['body'];current_hash=hashlib.sha256(body.encode('utf-8')).hexdigest()
        changed=doc['revision']!=source.get('revision')
        same_body=current_hash==source.get('body_revision')
        located=False
        lines=body.splitlines()
        if same_body and end<=len(lines) and excerpt in '\n'.join(lines[start-1:end]):
            located=True
        else:
            positions=[];position=body.find(excerpt)
            while position>=0 and len(positions)<2:
                positions.append(position);position=body.find(excerpt,position+1)
            if len(positions)==1:
                start=body.count('\n',0,positions[0])+1;end=start+excerpt.count('\n');located=True
        if not located:
            message='当前正文已变化，无法可靠定位原引用。下方显示当前笔记，请与上方原引用片段核对。'
        elif changed and not same_body:
            message='笔记正文已更新，已重新找到相同引用片段。'
        elif moved or changed:
            message='笔记信息或分类已更新，引用正文仍可定位。'
        else:
            message='已定位回答使用的原文片段。'
        return {'document':doc,'located':located,'changed':changed,'moved':moved,'message':message,
            'location':{'start_line':start,'end_line':end} if located else None}
    finally:
        manager.lock.release()
