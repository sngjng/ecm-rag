"""추후 배치할 사내 ``login.py``와 FastAPI 인증 계층을 연결한다.

인증이 비활성화된 동안에는 이 모듈도 외부 ``login.py``도 호출되지 않는다. 인증을
활성화하면 설정된 Python 모듈을 지연 import하고 ``login_call(사번, 비밀번호, IP)``의
반환값을 애플리케이션 공통 ``EmployeeIdentity``로 변환한다.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException

from service.config import get_settings
from service.schemas import EmployeeIdentity

logger = logging.getLogger(__name__)


def _read(target: Any, *names: str) -> Any:
    """dict, dataclass, Java getter 형식에서 첫 번째로 존재하는 값을 읽는다."""
    if target is None:
        return None
    for name in names:
        if isinstance(target, dict) and name in target:
            return target[name]
        value = getattr(target, name, None)
        if callable(value):
            return value()
        if value is not None:
            return value
    return None


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _identity_from_login_result(result: Any, requested_employee_id: str) -> EmployeeIdentity:
    """사용자 ``login.py``의 dict/VO 응답을 화면과 세션에서 쓰는 정보로 변환한다.

    권장 반환 구조는 ``LoginVO.zzul0002_vo.user_vo``이며, 동일 필드를 평탄한 dict로
    반환해도 된다. Boolean ``True``만으로는 이름과 부서정보를 만들 수 없어 502로
    처리한다.
    """
    if isinstance(result, EmployeeIdentity):
        return result
    if result is False or result is None:
        raise HTTPException(401, "사번 또는 비밀번호가 올바르지 않습니다")
    if result is True:
        raise HTTPException(
            502,
            "login.py의 login_call이 사용자정보 없이 성공 여부만 반환했습니다",
        )

    response = _read(
        result,
        "zzul0002_vo",
        "zzul0002VO",
        "zzul0002Vo",
        "getZzul0002VO",
    ) or result
    user = _read(response, "user_vo", "userVO", "userVo", "getUserVO") or response

    transaction_error_code = _text(
        _read(
            result,
            "tr_error_code",
            "trErrorCode",
            "transaction_error_code",
            "getTrErrorCode",
        )
    )
    return_type = _text(
        _read(response, "return_type", "returnType", "getReturnType")
    )
    return_message = _text(
        _read(response, "return_msg", "returnMsg", "return_message", "getReturnMsg")
    )
    user_id = _text(_read(user, "user_id", "userId", "getUserId"))

    # 실제 EAI 계약에 따라 로그인 성공 여부는 return_type='OK'로 판단한다.
    if return_type != "OK":
        if transaction_error_code and transaction_error_code != "00000000":
            logger.error(
                "EAI login rejected transaction_code=%s return_type=%s "
                "return_message=%s employee_id=%s",
                transaction_error_code,
                return_type or "unknown",
                return_message,
                user_id or requested_employee_id,
            )
        else:
            logger.error(
                "EAI login rejected return_type=%s return_message=%s employee_id=%s",
                return_type or "unknown",
                return_message,
                user_id or requested_employee_id,
            )
        raise HTTPException(401, "사번 또는 비밀번호가 올바르지 않습니다")

    user_name = _text(_read(user, "user_name", "userName", "getUserName"))
    department = _text(_read(user, "dept_name", "deptName", "getDeptName"))
    upper_department = _text(
        _read(user, "up_dept_name", "upDeptName", "getUpDeptName")
    )
    if not user_id or not user_name:
        logger.error(
            "login.py response missing identity employee_id=%s "
            "user_id_present=%s user_name_present=%s",
            requested_employee_id,
            bool(user_id),
            bool(user_name),
        )
        raise HTTPException(502, "사내 로그인 응답에 필수 사원정보가 없습니다")

    return EmployeeIdentity(
        employee_id=user_id,
        user_id=user_id,
        employee_name=user_name,
        department=department,
        upper_department=upper_department,
        roles=["uploader"],
    )


def _load_login_call() -> Callable[[str, str, str], Any]:
    """환경변수로 선택한 외부 로그인 모듈에서 login_call을 지연 로딩한다."""
    module_name = get_settings().security.authentication.python_module_name.strip()
    if not module_name:
        raise HTTPException(503, "사내 로그인 Python 모듈이 설정되지 않았습니다")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        logger.error(
            "login Python module not found module=%s missing=%s",
            module_name,
            exc.name,
        )
        raise HTTPException(503, "사내 로그인 모듈이 준비되지 않았습니다") from exc
    except Exception as exc:
        logger.exception("login Python module load failed module=%s", module_name)
        raise HTTPException(503, "사내 로그인 모듈을 불러올 수 없습니다") from exc

    login_call = getattr(module, "login_call", None)
    if not callable(login_call):
        raise HTTPException(503, "사내 로그인 모듈에 login_call 함수가 없습니다")
    return login_call


def authenticate_with_login_module(
    employee_id: str,
    password: str,
    client_ip: str | None,
) -> EmployeeIdentity:
    """외부 login_call을 실행하고 세션에 저장할 사원정보를 반환한다."""
    login_call = _load_login_call()
    try:
        result = login_call(employee_id, password, client_ip or "127.0.0.1")
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(
            "login_call failed employee_id=%s error_type=%s",
            employee_id,
            type(exc).__name__,
        )
        raise HTTPException(503, "사내 로그인 시스템을 호출할 수 없습니다") from exc
    return _identity_from_login_result(result, employee_id)
