"""Token-aware text chunking.

PRD 5.4: chunk to fit a configurable token budget, overlap by 200 tokens
to avoid splitting entities across chunk boundaries. The detector then
deduplicates the per-chunk PII results, so overlap is safe.

Counts are an estimate from the text length. A real tokenizer would have to
match the local model, and `tiktoken`, used before, downloaded its tables from
the internet on first use - this app never does that. A chunk that turns out
too long is split again by the detector when the model runs out of room.
"""

from __future__ import annotations

from .config import CHUNK_OVERLAP_TOKENS, CHUNK_TOKENS

CHARS_PER_TOKEN = 4



def count_tokens(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


def chunk_text(
    text: str,
    chunk_tokens: int = CHUNK_TOKENS,
    overlap_tokens: int = CHUNK_OVERLAP_TOKENS,
) -> list[str]:
    """Return a list of text chunks, each <= `chunk_tokens` (with overlap)."""
    return _chunk_by_chars(text, chunk_tokens, overlap_tokens) if text else []


def _chunk_by_chars(text: str, chunk_tokens: int, overlap_tokens: int) -> list[str]:
    chunk_chars = chunk_tokens * CHARS_PER_TOKEN
    overlap_chars = overlap_tokens * CHARS_PER_TOKEN
    if len(text) <= chunk_chars:
        return [text]
    out: list[str] = []
    step = max(1, chunk_chars - overlap_chars)
    for i in range(0, len(text), step):
        out.append(text[i : i + chunk_chars])
        if i + chunk_chars >= len(text):
            break
    return out
