"""Name normalization and semantic mapping for Suppa 1.0 → 2.0 migration.

Entities → PascalCase, fields → camelCase. Non-English domain names are mapped
through a small semantic dictionary (e.g. Zakaz → Order). Cyrillic is
transliterated to Latin as a fallback.
"""

import re
from typing import Optional

# ---------------------------------------------------------------------------
# Semantic dictionary: Suppa 1.0 domain name (lowercased) -> Suppa 2.0 English
# Extend this with project-specific terms. Matching is whole-token, case-insensitive.
# ---------------------------------------------------------------------------
SEMANTIC_DICT: dict[str, str] = {
    "zakaz": "Order",
    "zakazy": "Orders",
    "klient": "Customer",
    "klienty": "Customers",
    "tovar": "Product",
    "tovary": "Products",
    "dokument": "Document",
    "dokumenty": "Documents",
    "schet": "Invoice",
    "schyot": "Invoice",
    "postavshchik": "Supplier",
    "postachalnyk": "Supplier",
    "sklad": "Warehouse",
    "tsena": "Price",
    "tsina": "Price",
    "kolichestvo": "Quantity",
    "kilkist": "Quantity",
    "data": "Date",
    "nazva": "Name",
    "naimenovanie": "Name",
    "opys": "Description",
    "opisanie": "Description",
    "status": "Status",
    "summa": "Amount",
    "suma": "Amount",
}

# ---------------------------------------------------------------------------
# Cyrillic → Latin transliteration (Ukrainian + Russian coverage)
# ---------------------------------------------------------------------------
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e",
    "є": "ie", "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "i", "й": "i",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch",
    "ш": "sh", "щ": "shch", "ь": "", "ю": "iu", "я": "ia", "ы": "y", "э": "e",
    "ё": "e", "ъ": "",
}


def transliterate(text: str) -> str:
    """Transliterate Cyrillic characters to Latin; leave others untouched."""
    out: list[str] = []
    for ch in text:
        lower = ch.lower()
        if lower in _TRANSLIT:
            mapped = _TRANSLIT[lower]
            out.append(mapped.capitalize() if ch.isupper() else mapped)
        else:
            out.append(ch)
    return "".join(out)


def _tokenize(name: str) -> list[str]:
    """Split an identifier into word tokens (handles snake, kebab, camel, spaces)."""
    # Transliterate first so Cyrillic becomes splittable Latin.
    name = transliterate(name)
    # Insert boundaries at camelCase humps.
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    # Insert boundary between an acronym run and a following Word (NPSFeedback -> NPS Feedback).
    name = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    # Split on non-alphanumerics.
    tokens = re.split(r"[^A-Za-z0-9]+", name)
    return [t for t in tokens if t]


def _apply_semantics(tokens: list[str]) -> list[str]:
    """Replace whole tokens that match the semantic dictionary."""
    result: list[str] = []
    for t in tokens:
        repl = SEMANTIC_DICT.get(t.lower())
        result.append(repl if repl else t)
    return result


def normalize_entity_name(v1_name: str) -> str:
    """Suppa 1.0 entity name → PascalCase Suppa 2.0 name."""
    tokens = _apply_semantics(_tokenize(v1_name))
    if not tokens:
        return v1_name
    return "".join(_pascal_token(t) for t in tokens)


def normalize_field_name(v1_name: str) -> str:
    """Suppa 1.0 field name → camelCase Suppa 2.0 name."""
    tokens = _apply_semantics(_tokenize(v1_name))
    if not tokens:
        return v1_name
    first = tokens[0]
    head = first if first.isupper() and len(first) <= 3 else first[:1].lower() + first[1:]
    # Lowercase a leading word fully if it is a normal word (not an acronym).
    if not (first.isupper() and len(first) <= 3):
        head = first.lower()
    rest = "".join(_pascal_token(t) for t in tokens[1:])
    return head + rest


def _pascal_token(token: str) -> str:
    """Capitalize a token (acronyms like NPS become 'Nps' for clean PascalCase)."""
    return token[:1].upper() + token[1:].lower()


def build_name_map(
    v1_entity: str,
    v1_fields: Optional[list[str]] = None,
) -> dict:
    """Produce a reviewable name-mapping fragment for one entity."""
    return {
        "v1_name": v1_entity,
        "v2_name": normalize_entity_name(v1_entity),
        "fields": {f: normalize_field_name(f) for f in (v1_fields or [])},
    }
