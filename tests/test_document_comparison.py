from types import SimpleNamespace
from uuid import uuid4

import pytest

from service import document_comparison as comparison


def test_document_compares_matching_clauses_and_ignores_layout_whitespace():
    before = "# 제1조 (대상)\n\n기존 대상\n\n# 제2조 (기한)\n\n승인 기한은 7일이다.\n\n# 제3조 (보관)\n\n별도 보관한다."
    after = "# 제1조 (대상)\n\n기존   대상\n\n# 제2조 (기한)\n\n승인 기한은 5일이다.\n\n# 제4조 (승인)\n\n팀장 승인."

    result = comparison.compare_paragraphs(before, after)

    assert result["counts"] == {"added": 1, "removed": 1, "modified": 1}
    changed = next(row for row in result["changes"] if row["kind"] == "modified")
    assert changed["title"] == "제2조 (기한)"
    assert changed["before"] == "승인 기한은 7일이다."
    assert changed["after"] == "승인 기한은 5일이다."


def test_jar_compares_saved_symbol_hashes_and_fetches_only_changed_excerpts():
    first, second = uuid4(), uuid4()

    def symbol(archive, name, signature, chunk, checksum):
        return {"file_path": f"{archive}!/example/Orders.java", "package_name": "example", "class_name": "Orders",
                "symbol_name": name, "symbol_type": "method", "signature": signature,
                "chunk_id": chunk, "body_hash": checksum}

    rows = {
        first: [symbol("old.jar", "save", "save(int id)", "a", "changed-old"),
                symbol("old.jar", "save", "save(String name)", "b", "stable")],
        second: [symbol("new.jar", "save", "save(int id)", "c", "changed-new"),
                 symbol("new.jar", "save", "save(String name)", "d", "stable"),
                 symbol("new.jar", "cancel", "cancel(int id)", "e", "added")],
    }

    def execute(sql, params):
        if "JOIN chunks c" in sql:
            return rows[params[0]]
        assert set(params[1]) == {"a", "c", "e"}
        return SimpleNamespace(fetchall=lambda: [{"chunk_id": key, "excerpt": key} for key in params[1]])

    result = comparison.compare_symbols(SimpleNamespace(execute=execute), {"version_id": first}, {"version_id": second})

    assert result["counts"] == {"added": 1, "removed": 0, "modified": 1}
    modified = next(row for row in result["changes"] if row["kind"] == "modified")
    assert (modified["title"], modified["before"], modified["after"]) == ("example.Orders.save", "a", "c")


def test_jar_mode_requires_two_indexed_jar_versions():
    jar = {"parser_type": "source_code", "source_filename": "archive.JAR", "indexed_at": object()}
    assert comparison.comparison_mode(jar, jar) == "jar"
    with pytest.raises(comparison.ComparisonError):
        comparison.comparison_mode(jar, {**jar, "source_filename": "source.java"})
    with pytest.raises(comparison.ComparisonError):
        comparison.comparison_mode(jar, {**jar, "indexed_at": None})
