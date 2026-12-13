"""Run once as the service user before enabling the site; performs model downloads."""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION','python')
parser=argparse.ArgumentParser()
parser.add_argument('--reranker',action='store_true',help='Also download/load the optional, larger reranker')
args=parser.parse_args()
from src.kb_agent.indexer import _get_embedder
_get_embedder()
from src.scrape.ocr import _init_paddleocr
if _init_paddleocr() is None:
    raise SystemExit('OCR initialization failed; check dependency versions and model download access.')
if args.reranker:
    from src.kb_agent.reranker import ReRanker
    if not ReRanker()._load():
        raise SystemExit('Optional reranker initialization failed.')
print('Requested models initialized. No LLM or SMS request was made.')
