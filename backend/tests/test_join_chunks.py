"""Rebuilding page text from overlapping chunks."""

from app.services.chunking import chunk_page_text
from app.services.retrieval import join_chunks

OVERLAP = "the overlapping sentence between two chunks."


def test_overlap_is_not_repeated() -> None:
    assert join_chunks([f"Start. {OVERLAP}", f"{OVERLAP} End."]) == f"Start. {OVERLAP} End."


def test_short_coincidental_matches_are_kept() -> None:
    assert join_chunks(["ends with the", "the next part"]) == "ends with the\nthe next part"


def test_empty_and_single_chunk() -> None:
    assert join_chunks([]) == ""
    assert join_chunks(["only"]) == "only"


def test_real_chunker_output_has_no_repeated_sentences() -> None:
    sentences = [f"Sentence number {n} talks about topic {n * 7}." for n in range(200)]
    chunks = chunk_page_text(" ".join(sentences))
    assert len(chunks) > 1

    joined = join_chunks(chunks)

    assert [joined.count(sentence) for sentence in sentences] == [1] * len(sentences)
