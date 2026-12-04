"""장애 해결 가이드 공용 출력 템플릿 repository."""
from __future__ import annotations

from typing import Any
from uuid import uuid4

from service.db import connect

TEMPLATE_KEY = "incident_resolution_guide"


def get_template(template_key: str = TEMPLATE_KEY) -> dict[str, Any] | None:
    """선택한 템플릿을 조회한다. 키가 없으면 기존 공용 템플릿을 조회한다."""
    with connect() as conn:
        return conn.execute(
            """SELECT template_key, content, updated_by, updated_at
                 FROM response_templates
                WHERE template_key=%s""",
            (template_key,),
        ).fetchone()


def list_templates() -> list[dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """SELECT template_key, name, content, updated_by, updated_at
                 FROM response_templates
                ORDER BY (template_key=%s) DESC, name, template_key""",
            (TEMPLATE_KEY,),
        ).fetchall()


def create_named_template(name: str, content: str, employee_id: str) -> dict[str, Any]:
    with connect() as conn:
        return conn.execute(
            """INSERT INTO response_templates(template_key, name, content, updated_by)
               VALUES (%s, %s, %s, %s)
               RETURNING template_key, name, content, updated_by, updated_at""",
            (str(uuid4()), name, content, employee_id),
        ).fetchone()


def update_named_template(
    template_key: str, name: str, content: str, employee_id: str,
) -> dict[str, Any] | None:
    with connect() as conn:
        return conn.execute(
            """UPDATE response_templates
                  SET name=%s, content=%s, updated_by=%s, updated_at=now()
                WHERE template_key=%s
                RETURNING template_key, name, content, updated_by, updated_at""",
            (name, content, employee_id, template_key),
        ).fetchone()


def update_template(content: str, employee_id: str) -> dict[str, Any]:
    """관리자 수정 내용을 저장하고 최종 값을 반환한다."""
    with connect() as conn:
        return conn.execute(
            """INSERT INTO response_templates(template_key, content, updated_by, updated_at)
               VALUES (%s, %s, %s, now())
               ON CONFLICT (template_key) DO UPDATE
                 SET content=excluded.content,
                     updated_by=excluded.updated_by,
                     updated_at=excluded.updated_at
               RETURNING template_key, content, updated_by, updated_at""",
            (TEMPLATE_KEY, content, employee_id),
        ).fetchone()
