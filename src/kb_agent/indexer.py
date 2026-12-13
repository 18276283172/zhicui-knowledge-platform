from src.knowledge_base.document_paths import document_paths
from src.knowledge_base.frontmatter import decode_frontmatter_value
from src.kb_agent.chunking import local_chunks
"""Vector index builder — parse Markdown KB → embeddings → ChromaDB

Uses ModelScope (Chinese mirror) to download embedding model, avoiding HF network issues.
"""

import json
import re
import threading
from functools import lru_cache
from pathlib import Path

import chromadb

from src.logger import get_logger

log = get_logger(__name__)

KB_DIR = Path("output/knowledge_base")
CHROMA_DIR = Path("output/chroma_db")
COLLECTION_NAME = "xhs_knowledge"

_embedder = None
_embedder_lock = threading.Lock()
_embedder_state = {'state':'idle','error_type':None}


def embedding_status():
    """Nonblocking status: never wait behind model imports or loading."""
    if _embedder is not None:
        return {'state':'ready','error_type':None}
    return dict(_embedder_state)


def _get_embedder():
    """Reuse the installed local model; resolve downloads only if it is missing."""
    global _embedder
    with _embedder_lock:
        if _embedder is None:
            _embedder_state.update(state='loading',error_type=None)
            try:
                from src.config import get_config
                from sentence_transformers import SentenceTransformer
                import torch
                torch.set_num_threads(4)
                import os
                cache = Path(os.getenv('ZC_SHARED_MODEL_ROOT') or get_config().project_root / "output/models")
                candidates = [cache / "models/iic--nlp_gte_sentence-embedding_chinese-small/snapshots/master",
                              cache / "iic/nlp_gte_sentence-embedding_chinese-small"]
                model_dir = next((p for p in candidates if (p / "config.json").exists() and
                                  ((p / "pytorch_model.bin").exists() or (p / "model.safetensors").exists())), None)
                if model_dir is None:
                    from modelscope import snapshot_download
                    model_dir = snapshot_download("iic/nlp_gte_sentence-embedding_chinese-small", revision="master")
                log.info("Loading local embedding model...")
                _embedder = SentenceTransformer(str(model_dir), device="cpu", local_files_only=True)
                log.info("Embedding model ready (dim=%d)", _embedder.get_sentence_embedding_dimension())
                _embedder_state.update(state='ready',error_type=None)
            except Exception as exc:
                _embedder_state.update(state='failed',error_type=type(exc).__name__)
                raise
    return _embedder


@lru_cache(maxsize=256)
def _get_embedding(text: str) -> list[float]:
    return _get_embedder().encode(text, show_progress_bar=False).tolist()


def _parse_md(filepath: Path) -> dict:
    """parse a knowledge base MD file into structured data"""
    text = filepath.read_text(encoding="utf-8")
    meta = {}
    body_start = 0

    if text.startswith("---"):
        end = text.find("---", 3)
        if end > 0:
            frontmatter = text[3:end].strip()
            for line in frontmatter.split("\n"):
                if ":" in line:
                    key, _, val = line.partition(":")
                    meta[key.strip()] = decode_frontmatter_value(val)
            body_start = end + 3

    body = text[body_start:].strip()
    # split into chunks by ## headings
    chunks = []
    sections = re.split(r"\n(?=## )", body)
    for section in sections:
        section = section.strip()
        if section:
            chunks.append(section)

    if meta.get('source_type')=='local':
        chunks = local_chunks(body)
    elif not chunks:
        chunks = [body]

    return {
        "path": str(filepath),
        "title": meta.get("title", filepath.stem),
        "category": meta.get("category", ""),
        "tags": meta.get("tags", ""),
        "keywords": meta.get("keywords", ""),
        "likes": int(meta.get("likes", 0)),
        "collects": int(meta.get("collects", 0)),
        "comments": int(meta.get("comments", 0)),
        "url": meta.get("url", ""),
        "chunks": chunks,
    }


def build_index(kb_dir: Path | None = None, chroma_dir: Path | None = None, rebuild: bool = False, refresh_paths: list[Path] | None = None) -> dict:
    """build ChromaDB vector index from knowledge base MD files

    By default, incrementally adds only new chunks. Set rebuild=True to
    recreate the entire collection from scratch.

    Returns {"chunks_added": int, "chunks_skipped": int, "total": int}.
    """
    kb_path = kb_dir or KB_DIR
    chroma_path = chroma_dir or CHROMA_DIR

    md_files = list(document_paths(kb_path))
    md_files = [f for f in md_files if not f.name.startswith("_") and f.name != "INDEX.md"]
    if not md_files:
        log.warning("No MD files found in %s", kb_path)
        return {"chunks_added": 0, "chunks_skipped": 0, "total": 0}

    log.info("Parsing %d MD files...", len(md_files))
    docs = [_parse_md(f) for f in md_files]

    client = chromadb.PersistentClient(path=str(Path(chroma_path).resolve()))

    if rebuild:
        try:
            client.delete_collection(COLLECTION_NAME)
        except Exception:
            pass
        collection = client.create_collection(name=COLLECTION_NAME)
        existing_ids: set[str] = set()
    else:
        collection = client.get_or_create_collection(COLLECTION_NAME)
        try:
            existing_ids = set(collection.get()["ids"]) if collection.count() > 0 else set()
        except Exception:
            existing_ids = set()

    if refresh_paths:
        stems = {path.stem for path in refresh_paths}
        refresh_ids = [cid for cid in existing_ids if cid.rsplit("_", 1)[0] in stems]
        if refresh_ids:
            collection.delete(ids=refresh_ids)
            existing_ids.difference_update(refresh_ids)

    chunks_added = 0
    chunks_skipped = 0
    for doc in docs:
        for i, chunk in enumerate(doc["chunks"]):
            chunk_id = f"{Path(doc['path']).stem}_{i}"
            if chunk_id in existing_ids:
                chunks_skipped += 1
                continue

            embedding = _get_embedding(chunk)
            collection.add(
                ids=[chunk_id],
                embeddings=[embedding],
                metadatas=[{
                    "title": doc["title"],
                    "category": doc["category"],
                    "path": doc["path"],
                    "url": doc["url"],
                    "tags": doc["tags"],
                    "keywords": doc["keywords"],
                    "chunk_index": i,
                }],
                documents=[chunk],
            )
            chunks_added += 1

    total = chunks_added + chunks_skipped
    log.info(
        "Indexed %d new + %d skipped = %d total chunks → %s",
        chunks_added, chunks_skipped, total, chroma_path,
    )
    return {"chunks_added": chunks_added, "chunks_skipped": chunks_skipped, "total": total}


if __name__ == "__main__":
    build_index()
