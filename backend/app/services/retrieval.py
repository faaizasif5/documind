import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chunk, Document

# Shorter matches are more likely coincidence than chunk overlap.
_MIN_OVERLAP_CHARS = 20


@dataclass(slots=True)
class RetrievedChunk:
    document_id: uuid.UUID
    filename: str
    page_number: int
    chunk_index: int
    content: str


async def retrieve_chunks(
    session: AsyncSession,
    query_embedding: list[float],
    top_k: int,
    user_id: uuid.UUID,
    document_id: uuid.UUID | None = None,
) -> list[RetrievedChunk]:
    """Return the ``top_k`` chunks most similar to the query, scoped to ``user_id``.

    Always filters by document ownership. When ``document_id`` is set, results are
    further limited to that document (caller must have already verified ownership).
    """
    stmt = (
        select(Chunk, Document.filename)
        .join(Document, Chunk.document_id == Document.id)
        .where(Document.user_id == user_id)
    )
    if document_id is not None:
        stmt = stmt.where(Chunk.document_id == document_id)
    stmt = stmt.order_by(Chunk.embedding.cosine_distance(query_embedding)).limit(top_k)

    result = await session.execute(stmt)
    return [
        RetrievedChunk(
            document_id=chunk.document_id,
            filename=filename,
            page_number=chunk.page_number,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
        )
        for chunk, filename in result.tuples().all()
    ]


async def retrieve_page(
    session: AsyncSession, document_id: uuid.UUID, page_number: int, user_id: uuid.UUID
) -> list[RetrievedChunk]:
    """Every chunk of one page in reading order, scoped to ``user_id``."""
    stmt = (
        select(Chunk, Document.filename)
        .join(Document, Chunk.document_id == Document.id)
        .where(
            Document.user_id == user_id,
            Chunk.document_id == document_id,
            Chunk.page_number == page_number,
        )
        .order_by(Chunk.chunk_index)
    )
    result = await session.execute(stmt)
    return [
        RetrievedChunk(
            document_id=chunk.document_id,
            filename=filename,
            page_number=chunk.page_number,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
        )
        for chunk, filename in result.tuples().all()
    ]


def join_chunks(contents: Sequence[str]) -> str:
    """Consecutive chunks as one text, without repeating the overlap chunking adds."""
    if not contents:
        return ""
    text = contents[0]
    for content in contents[1:]:
        overlap = _overlap_length(text, content)
        text += content[overlap:] if overlap else f"\n{content}"
    return text


def _overlap_length(before: str, after: str) -> int:
    for length in range(min(len(before), len(after)), _MIN_OVERLAP_CHARS - 1, -1):
        if before.endswith(after[:length]):
            return length
    return 0


def merge_round_robin(
    result_lists: Sequence[Sequence[RetrievedChunk]], top_k: int
) -> list[RetrievedChunk]:
    """Best remaining chunk from each list in turn, skipping duplicates, up to ``top_k``.

    Gives every sub-query a share of the context, so one part of a multi-part question
    can't take all the slots. A single list comes back unchanged.
    """
    merged: list[RetrievedChunk] = []
    seen: set[tuple[uuid.UUID, int]] = set()
    for rank in range(max((len(results) for results in result_lists), default=0)):
        for results in result_lists:
            if rank >= len(results):
                continue
            chunk = results[rank]
            key = (chunk.document_id, chunk.chunk_index)
            if key in seen:
                continue
            seen.add(key)
            merged.append(chunk)
            if len(merged) == top_k:
                return merged
    return merged
