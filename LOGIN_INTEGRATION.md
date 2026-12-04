# `login.py` 사내 EAI 로그인 연동

최종 현행화: 2026-11-18

## 1. 현재 구성

사내 EAI 구현 파일 `login.py`는 현재 프로젝트에 포함하지 않습니다. 추후 운영자가
프로젝트에 추가하면 [`service/login_adapter.py`](service/login_adapter.py)가 인증 활성
상태에서만 모듈을 지연 import하고 `login_call()`을 호출합니다.

```text
POST /api/v1/auth/login
  → service/routes/auth.py
  → service/auth.py (provider=python_module)
  → service/login_adapter.py
  → login.py:login_call(employee_id, password, client_ip)
  → rag.auth_sessions 저장
  → HttpOnly 세션 쿠키 반환
```

`RAG_AUTH_ENABLED=false`이면 `login.py`가 없어도 API와 Worker가 정상 기동하며, 임시
업로더 사용자로 동작합니다.

## 2. login.py 배치 위치와 활성화

기본 모듈명은 `login`이므로 프로젝트 루트에 다음과 같이 배치합니다.

```text
/mnt/appl/ecm-rag/login.py
```

`.env` 설정:

```dotenv
RAG_PROFILE=rockylinux9
RAG_AUTH_ENABLED=true
RAG_AUTH_PYTHON_MODULE=login
RAG_AUTH_ADMIN_EMPLOYEE_IDS=E000001
```

다른 위치에 배치하는 경우 Python import 경로를 지정합니다.

```dotenv
RAG_AUTH_PYTHON_MODULE=company.auth.login
```

인증을 다시 비활성화할 때는 다음 한 줄만 변경하고 서비스를 재시작합니다.

```dotenv
RAG_AUTH_ENABLED=false
```

## 3. login_call 계약

함수 시그니처:

```python
def login_call(employee_id: str, password: str, client_ip: str):
    ...
```

FastAPI가 로그인 후 이름과 부서를 표시해야 하므로 Boolean `True`만 반환해서는 안 됩니다.
성공 시 기존 `LoginVO` 객체 또는 아래와 같은 dict를 반환합니다.

```python
return {
    "tr_error_code": "00000000",
    "zzul0002_vo": {
        "return_type": "OK",
        "return_msg": "로그인 되었습니다.",
        "user_vo": {
            "user_id": "E000001",
            "user_name": "오승종",
            "dept_name": "아키텍쳐팀",
            "up_dept_name": "ACS센터",
        },
    },
}
```

어댑터는 다음 반환 형태를 모두 지원합니다.

- `LoginVO.zzul0002_vo.user_vo` dataclass/객체
- 위와 동일한 중첩 dict
- Java getter 형식: `getZzul0002VO()`, `getUserVO()`, `getUserId()` 등
- 이미 변환된 `EmployeeIdentity`

`False` 또는 `None`은 인증 실패로 처리합니다. `True`만 반환하면 사용자정보가 없으므로
HTTP `502`로 처리합니다.

## 4. 성공 판정과 필드 매핑

로그인 성공 여부는 다음 값으로 판단합니다.

```text
return_type == "OK"
```

| EAI 응답 | ECM-RAG 세션 |
|---|---|
| `user_id` | `employee_id`, `user_id` |
| `user_name` | `employee_name` |
| `dept_name` | `department` |
| `up_dept_name` | `upper_department` |

화면 표시 형식:

```text
오승종 (E000001) / 아키텍쳐팀 / ACS센터
```

## 5. 실패 처리와 로그

`return_type != "OK"`이면 클라이언트에는 내부 EAI 메시지를 노출하지 않고 HTTP `401`과
일반화된 오류만 반환합니다.

```text
사번 또는 비밀번호가 올바르지 않습니다
```

서버 로그에는 운영 확인을 위해 다음 값을 남깁니다.

- `tr_error_code`
- `return_type`
- `return_msg`
- 요청 사번

비밀번호와 암호화 결과는 로그에 남기지 않습니다. `login.py` 로딩 실패, 함수 누락 또는
호출 예외는 HTTP `503`으로 반환합니다.

## 6. 권한과 세션

EAI는 신원 확인만 담당합니다. 로그인 성공 후 애플리케이션 권한은 PostgreSQL
`user_access_roles`에서 결정합니다.

- 명시적 권한 없음: `uploader`
- 등록 권한: `viewer`, `uploader`, `admin`
- `RAG_AUTH_ADMIN_EMPLOYEE_IDS`에 포함: `admin`

세션 토큰은 원문이 아닌 SHA-256 해시로 `rag.auth_sessions`에 저장되고 브라우저에는
HttpOnly 쿠키로 전달됩니다.

## 7. 확인 절차

```http
POST /api/v1/auth/login
Content-Type: application/json

{
  "employee_id": "E000001",
  "password": "사용자 입력 비밀번호"
}
```

정상 응답 예시:

```json
{
  "employee_id": "E000001",
  "user_id": "E000001",
  "employee_name": "오승종",
  "department": "아키텍쳐팀",
  "upper_department": "ACS센터",
  "email": "",
  "roles": ["uploader"],
  "authentication_enabled": true,
  "temporary_access": false
}
```

확인 항목:

1. 인증 비활성 상태에서 `login.py` 없이 정상 기동되는지 확인
2. 인증 활성 후 `login_call()`에 사번·비밀번호·클라이언트 IP가 전달되는지 확인
3. `/api/v1/auth/me`에서 네 개 EAI 사용자 필드가 일치하는지 확인
4. 잘못된 비밀번호가 HTTP `401`인지 확인
5. `login.py` 누락 또는 호출 장애가 HTTP `503`인지 확인
6. 비밀번호와 암호화 결과가 API 로그와 DB에 남지 않는지 확인
