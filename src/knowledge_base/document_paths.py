"""Enumerate normalized KB notes, excluding archived originals and catalogs."""
from pathlib import Path


def document_paths(root):
    root=Path(root)
    resolved=root.resolve()
    for path in root.rglob('*.md'):
        parts=path.relative_to(root).parts
        if parts[0]=='sources' or path.name=='INDEX.md' or path.name.startswith('_') or any(part.startswith('.') for part in parts):continue
        if path.is_file() and path.resolve().is_relative_to(resolved):yield path
