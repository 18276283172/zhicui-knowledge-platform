"""Bounded, locatable excerpts used verbatim as the QA model's evidence."""
import hashlib
import re
from pathlib import Path

import yaml
from src.knowledge_base.note_identity import note_id


def parse_document(raw):
    match = re.match(r'\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)', raw, re.S)
    meta = {}
    if match:
        try:
            value = yaml.safe_load(match.group(1))
            meta = value if isinstance(value, dict) else {}
        except yaml.YAMLError:
            pass
    return meta, raw[match.end():].strip() if match else raw.strip()


def _terms(query):
    terms = re.findall(r'[A-Za-z0-9_]{2,}', query.casefold())
    for word in re.findall(r'[\u3400-\u9fff]+', query):
        terms.extend(word[index:index+2] for index in range(len(word)-1))
    return list(dict.fromkeys(terms))[:100]


def _compact(text):
    return re.sub(r'\s+', '', text).casefold()


def _passages(body, query, retrieved, local=False):
    terms = _terms(query)
    retrieved = _compact(retrieved)
    candidates = []
    section = '正文'
    for match in re.finditer(r'\S(?:.*?\S)?(?=\n[ \t]*\n|\Z)', body, re.S):
        text = match.group()
        heading = re.match(r'^(#{1,6})\s+([^\n]+)', text)
        if heading:
            section = heading.group(2).strip()
        if re.fullmatch(r'#{1,6}\s+[^\n]+', text) or re.fullmatch(r'!\[[^\]]*\]\([^\n]+\)', text):
            continue
        # Avoid treating link/score metadata as substantive evidence.
        if not local and section in ('原文链接', '图片', '关键信息') and not re.search(r'提取|OCR', section, re.I):
            continue
        lower = text.casefold()
        hits = [term for term in terms if term in lower]
        compact = _compact(text)
        score = len(hits)*4 + (8 if compact and compact in retrieved else 0)
        # Prefer body or OCR passages over summaries when equally relevant.
        score += 1 if section in ('正文','图片提取文字') else 0
        start = match.start()
        if len(text) > 1100:
            positions = [lower.find(term) for term in hits]
            pivot = min(positions) if positions else 0
            offset = max(0, pivot-250)
            start += offset; text = text[offset:offset+1100]
        start_line = body.count('\n',0,start)+1
        end_line = start_line+text.count('\n')
        candidates.append({'excerpt':text, 'start_line':start_line, 'end_line':end_line, 'section':section, '_score':score})
    ranked = sorted(candidates, key=lambda item:(-item['_score'],item['start_line']))
    return ranked[:2]


def build_sources(docs, query, project_root, max_documents=5):
    root = Path(project_root).resolve()
    categories = root/'output/knowledge_base/categories'
    sources, seen = [], set()
    if not categories.resolve().is_relative_to(root):
        return []
    for doc in docs[:max_documents]:
        path_value = doc.get('path')
        if not isinstance(path_value,str) or not path_value:
            continue
        path = (root/path_value).resolve()
        if path in seen or not path.is_relative_to(categories.resolve()) or path.suffix.lower()!='.md' or path.name.startswith('_') or any(part.startswith('.') for part in path.relative_to(categories.resolve()).parts):
            continue
        try:
            if path.stat().st_size>2_000_000:
                continue
            raw = path.read_text(encoding='utf-8')
        except (OSError,UnicodeError):
            continue
        seen.add(path)
        meta,body = parse_document(raw)
        for passage in _passages(body,query,str(doc.get('content') or ''),local=meta.get('source_type')=='local'):
            passage.pop('_score')
            sources.append({'citation_id':len(sources)+1, 'document_id':path.relative_to(categories).as_posix(),
                'title':str(meta.get('title') or doc.get('title') or path.stem),
                'category':str(meta.get('category') or path.parent.name), 'path':str(path.relative_to(root)),
                'source_type':str(meta.get('source_type') or 'xhs'), 'source_name':str(meta.get('source_name') or ''),
                'url':str(meta.get('url') or ''), 'post_id':note_id(meta.get('post_id'),meta.get('url')),
                'score':doc.get('score',0), 'revision':hashlib.sha256(raw.encode('utf-8')).hexdigest(),
                'body_revision':hashlib.sha256(body.encode('utf-8')).hexdigest(), **passage})
    return sources


def citation_info(answer, sources):
    known = {source['citation_id'] for source in sources}
    mentioned = set()
    # Code examples such as array[99] do not cite an answer source.
    lines=[];fence=None
    for line in answer.splitlines():
        marker=re.match(r'^ {0,3}(`{3,}|~{3,})',line)
        if fence:
            if marker and marker.group(1)[0]==fence[0] and len(marker.group(1))>=len(fence) and not line[marker.end():].strip():
                fence=None
            continue
        if marker:
            fence=marker.group(1);continue
        if line.startswith(('    ','\t')):
            continue
        lines.append(line)
    text=re.sub(r'(`+)(.*?)\1(?!`)', '', '\n'.join(lines), flags=re.S)
    for match in re.finditer(r'\[(\d{1,3}(?:\s*[,，、]\s*\d{1,3})*)\](?!\()',text):
        mentioned.update(int(number) for number in re.findall(r'\d+',match.group(1)))
    for source in sources:
        source['cited'] = source['citation_id'] in mentioned
    return {'cited_ids':sorted(known & mentioned), 'unknown_ids':sorted(mentioned-known)}
