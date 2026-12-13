from src.task_control import check_cancelled
"""OCR module — extract text from XHS post images via PaddleOCR"""

import os
import threading

from src.scrape.ocr_cache import image_signature, read_cache, write_cache, validate_evidence

# Fix protobuf compatibility: newer protobuf (5.x+) breaks PaddleOCR's
# generated _pb2.py files. Setting this before any torch/onnx import avoids
# "Descriptors cannot be created directly" errors.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from pathlib import Path
from typing import Optional

from src.logger import get_logger

log = get_logger(__name__)

_ocr_backend = None
_ocr_lock = threading.Lock()

MIN_IMAGE_WIDTH = 200
MIN_IMAGE_HEIGHT = 200
MIN_IMAGE_SIZE_KB = 10


def _init_paddleocr():
    try:
        import torch  # noqa: preload to fix shm.dll on Windows
        from paddleocr import PaddleOCR
        log.info("Using PaddleOCR backend")
        return PaddleOCR(use_angle_cls=True, lang="ch", show_log=False)
    except Exception as e:
        log.warning("PaddleOCR not available: %s", e)
        return None


def _init_easyocr():
    try:
        import torch  # noqa: preload to fix shm.dll on Windows
        import easyocr
        log.info("Using EasyOCR backend (loading models...)")
        return easyocr.Reader(["ch_sim", "en"], gpu=False, verbose=False)
    except Exception as e:
        log.warning("EasyOCR not available: %s", e)
        return None


def _get_backend():
    global _ocr_backend
    if _ocr_backend is None:
        _ocr_backend = _init_paddleocr() or _init_easyocr()
        if _ocr_backend is None:
            log.warning("No OCR backend available, image text extraction disabled")
    return _ocr_backend


def ocr_image_details(image_path: str | Path, cache: bool = True) -> dict:
    """Recognize original-resolution quadrilaterals; reuse only byte-identical evidence."""
    path = Path(image_path)
    check_cancelled()
    signature = image_signature(path)
    previous = read_cache(path, signature)
    if previous is not None:
        return previous
    from PIL import Image, ImageOps
    import numpy as np
    with Image.open(path) as image:
        width, height = image.size
        if width > 30000 or height > 30000 or width*height > 40000000:
            raise ValueError('图片分辨率过大，请先缩小后再识别。')
        # Match the browser's EXIF-oriented display, including rotated phone photos.
        oriented = ImageOps.exif_transpose(image).convert('RGB')
        width, height = oriented.size
        pixels = np.array(oriented)
    with _ocr_lock:
        check_cancelled()
        backend = _get_backend()
        if backend is None:
            raise RuntimeError('本地 OCR 引擎不可用，请检查 PaddleOCR 或 EasyOCR 环境。')
        module_name = type(backend).__module__
        if 'paddleocr' in module_name:
            results = backend.ocr(pixels[:, :, ::-1].copy(), cls=True)
            raw = [(line[0], line[1][0], line[1][1]) for line in (results[0] if results and results[0] else [])]
            engine = 'PaddleOCR'
        elif 'easyocr' in module_name:
            raw = backend.readtext(pixels, detail=1, paragraph=False)
            engine = 'EasyOCR'
        else:
            raise RuntimeError('当前 OCR 引擎不支持图片文字坐标。')
    blocks = []
    for quad, text, confidence in raw:
        if not str(text).strip():
            continue
        points = [[max(0., min(float(width), float(p[0]))), max(0., min(float(height), float(p[1])))] for p in quad]
        blocks.append({'text':str(text), 'confidence':max(0., min(1., float(confidence))), 'quad':points})
    evidence = validate_evidence({'schema':1, 'image_sha256':signature, 'width':width, 'height':height, 'engine':engine, 'blocks':blocks}, signature)
    if evidence is None:
        raise RuntimeError('OCR 返回的坐标格式无效，请重试。')
    if image_signature(path) != signature:
        raise RuntimeError('识别期间原图已变化，请重新打开。')
    if cache:
        try:
            write_cache(path, evidence)
        except (OSError, ValueError):
            log.warning('OCR coordinates could not be saved for %s', path.name)
    return evidence


def ocr_image(image_path: str | Path) -> str:
    """Backward-compatible text interface, also saving coordinates for future source views."""
    try:
        return ocr_image_details(image_path)['text'].strip()
    except Exception:
        check_cancelled()
        log.exception('OCR failed for: %s', Path(image_path).name)
        return ''


def _is_content_image(path: Path) -> bool:
    """check if image is large enough to contain text content (not avatar/icon)"""
    size_kb = path.stat().st_size / 1024
    if size_kb < MIN_IMAGE_SIZE_KB:
        return False
    try:
        from PIL import Image
        with Image.open(path) as img:
            w, h = img.size
        return w >= MIN_IMAGE_WIDTH and h >= MIN_IMAGE_HEIGHT
    except Exception:
        return size_kb >= 50


def _has_overlap(text_a: str, text_b: str, min_overlap: int = 15) -> Optional[str]:
    """detect overlap between end of text_a and start of text_b"""
    max_overlap = min(len(text_a), len(text_b), 100)
    for n in range(max_overlap, min_overlap - 1, -1):
        suffix = text_a[-n:]
        if text_b[:n] == suffix:
            return suffix
    return None


def merge_ocr_texts(texts: list[str], min_overlap: int = 15) -> str:
    """merge multiple OCR text segments with overlap detection"""
    if not texts:
        return ""
    if len(texts) == 1:
        return texts[0]

    merged = texts[0]
    for text in texts[1:]:
        overlap = _has_overlap(merged, text, min_overlap)
        if overlap:
            merged += text[len(overlap):]
        else:
            merged += "\n" + text
    return merged


def ocr_images(image_paths: list[str], skip_duplicates: bool = True) -> str:
    """extract text from images using batch inference (single PaddleOCR call)"""
    check_cancelled()
    with _ocr_lock:
        backend = _get_backend()
    if backend is None:
        log.warning("OCR not available, skipping %d images", len(image_paths))
        return ""

    seen_hashes: set[str] = set()
    skipped_small = 0
    skipped_dup = 0
    content_images: list[Path] = []

    for path in image_paths:
        p = Path(path)
        if not p.exists():
            continue

        if not _is_content_image(p):
            skipped_small += 1
            continue

        file_hash = image_signature(p)
        if skip_duplicates and file_hash in seen_hashes:
            skipped_dup += 1
            continue
        seen_hashes.add(file_hash)
        content_images.append(p)

    if not content_images:
        log.info("OCR: no content images (skipped %d small + %d dup)", skipped_small, skipped_dup)
        return ""

    # PaddleOCR det=True does not support list input — process images sequentially
    texts: list[str] = []
    for p in content_images:
        check_cancelled()
        try:
            text = ocr_image(str(p))
            if text:
                texts.append(text)
        except Exception:
            log.warning("OCR error for: %s", p.name)

    log.info("OCR: %d texts / %d images (skipped %d small + %d dup)",
             len(texts), len(image_paths), skipped_small, skipped_dup)

    if not texts:
        return ""

    result = merge_ocr_texts(texts)
    log.info("OCR complete: %d chars", len(result))
    return result
