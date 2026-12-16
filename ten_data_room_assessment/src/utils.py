"""Shared helpers: filenames, text shaping, logging, and dependency discovery."""
from __future__ import annotations

import logging
import platform
import re
import shutil
import unicodedata
from datetime import date
from pathlib import Path

APP_VERSION = "1.0.0"
OUTPUT_PREFIX = "TEN_DataRoom_Assessment"

_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def get_logger(name: str) -> logging.Logger:
    """Return a module logger. Callers must never log document content or credentials."""
    logger = logging.getLogger(name)
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    return logger


def sanitize_filename_component(name: str | None, fallback: str = "Company", max_length: int = 60) -> str:
    """Turn an untrusted company name into a safe, portable filename component."""
    if not name:
        return fallback
    normalized = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii")
    normalized = normalized.replace("&", "and")
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", normalized).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)[:max_length].strip("_")
    if not cleaned or cleaned.upper() in _WINDOWS_RESERVED:
        return fallback
    return cleaned


def output_basename(company_name: str | None, assessment_date: date | None = None) -> str:
    day = (assessment_date or date.today()).isoformat()
    return f"{OUTPUT_PREFIX}_{sanitize_filename_component(company_name)}_{day}"


def output_paths(output_dir: Path, company_name: str | None, assessment_date: date | None = None) -> tuple[Path, Path]:
    base = output_basename(company_name, assessment_date)
    return output_dir / f"{base}.pdf", output_dir / f"{base}.json"


def word_count(text: str | None) -> int:
    return len((text or "").split())


def truncate_words(text: str | None, max_words: int) -> str:
    """Shorten text to at most ``max_words`` words, preferring a sentence boundary."""
    text = " ".join((text or "").split())
    words = text.split()
    if len(words) <= max_words:
        return text
    clipped = " ".join(words[:max_words])
    sentence_end = max(clipped.rfind(". "), clipped.rfind("; "))
    if sentence_end >= len(clipped) * 0.6:
        return clipped[: sentence_end + 1]
    return clipped.rstrip(",;:-") + "…"


def whole_sentences(text: str | None, max_words: int) -> str:
    """Shorten text by dropping whole trailing sentences only; never cut inside a sentence.

    If even the first sentence is longer than ``max_words`` it is kept whole: a complete thought that runs
    long is better than a clipped one. Callers that must guarantee a hard limit use ``truncate_words``.
    """
    text = " ".join((text or "").split())
    if word_count(text) <= max_words:
        return text
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", text)
    kept: list[str] = []
    for sentence in sentences:
        if kept and word_count(" ".join(kept + [sentence])) > max_words:
            break
        kept.append(sentence)
    return " ".join(kept)


def number_ranges(numbers: list[int]) -> str:
    """Compact a list of page numbers: [1, 2, 3, 7, 9, 10] -> "1-3, 7, 9-10"."""
    ordered = sorted(set(numbers))
    parts: list[str] = []
    start = prev = None
    for n in ordered + [None]:  # sentinel flushes the last run
        if start is not None and (n is None or n != prev + 1):
            parts.append(str(start) if start == prev else f"{start}-{prev}")
            start = None
        if n is not None and start is None:
            start = n
        prev = n
    return ", ".join(parts)


def fit_sentences(text: str | None, max_words: int) -> str:
    """Keep whole sentences up to ``max_words``; fall back to word truncation."""
    text = " ".join((text or "").split())
    sentences = re.split(r"(?<=[.!?])\s+", text)
    kept: list[str] = []
    for sentence in sentences:
        if word_count(" ".join(kept + [sentence])) > max_words:
            break
        kept.append(sentence)
    if kept:
        return " ".join(kept)
    return truncate_words(text, max_words)


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(text: str | None, max_length: int | None = None) -> str:
    """Strip control characters and collapse whitespace in untrusted text."""
    if not text:
        return ""
    cleaned = _CONTROL_CHARS.sub(" ", str(text))
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if max_length is not None and len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip() + "…"
    return cleaned


def find_libreoffice(configured_path: str = "") -> str | None:
    """Locate the LibreOffice ``soffice`` executable, if installed."""
    if configured_path and Path(configured_path).exists():
        return configured_path
    for name in ("soffice", "libreoffice", "soffice.exe"):
        found = shutil.which(name)
        if found:
            return found
    candidates: list[str] = []
    system = platform.system()
    if system == "Windows":
        candidates = [
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ]
    elif system == "Darwin":
        candidates = ["/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    else:
        candidates = ["/usr/bin/soffice", "/usr/lib/libreoffice/program/soffice", "/snap/bin/libreoffice"]
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    return None


FINANCIAL_PATTERN = re.compile(
    r"(?:[$€£]\s?\d[\d,.]*\s?(?:[kKmMbB]n?|million|billion|thousand)?\b)"
    r"|(?:\b\d[\d,.]*\s?%)"
    r"|(?:\b\d+\s?(?:months?|mos)\s+(?:of\s+)?runway)",
)
FINANCIAL_CONTEXT = re.compile(
    r"\b(arr|mrr|revenue|raise|raising|valuation|cap|burn|runway|margin|growth|cac|ltv|"
    r"tam|sam|som|ebitda|cash|bookings|gmv|churn|retention|pre-money|post-money|committed)\b",
    re.IGNORECASE,
)


def find_financial_lines(text: str, limit: int = 40) -> list[str]:
    """Return short lines that contain monetary figures in a financial context."""
    results: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or len(line) > 220:
            continue
        if FINANCIAL_PATTERN.search(line) and FINANCIAL_CONTEXT.search(line):
            results.append(line)
            if len(results) >= limit:
                break
    return results
