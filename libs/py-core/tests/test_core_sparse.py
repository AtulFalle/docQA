"""BM25 sparse encoding shared by ingestion and search."""

from docqa_core.sparse import encode_document, encode_query, terms


def test_terms_are_lowercased_stemmed_and_free_of_stopwords() -> None:
    assert terms("The Employees' annual LEAVE, and leaving: 18 days!") == [
        "employe",
        "annual",
        "leav",
        "leav",
        "18",
        "day",
    ]


def test_single_digits_are_kept_and_single_letters_dropped() -> None:
    assert terms("Clause 7 of schedule B") == ["claus", "7", "schedul"]


def test_queries_and_documents_share_term_ids() -> None:
    document = encode_document("Employees receive annual leave.")
    query = encode_query("employee leave")

    assert set(query.indices) <= set(document.indices)
    assert query.values == [1.0, 1.0]


def test_document_weights_saturate_with_term_frequency() -> None:
    once = encode_document("leave")
    many = encode_document("leave " * 20)

    assert once.indices == many.indices
    assert many.values[0] > once.values[0]
    assert many.values[0] < 2.2 * 2  # BM25 saturates below k1 + 1 times the length factor


def test_indices_are_unique_ascending_and_stable() -> None:
    vector = encode_document("zebra apple mango apple")
    assert vector.indices == sorted(set(vector.indices))
    assert encode_document("zebra apple mango apple") == vector


def test_a_question_of_only_stopwords_has_no_keywords() -> None:
    assert encode_query("what is the of and").indices == []
