"""Decode quoted metadata without changing legacy list field formatting."""
import json

def decode_frontmatter_value(value):
    value = value.strip()
    if value.startswith('"') and value.endswith('"'):
        try:
            decoded = json.loads(value)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    return value.strip('"').strip("'")
