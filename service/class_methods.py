"""클래스의 색인된 메서드 목록 요청과 답변 형식을 처리한다."""
from __future__ import annotations

import re
from typing import Any


IDENTIFIER = r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)*"
METHOD_LIST = re.compile(
    r"(?:메서드|메소드|methods?)\s*(?:의\s*)?(?:목록|리스트|전부|전체|모두)"
    r"|(?:전체|모든)\s*(?:메서드|메소드)|\b(?:list|show)\b[^\n]{0,45}\bmethods\b|\bmethod\s+list\b",
    re.IGNORECASE,
)
CLASS_PREFIX = re.compile(rf"(?:클래스|\bclass)\s+({IDENTIFIER})", re.IGNORECASE)
CLASS_SUFFIX = re.compile(rf"(?<![\w.$])({IDENTIFIER})\s*(?:클래스|class\b)", re.IGNORECASE)
QUOTED_IDENTIFIER = re.compile(rf"`({IDENTIFIER})`")
UNQUOTED_CLASS = re.compile(r"(?<![\w.$])(?:[a-z_$][A-Za-z0-9_$]*\.)*[A-Z][A-Za-z0-9_$]*(?![A-Za-z0-9_$.])")
NAMED_METHOD = re.compile(rf"(?<![\w.$])`?({IDENTIFIER})`?(?:\(\))?\s*(?:메서드|메소드|함수)")
QUALIFIED_METHOD_CALL = re.compile(
    r"(?<![\w.$])`?((?:[A-Za-z_$][\w$]*\.)*[A-Z][\w$]*\.[A-Za-z_$][\w$]*)\(\)`?"
)


def requested_method(query: str) -> tuple[str, str, str] | None:
    """명시된 메서드 하나의 패키지, 클래스, 이름을 추출한다."""
    if METHOD_LIST.search(query):
        return None
    references = set(NAMED_METHOD.findall(query) + QUALIFIED_METHOD_CALL.findall(query))
    if len(references) != 1:
        return None
    reference = references.pop()
    class_reference, _, name = reference.rpartition(".")
    if not class_reference:
        class_match = CLASS_SUFFIX.search(query.replace("`", ""))
        if class_match:
            class_reference = class_match[1]
    package, _, class_name = class_reference.rpartition(".")
    return package, class_name, name


def requested_class(query: str) -> str | None:
    if not METHOD_LIST.search(query):
        return None
    if quoted := QUOTED_IDENTIFIER.search(query):
        return quoted.group(1)
    prefix = CLASS_PREFIX.search(query)
    if prefix and prefix[1].lower() not in {"method", "methods", "list", "show"}:
        return prefix[1]
    if suffix := CLASS_SUFFIX.search(query):
        return suffix[1]
    matches = UNQUOTED_CLASS.findall(query)
    return matches[0] if len(set(matches)) == 1 else None


def _table_cell(value: Any) -> str:
    text = " ".join(str(value).split())
    return re.sub(r"[\\|`*_[\]<>]", lambda match: f"&#{ord(match[0])};", text)


def format_class_methods(
    class_name: str, rows: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        key = (row["version_id"], row["file_path"], row["package_name"], row["language"])
        groups.setdefault(key, []).append(row)

    sections = []
    results = []
    for index, ((_, path, package, _), symbols) in enumerate(groups.items(), 1):
        source = symbols[0]
        qualified = ".".join(filter(None, (package, class_name)))
        methods = sorted(
            (row for row in symbols if row["symbol_type"] == "method"),
            key=lambda row: (row["start_line"], row["symbol_name"]),
        )
        sections.append(
            f"### {_table_cell(qualified)} · {len(methods)}개 [{index}]\n\n"
            f"출처 파일 {_table_cell(source['source_filename'])} · 경로 {_table_cell(path)}"
        )
        if methods:
            table = ["| 메서드명 | 선언부 | 소스 위치 |", "|---|---|---|"]
            for method in methods:
                line = str(method["start_line"])
                if method["end_line"] > method["start_line"]:
                    line += f"–{method['end_line']}"
                table.append(
                    f"| {_table_cell(method['symbol_name'])} | {_table_cell(method['signature'] or '—')} | {line}행 |"
                )
            sections.append("\n".join(table))
        else:
            sections.append("이 클래스에 선언된 메서드가 색인에 없습니다.")

        result = {key: source[key] for key in (
            "asset_id", "asset_type", "parser_type", "version_id", "version_label", "title", "source_filename",
        )}
        names = ", ".join(method["symbol_name"] for method in methods)
        result.update(
            citation_index=index, kind=source["kind"], heading_path=path,
            content=f"{qualified} · {len(methods)}개 메서드\n{_table_cell(names)}",
        )
        results.append(result)
    return "\n\n".join(sections), results
