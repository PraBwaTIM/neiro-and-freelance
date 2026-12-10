import hashlib
import re


def compute_content_hash(title: str, text: str, url: str) -> str:
    """Стабильный SHA-256 хеш содержимого для защиты от дублей."""
    normalized = " ".join(f"{title} {text} {url}".lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def normalize_keywords(raw: list[str] | str | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,;\n]+", raw)
    else:
        parts = raw
    cleaned = []
    for p in parts:
        val = str(p).strip().lower()
        if val and val not in cleaned:
            cleaned.append(val)
    return cleaned


def matches_keywords(
    title: str,
    text: str,
    author: str,
    keywords_include: list[str] | None = None,
    keywords_exclude: list[str] | None = None,
) -> bool:
    """Проверяет, проходит ли запись фильтр по ключевым словам.
    - Если заданы include-слова: должно встретиться хотя бы одно.
    - Если заданы exclude-слова: не должно встречаться ни одного.
    """
    haystack = f"{title}\n{text}\n{author}".lower()
    inc = normalize_keywords(keywords_include)
    exc = normalize_keywords(keywords_exclude)

    if exc and any(word in haystack for word in exc):
        return False

    if inc and not any(word in haystack for word in inc):
        return False

    return True
