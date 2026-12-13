"""Versioned per-image OCR evidence, invalidated by the original image bytes."""
import hashlib
import json
import math
import uuid
from pathlib import Path

SCHEMA_VERSION = 1
MAX_IMAGE_BYTES = 25 * 1024 * 1024


def image_signature(path):
    path = Path(path)
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError('图片超过 25 MB，请先压缩后再识别。')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cache_path(path):
    return Path(str(path) + '.ocr.json')


def validate_evidence(data, signature):
    if not isinstance(data, dict) or data.get('schema') != SCHEMA_VERSION or data.get('image_sha256') != signature:
        return None
    width, height = data.get('width'), data.get('height')
    if type(width) is not int or type(height) is not int or not 0 < width <= 30000 or not 0 < height <= 30000:
        return None
    blocks = data.get('blocks')
    if not isinstance(blocks, list) or len(blocks) > 3000:
        return None
    cleaned = []
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get('text'), str) or len(block['text']) > 2000:
            return None
        quad = block.get('quad')
        confidence = block.get('confidence')
        if not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            return None
        if not isinstance(quad, list) or len(quad) != 4:
            return None
        for point in quad:
            if not isinstance(point, list) or len(point) != 2 or any(type(v) not in (int, float) or not math.isfinite(v) for v in point):
                return None
            if not 0 <= point[0] <= width or not 0 <= point[1] <= height:
                return None
        if block['text'].strip():
            cleaned.append({'id':len(cleaned), 'text':block['text'], 'confidence':float(confidence), 'quad':quad})
    if sum(len(block['text']) for block in cleaned) > 200000:
        return None
    return {'schema':SCHEMA_VERSION, 'image_sha256':signature, 'width':width, 'height':height,
            'engine':str(data.get('engine', 'OCR'))[:40], 'blocks':cleaned,
            'text':'\n'.join(block['text'] for block in cleaned)}


def read_cache(path, signature=None):
    target = cache_path(path)
    try:
        if target.is_symlink() or not target.is_file() or target.stat().st_size > 4*1024*1024:
            return None
        return validate_evidence(json.loads(target.read_text(encoding='utf-8')), signature or image_signature(path))
    except (OSError, ValueError, TypeError):
        return None


def write_cache(path, data):
    path = Path(path)
    signature = image_signature(path)
    valid = validate_evidence(data, signature)
    if valid is None:
        raise ValueError('图片内容或 OCR 记录已变化，请重新识别。')
    target = cache_path(path)
    if target.is_symlink():
        raise ValueError('图片定位记录不能是链接文件。')
    temporary = target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_text(json.dumps(valid, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return valid
