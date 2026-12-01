import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class SearchRequest(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    document_id: uuid.UUID | None = None
    limit: int = Field(default=5, ge=1, le=10)


class SearchResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: uuid.UUID
    filename: str
    page_number: int
    content: str


class SearchResponse(BaseModel):
    """Best match first."""

    results: list[SearchResult]


class PageResponse(BaseModel):
    document_id: uuid.UUID
    filename: str
    page_number: int
    page_count: int
    # Empty when the page has no extractable text (for example, a scanned image).
    text: str
