"""Keep a fixed pre-M1 FTS5 reference. Vector benchmarks run separately and never in CI."""

from benchmarks.retrieval import NOTES, PAIRS, QUERIES, rank, sqlite_baseline


def test_each_question_identifies_one_real_passage():
    assert len(PAIRS) == 10
    assert len({pair[mode] for pair, mode in QUERIES}) == 20
    passages = []
    for key, item in NOTES.items():
        passages.append((key, "note", item["body"]))
        passages.extend((key, "transcript", line) for line in item["captions"])
    assert len(passages) == 48
    for pair in PAIRS:
        matches = [row for row in passages if pair["evidence"] in row[2]]
        assert len(matches) == 1
        assert pair["exact"] in matches[0][2]
        assert rank(pair, matches) == 1
        assert rank(pair, [("other", *matches[0][1:]), (*matches[0][:2], "unrelated passage")]) is None


def test_fts5_ranks_match_m0_reference():
    # None represents no matching evidence in the 24 results returned by keyword search.
    expected_rewrites = {
        "revert": 1, "sqlite": 1, "cache": 3, "retry": 2, "captions": 1,
        "terms": None, "review": 5, "queue": 6, "recovery": 3, "deadline": 1,
    }
    ranks, _ = sqlite_baseline()
    assert ranks[::2] == [1] * 10
    assert dict(zip((pair["note"] for pair in PAIRS), ranks[1::2], strict=True)) == expected_rewrites
