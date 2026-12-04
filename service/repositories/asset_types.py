"""업로드 분류 목록과 각 분류의 파일 처리 방식을 관리한다."""
from uuid import uuid4

from service.db import connect


def list_types(*, include_archived: bool = False) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """SELECT code, label, parser_type, archived_at FROM asset_types
               WHERE (%s OR archived_at IS NULL)
               ORDER BY archived_at IS NOT NULL,
                 array_position(ARRAY['document','incident','error_trace','source_code'], code), label, code""",
            (include_archived,),
        ).fetchall()


def get_active_type(code: str) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "SELECT code, label, parser_type FROM asset_types WHERE code=%s AND archived_at IS NULL",
            (code,),
        ).fetchone()


def create_type(label: str, parser_type: str) -> dict:
    with connect() as conn:
        return conn.execute(
            "INSERT INTO asset_types (code, label, parser_type) VALUES (%s,%s,%s) RETURNING *",
            (f"type_{uuid4().hex}", label, parser_type),
        ).fetchone()


def rename_type(code: str, label: str) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "UPDATE asset_types SET label=%s WHERE code=%s AND archived_at IS NULL RETURNING *",
            (label, code),
        ).fetchone()


def archive_type(code: str) -> bool:
    with connect() as conn:
        return conn.execute(
            "UPDATE asset_types SET archived_at=now() WHERE code=%s AND archived_at IS NULL RETURNING code",
            (code,),
        ).fetchone() is not None
