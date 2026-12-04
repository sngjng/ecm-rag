"""추후 배치할 login.py의 응답과 FastAPI 사원정보 매핑 회귀 테스트."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from service import login_adapter
from service.login_adapter import (
    _identity_from_login_result,
    authenticate_with_login_module,
)
from service.routes.auth import _public_employee


@dataclass
class UserVO:
    user_id: str
    user_name: str
    dept_name: str
    up_dept_name: str


@dataclass
class ZZUL0002VO:
    return_type: str
    return_msg: str
    user_vo: UserVO | None


@dataclass
class LoginVO:
    tr_error_code: str
    zzul0002_vo: ZZUL0002VO


NORMAL_LOGIN_RESULT = LoginVO(
    tr_error_code="00000000",
    zzul0002_vo=ZZUL0002VO(
        return_type="OK",
        return_msg="로그인 되었습니다.",
        user_vo=UserVO(
            user_id="E000001",
            user_name="오승종",
            dept_name="아키텍쳐팀",
            up_dept_name="ACS센터",
        ),
    ),
)


def test_login_vo_response_maps_to_screen_identity():
    identity = _identity_from_login_result(NORMAL_LOGIN_RESULT, "E000001")

    assert identity.employee_id == "E000001"
    assert identity.user_id == "E000001"
    assert identity.employee_name == "오승종"
    assert identity.department == "아키텍쳐팀"
    assert identity.upper_department == "ACS센터"
    assert identity.roles == ["uploader"]


def test_external_login_call_receives_credentials_and_client_ip(monkeypatch):
    calls = []
    module = ModuleType("company_login_for_test")

    def login_call(employee_id: str, password: str, client_ip: str):
        calls.append((employee_id, password, client_ip))
        return NORMAL_LOGIN_RESULT

    module.login_call = login_call
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(
        login_adapter,
        "get_settings",
        lambda: SimpleNamespace(
            security=SimpleNamespace(
                authentication=SimpleNamespace(python_module_name=module.__name__)
            )
        ),
    )

    identity = authenticate_with_login_module("E000001", "secret", "192.0.2.10")

    assert calls == [("E000001", "secret", "192.0.2.10")]
    assert identity.employee_name == "오승종"


def test_boolean_success_is_rejected_because_identity_is_missing():
    with pytest.raises(HTTPException) as error:
        _identity_from_login_result(True, "E000001")

    assert error.value.status_code == 502


def test_eai_rejected_response_returns_401_and_logs_message(caplog):
    result = LoginVO(
        tr_error_code="00000000",
        zzul0002_vo=ZZUL0002VO(
            return_type="FAIL",
            return_msg="비밀번호가 올바르지 않습니다.",
            user_vo=None,
        ),
    )

    with pytest.raises(HTTPException) as error:
        _identity_from_login_result(result, "E000001")

    assert error.value.status_code == 401
    assert "return_type=FAIL" in caplog.text
    assert "return_message=비밀번호가 올바르지 않습니다." in caplog.text
    assert "employee_id=E000001" in caplog.text


def test_eai_transaction_failure_logs_error_code(caplog):
    result = LoginVO(
        tr_error_code="EAI10001",
        zzul0002_vo=ZZUL0002VO(
            return_type="FAIL",
            return_msg="EAI 연결 처리에 실패했습니다.",
            user_vo=None,
        ),
    )

    with pytest.raises(HTTPException) as error:
        _identity_from_login_result(result, "E000001")

    assert error.value.status_code == 401
    assert "transaction_code=EAI10001" in caplog.text
    assert "return_message=EAI 연결 처리에 실패했습니다." in caplog.text


@patch("service.routes.auth.get_settings")
def test_identity_is_exposed_as_expected_login_response(settings):
    settings.return_value = SimpleNamespace(
        security=SimpleNamespace(authentication=SimpleNamespace(enabled=True))
    )
    session = {
        "employee_id": "E000001",
        "user_id": "E000001",
        "employee_name": "오승종",
        "department": "아키텍쳐팀",
        "upper_department": "ACS센터",
        "email": "",
        "roles": ["uploader"],
    }

    assert _public_employee(session) == {
        "employee_id": "E000001",
        "user_id": "E000001",
        "employee_name": "오승종",
        "department": "아키텍쳐팀",
        "upper_department": "ACS센터",
        "email": "",
        "roles": ["uploader"],
        "authentication_enabled": True,
        "temporary_access": False,
    }
