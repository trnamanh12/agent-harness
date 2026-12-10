"""Unit tests for HybridCodeSearch (sqlite-vec + ripgrep/BM25 + RRF)."""

from __future__ import annotations

from pathlib import Path

from harness.indexing.hybrid_search import HybridCodeSearch, reciprocal_rank_fusion


def test_reciprocal_rank_fusion_merges_ranked_lists() -> None:
    fused = reciprocal_rank_fusion([[10, 20, 30], [20, 40, 10]], k=60)
    top_ids = [cid for cid, _ in fused[:3]]
    assert set(top_ids[:2]) == {10, 20}
    assert fused[0][1] > fused[2][1]


async def test_hybrid_search_ranks_relevant_ast_symbols_and_reembeds_on_edit(
    tmp_path: Path,
) -> None:
    (tmp_path / "pkg").mkdir()
    pag = tmp_path / "pkg" / "paginator.py"
    pag.write_text(
        "\n".join(
            [
                "def paginate_items(items: list[int], page: int, page_size: int) -> list[int]:",
                "    start = (page - 1) * page_size",
                "    return items[start : start + page_size]",
                "",
                "def health_check() -> str:",
                "    return 'ok'",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("API_KEY=secret_paginate_items\n", encoding="utf-8")

    with HybridCodeSearch(tmp_path / ".agent" / "index.db", root=tmp_path) as searcher:
        hits = await searcher.search("paginate_items page slice", top_k=3)
        assert hits
        assert hits[0].qualified_name == "paginate_items"
        assert hits[0].rel_path == "pkg/paginator.py"
        assert all(h.rel_path != ".env" for h in hits)

        # Edit file to rename symbol and re-embed only that file
        pag.write_text(
            "\n".join(
                [
                    "def compute_exponential_backoff(attempt: int) -> float:",
                    "    return min(10.0, 0.5 * (2**attempt))",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        assert searcher.index_file(pag) is True

        new_hits = await searcher.search("exponential backoff attempt", top_k=3)
        assert new_hits
        assert new_hits[0].qualified_name == "compute_exponential_backoff"
        assert all(h.qualified_name != "paginate_items" for h in new_hits)
