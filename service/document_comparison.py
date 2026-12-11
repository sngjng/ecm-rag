"""Compare two indexed versions without calling the embedding or generation models."""
from __future__ import annotations

import logging
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from service.config import get_settings
from service.db import connect


logger = logging.getLogger(__name__)
PREVIEW_LIMIT = 2400
RESULT_LIMIT = 250
INLINE_JAR_SYMBOLS = 3000
INLINE_JAR_BYTES = 20 * 1024 * 1024
DOCUMENT_LIMIT = 8 * 1024 * 1024
SECTION = re.compile(r"^\s*(?:#{1,6}\s+(.+)|((?:제\s*\d+\s*(?:장|절|조)(?:의\s*\d+)?|Article\s+\d+)\b.*))$", re.IGNORECASE)
SYMBOL_TYPES = ("class", "interface", "enum", "exception_class", "constructor", "method")
COMPARISON_LOCK = (0x45434D, 0x564552)


class ComparisonError(ValueError):
    pass


def comparison_mode(before: dict, after: dict) -> str:
    if not before["indexed_at"] or not after["indexed_at"] or any(
        (item.get("metadata") or {}).get("asset_reclassification_pending") for item in (before, after)
    ):
        raise ComparisonError("처리가 완료된 두 버전을 선택해 주세요.")
    if before["parser_type"] == after["parser_type"] == "document":
        return "document"
    if before["parser_type"] == after["parser_type"] == "source_code" and all(
        Path(item["source_filename"]).suffix.lower() == ".jar" for item in (before, after)
    ):
        return "jar"
    raise ComparisonError("일반 문서 두 버전 또는 JAR 두 버전을 선택해 주세요.")


def _paragraphs(text: str) -> dict[tuple[str, int], tuple[str, list[str]]]:
    sections = {("", 1): ("본문", [])}
    current = sections[("", 1)][1]
    occurrences: Counter = Counter()
    paragraph = []
    for line in [*text.splitlines(), ""]:
        heading = SECTION.match(line)
        if (heading or not line.strip()) and paragraph:
            current.append("\n".join(paragraph))
            paragraph.clear()
        if heading:
            title = (heading[1] or heading[2]).strip()
            clause = re.match(r"제\s*\d+\s*(?:장|절|조)(?:의\s*\d+)?|Article\s+\d+", title, re.IGNORECASE)
            key = re.sub(r"\s+", "", clause.group() if clause else title).casefold()
            occurrences[key] += 1
            current = [title]
            sections[(key, occurrences[key])] = (title, current)
        elif line.strip() and line.strip() != "---":
            paragraph.append(line)
    return sections


def _document_text(conn, version: dict) -> str:
    root = get_settings().paths.artifact_root.resolve()
    path = (root / str(version["version_id"]) / "document.md").resolve()
    if path.is_relative_to(root) and path.is_file():
        with path.open("rb") as source:
            raw = source.read(DOCUMENT_LIMIT + 1)
        if len(raw) > DOCUMENT_LIMIT:
            raise ComparisonError("비교할 변환 본문이 8 MiB를 초과합니다.")
        return raw.decode("utf-8-sig")
    rows = conn.execute(
        "SELECT display_content FROM chunks WHERE version_id=%s ORDER BY chunk_seq", (version["version_id"],),
    )
    text = []
    size = 0
    for row in rows:
        part = row["display_content"]
        size += len(part.encode("utf-8")) + 2
        if size > DOCUMENT_LIMIT:
            raise ComparisonError("비교할 저장 본문이 8 MiB를 초과합니다.")
        text.append(part)
    if not text:
        raise ComparisonError("저장된 비교용 본문이 없습니다.")
    return "\n\n".join(text)


def _preview(text: str) -> str:
    return text if len(text) <= PREVIEW_LIMIT else text[:PREVIEW_LIMIT] + "…"


def _report(mode: str, counts: Counter, changes: list[dict], *, incomplete: bool = False) -> dict:
    return {
        "mode": mode, "counts": {key: counts[key] for key in ("added", "removed", "modified")},
        "changes": changes, "truncated": sum(counts.values()) > len(changes), "incomplete": incomplete,
    }


def compare_paragraphs(before: str, after: str) -> dict:
    left, right = _paragraphs(before), _paragraphs(after)
    counts: Counter = Counter()
    changes = []
    for section in dict.fromkeys([*left, *right]):
        before_title, old = left.get(section, ("", []))
        after_title, new = right.get(section, ("", []))
        matcher = SequenceMatcher(None, [" ".join(text.split()) for text in old], [" ".join(text.split()) for text in new])
        for action, i, j, k, end in matcher.get_opcodes():
            if action == "equal":
                continue
            if action == "replace":
                kind = "modified"
            else:
                kind = "added" if action == "insert" else "removed"
            counts[kind] += 1
            if len(changes) < RESULT_LIMIT:
                changes.append({"kind": kind, "title": after_title or before_title, "unit": "문단·조항",
                                "before": _preview("\n\n".join(old[i:j])), "after": _preview("\n\n".join(new[k:end]))})
    return _report("document", counts, changes)


def _symbols(conn, version_id: UUID) -> dict:
    rows = conn.execute(
        """SELECT s.file_path, s.package_name, s.class_name, s.symbol_name, s.symbol_type, s.signature,
                  c.chunk_id, s.start_line, s.end_line, md5(c.display_content) AS body_hash
             FROM code_symbols s JOIN chunks c USING(chunk_id)
            WHERE s.version_id=%s AND s.symbol_type=ANY(%s::text[])
            ORDER BY s.file_path, s.start_line, s.end_line, s.symbol_type, s.symbol_name, c.chunk_id""",
        (version_id, list(SYMBOL_TYPES)),
    )
    groups: dict = {}
    for row in rows:
        member = row["file_path"].split("!/", 1)[-1]
        base = (member, row["package_name"] or "", row["class_name"] or "", row["symbol_type"], row["symbol_name"])
        signature = " ".join((row["signature"] or "").split()) if row["symbol_type"] in ("constructor", "method") else ""
        key = (*base, signature)
        group = groups.setdefault(key, [])
        group.append(row)
    return groups


def compare_symbols(conn, before: dict, after: dict) -> dict:
    left = _symbols(conn, before["version_id"])
    right = _symbols(conn, after["version_id"])
    if not left or not right:
        raise ComparisonError("두 JAR 버전 모두에 저장된 클래스·메서드 색인이 필요합니다.")
    counts: Counter = Counter()
    pairs = []
    for key in sorted(left.keys() | right.keys()):
        old, new = left.get(key, []), right.get(key, [])
        if [row["body_hash"] for row in old] == [row["body_hash"] for row in new]:
            continue
        kind = "modified" if old and new else "removed" if old else "added"
        counts[kind] += 1
        if len(pairs) < RESULT_LIMIT:
            index = next((i for i, (a, b) in enumerate(zip(old, new)) if a["body_hash"] != b["body_hash"]), min(len(old), len(new)))
            pairs.append((key, kind, old[min(index, len(old) - 1)] if old else None,
                          new[min(index, len(new) - 1)] if new else None))
    chunk_ids = list({part["chunk_id"] for _, _, old, new in pairs for part in (old, new) if part})
    snippets = conn.execute(
        "SELECT chunk_id, left(display_content, %s + 1) AS excerpt FROM chunks WHERE chunk_id=ANY(%s::text[])",
        (PREVIEW_LIMIT, chunk_ids),
    ).fetchall() if chunk_ids else []
    excerpts = {row["chunk_id"]: _preview(row["excerpt"]) for row in snippets}
    changes = []
    for key, kind, old, new in pairs:
        member, package, owner, symbol_type, name, signature = key
        is_method = symbol_type in ("constructor", "method")
        title = ".".join(filter(None, (package, owner if is_method else "", name)))
        changes.append({"kind": kind, "title": title, "unit": "메서드" if is_method else "클래스",
                        "path": member, "signature": signature,
                        "before": excerpts.get(old["chunk_id"], "") if old else "",
                        "after": excerpts.get(new["chunk_id"], "") if new else ""})
    incomplete = any((version.get("metadata") or {}).get(key) for version in (before, after)
                     for key in ("ast_fallback_files", "skipped_large_files", "skipped_classes"))
    return _report("jar", counts, changes, incomplete=bool(incomplete))


def _load_pair(conn, asset_id: UUID, before_id: UUID, after_id: UUID) -> tuple[dict, dict]:
    if before_id == after_id:
        raise ComparisonError("서로 다른 두 버전을 선택해 주세요.")
    rows = conn.execute(
        """SELECT v.version_id, v.source_filename, v.source_path, v.indexed_at, v.metadata, t.parser_type
             FROM asset_versions v JOIN assets a USING(asset_id) JOIN asset_types t ON t.code=a.asset_type
            WHERE a.asset_id=%s AND a.deleted_at IS NULL AND v.version_id=ANY(%s::uuid[])""",
        (asset_id, [before_id, after_id]),
    ).fetchall()
    by_id = {row["version_id"]: row for row in rows}
    if len(by_id) != 2:
        raise LookupError("이 문서의 비교 대상 버전을 찾을 수 없습니다.")
    return by_id[before_id], by_id[after_id]


def _large_jar(conn, before: dict, after: dict) -> bool:
    root = get_settings().paths.upload_root.resolve()
    size = 0
    for version in (before, after):
        try:
            path = Path(version["source_path"]).resolve()
            if path.is_relative_to(root):
                size += path.stat().st_size
        except OSError:
            continue
    if size >= INLINE_JAR_BYTES:
        return True
    row = conn.execute(
        """SELECT count(*) AS count FROM (SELECT 1 FROM code_symbols
             WHERE version_id=ANY(%s::uuid[]) AND symbol_type=ANY(%s::text[]) LIMIT %s) symbols""",
        ([before["version_id"], after["version_id"]], list(SYMBOL_TYPES), INLINE_JAR_SYMBOLS),
    ).fetchone()
    return row["count"] >= INLINE_JAR_SYMBOLS


def _queue_comparison(conn, asset_id: UUID, before: dict, after: dict) -> dict:
    pair = (before["version_id"], after["version_id"], before["indexed_at"], after["indexed_at"])
    row = conn.execute(
        """INSERT INTO version_comparisons
               (comparison_id, asset_id, before_version_id, after_version_id, before_indexed_at, after_indexed_at)
             VALUES (%s,%s,%s,%s,%s,%s)
             ON CONFLICT (before_version_id, after_version_id, before_indexed_at, after_indexed_at) DO NOTHING
             RETURNING comparison_id, status, result, error""",
        (uuid4(), asset_id, *pair),
    ).fetchone()
    if row is not None:
        return row
    row = conn.execute(
        """SELECT comparison_id, status, result, error FROM version_comparisons
            WHERE before_version_id=%s AND after_version_id=%s AND before_indexed_at=%s AND after_indexed_at=%s""",
        pair,
    ).fetchone()
    if row["status"] != "failed":
        return row
    retry = conn.execute(
        """UPDATE version_comparisons SET status='queued', error=NULL
            WHERE comparison_id=%s AND status='failed' RETURNING comparison_id, status, result, error""",
        (row["comparison_id"],),
    ).fetchone()
    return retry or {"comparison_id": row["comparison_id"], "status": "queued"}


def start_comparison(asset_id: UUID, before_id: UUID, after_id: UUID) -> dict:
    with connect() as conn:
        before, after = _load_pair(conn, asset_id, before_id, after_id)
        mode = comparison_mode(before, after)
        if mode == "jar" and _large_jar(conn, before, after):
            return _queue_comparison(conn, asset_id, before, after)
        result = (compare_symbols(conn, before, after) if mode == "jar" else
                  compare_paragraphs(_document_text(conn, before), _document_text(conn, after)))
        latest_before, latest_after = _load_pair(conn, asset_id, before_id, after_id)
        if (latest_before["indexed_at"], latest_after["indexed_at"]) != (before["indexed_at"], after["indexed_at"]):
            raise ComparisonError("문서가 다시 처리되었습니다. 비교할 버전을 다시 선택해 주세요.")
        return {"status": "completed", "result": result}


def get_comparison(asset_id: UUID, comparison_id: UUID) -> dict:
    with connect() as conn:
        row = conn.execute(
            """SELECT vc.comparison_id, vc.status, vc.result, vc.error
                 FROM version_comparisons vc JOIN assets a USING(asset_id)
                 JOIN asset_versions b ON b.version_id=vc.before_version_id
                 JOIN asset_versions n ON n.version_id=vc.after_version_id
                WHERE vc.asset_id=%s AND vc.comparison_id=%s AND a.deleted_at IS NULL
                  AND b.indexed_at=vc.before_indexed_at AND n.indexed_at=vc.after_indexed_at
                  AND NOT (b.metadata @> '{"asset_reclassification_pending": true}'::jsonb)
                  AND NOT (n.metadata @> '{"asset_reclassification_pending": true}'::jsonb)""",
            (asset_id, comparison_id),
        ).fetchone()
    if row is None:
        raise LookupError("비교 결과를 찾을 수 없습니다. 문서 버전을 다시 선택해 주세요.")
    return row


def run_next_comparison() -> None:
    """워커 전체에서 대형 비교 한 건만 실행한다. 종료 시 트랜잭션이 되돌아간다."""
    with connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        lock = conn.execute("SELECT pg_try_advisory_xact_lock(%s, %s) AS acquired", COMPARISON_LOCK).fetchone()
        if not lock["acquired"]:
            return
        job = conn.execute(
            """SELECT * FROM version_comparisons WHERE status='queued'
                ORDER BY created_at, comparison_id LIMIT 1 FOR UPDATE""",
        ).fetchone()
        if job is None:
            return
        try:
            with conn.transaction():
                before, after = _load_pair(conn, job["asset_id"], job["before_version_id"], job["after_version_id"])
                if (comparison_mode(before, after) != "jar" or before["indexed_at"] != job["before_indexed_at"]
                        or after["indexed_at"] != job["after_indexed_at"]):
                    raise ComparisonError("문서가 다시 처리되었습니다. 비교할 버전을 다시 선택해 주세요.")
                result = compare_symbols(conn, before, after)
        except (ComparisonError, LookupError) as exc:
            result, error = None, str(exc)
        except Exception:
            logger.exception("Version comparison failed id=%s", job["comparison_id"])
            result, error = None, "버전 비교에 실패했습니다. 잠시 후 다시 시도해 주세요."
        else:
            error = None
        conn.execute(
            "UPDATE version_comparisons SET status=%s, result=%s, error=%s WHERE comparison_id=%s",
            ("failed" if error else "completed", Jsonb(result) if result is not None else None, error, job["comparison_id"]),
        )
