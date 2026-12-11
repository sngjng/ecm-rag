"""파일 접수와 처리 작업 HTTP API.

업로드 요청 안에서는 다음 일만 수행한다.

1. 자산 유형·확장자·경로·크기를 검증한다.
2. 원본을 서버의 격리된 업로드 디렉터리에 저장하고 기존 문서 후보를 판별한다.
3. 후보가 있으면 사용자 확인을 요청하고, 확정된 등록 방식으로 처리한다.
4. Asset/Version과 PostgreSQL ingestion job을 하나의 트랜잭션으로 등록한다.

DRM, 파싱, 청킹, 임베딩은 응답 이후 별도 ``service.worker`` 프로세스가 수행한다.
따라서 업로드 성공 응답은 처리 완료(200)가 아니라 작업 접수(202)를 의미한다.
인증 비활성 기간에도 공통 ``authorize``가 임시 사용자 정보를 제공하므로 감사 이력의
필수 사원정보 컬럼은 비워 두지 않는다.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from psycopg.errors import UniqueViolation
from service.auth import normalize_client_ip
from service.config import get_settings
from service.dependencies import authorize_uploader
from service.repositories import asset_types, assets, jobs
from service.schemas import AssetCreate


router = APIRouter(
    prefix="/ingestion", tags=["ingestion"], dependencies=[Depends(authorize_uploader)]
)


@router.get("/asset-types")
def list_upload_asset_types():
    allowed = get_settings().ingestion.allowed_extensions
    return {"items": [
        {**row, "extensions": allowed[row["parser_type"]]}
        for row in asset_types.list_types() if allowed.get(row["parser_type"])
    ]}


@router.post("/uploads", status_code=status.HTTP_202_ACCEPTED)
async def upload(
    request: Request,
    file: UploadFile = File(...), asset_type: str = Form(...), asset_id: str = Form(""),
    subtype: str = Form("general"), title: str = Form(""), vendor: str = Form(""),
    product: str = Form(""), system_name: str = Form(""), service_name: str = Form(""),
    component: str = Form(""), owner_org: str = Form(""), incident_occurred_on: date | None = Form(None),
    security_level: str = Form("internal"), version_label: str = Form("1"),
    lifecycle_status: str = Form(""), is_current: bool = Form(True),
    repository: str = Form(""), branch: str = Form(""), logical_path: str = Form(""),
    duplicate_action: str = Form("check"), confirmed_asset_id: str = Form(""),
    confirmed_similar_version_id: UUID | None = Form(None),
    replace_version_ids: list[UUID] | None = Form(None),
    use_uploader_department: bool = Form(False),
    current_user: dict = Depends(authorize_uploader),
):
    """원본 파일을 저장하고 비동기 처리 작업을 등록한다.

    기본 요청(``duplicate_action=check``)에서 기존 문서 후보가 발견되면 DB에 등록하지
    않고 409와 후보 목록을 반환한다. 사용자가 확인하면 신규 자산 또는 기존 자산의 새
    버전으로 등록한다. ``asset_id``는 기존 API 호환용이며 업로드 화면에서는
    사용자가 직접 입력하지 않는다.
    """
    settings = get_settings()
    if jobs.count_pending_jobs() >= settings.ingestion.max_pending_jobs:
        await file.close()
        raise HTTPException(
            status_code=429,
            detail="처리 대기 작업이 많습니다. 잠시 후 다시 시도해 주세요.",
            headers={"Retry-After": str(max(1, int(settings.worker.poll_seconds)))},
        )
    lifecycle_status = lifecycle_status or settings.ingestion.default_lifecycle_status
    if duplicate_action not in {"check", "new_asset", "new_version", "confirm_similar", "new_similar_version"}:
        raise HTTPException(422, "duplicate_action이 올바르지 않습니다")
    similar_version = duplicate_action == "new_similar_version"
    if duplicate_action in {"new_version", "new_similar_version"} and not confirmed_asset_id:
        raise HTTPException(422, "새 버전 등록에는 confirmed_asset_id가 필요합니다")
    if similar_version and (confirmed_similar_version_id is None or asset_id):
        raise HTTPException(422, "유사 문서에서 선택한 버전 정보가 필요합니다")
    if not similar_version and confirmed_similar_version_id is not None:
        raise HTTPException(422, "유사 문서의 새 버전 등록에서만 대상 버전을 지정할 수 있습니다")
    if (replace_version_ids and duplicate_action != "confirm_similar") or (asset_id and duplicate_action == "confirm_similar"):
        raise HTTPException(422, "유사 문서 신규 등록에서만 삭제 대상을 지정할 수 있습니다")

    # 자산 유형별 허용 확장자는 YAML에서 관리한다. 브라우저 accept 속성은 편의 기능일
    # 뿐이므로 서버에서 반드시 다시 검증한다.
    suffix = Path(file.filename or "").suffix.lower()
    allowed = settings.ingestion.allowed_extensions
    upload_type = asset_types.get_active_type(asset_type)
    if not upload_type or suffix not in allowed.get(upload_type["parser_type"], ()):
        raise HTTPException(422, "허용하지 않은 자산 유형/확장자 조합")
    if incident_occurred_on and upload_type["parser_type"] != "incident":
        raise HTTPException(422, "장애 발생일은 장애 사례 유형에서 입력할 수 있습니다")
    if lifecycle_status not in {"draft", "approved", "obsolete"}:
        raise HTTPException(422, "lifecycle_status가 올바르지 않습니다")
    if upload_type["parser_type"] == "source_code" and not repository.strip():
        raise HTTPException(422, "소스코드는 repository가 필요합니다")

    # logical_path는 검색 결과에 표시할 논리 경로다. 절대경로나 상위 디렉터리 이동을
    # 허용하면 저장소 경계 밖 경로가 노출될 수 있으므로 안전한 상대경로만 받는다.
    if logical_path and (
        logical_path.startswith("/") or ".." in Path(logical_path).parts or "\\" in logical_path
    ):
        raise HTTPException(422, "logical_path는 안전한 상대 경로만 허용합니다")

    # 클라이언트가 보낸 전체 경로는 버리고 basename만 사용한다. 운영체제에서 의미가
    # 달라질 수 있는 문자는 '_'로 치환하고 파일명 길이도 제한한다.
    name = re.sub(r"[^\w.\-가-힣]", "_", Path(file.filename or "upload").name)
    if len(name) > 160 and suffix:
        name = name[:160 - len(suffix)] + name[-len(suffix):]
    else:
        name = name[:160]
    if not name or name.startswith("."):
        raise HTTPException(422, "파일명이 올바르지 않습니다")
    settings.paths.upload_root.mkdir(parents=True, exist_ok=True)
    # 업로드마다 UUID 디렉터리를 사용해 동일 파일명 충돌과 다른 요청 간 접근을 막는다.
    directory = settings.paths.upload_root / str(uuid4())
    directory.mkdir(mode=0o700)
    target = directory / name
    digest, size = hashlib.sha256(), 0
    created_asset_id: UUID | None = None
    upload_lock = None

    def cleanup_upload() -> None:
        """DB 등록 전후 오류가 발생했을 때 파일과 신규 Asset을 보상 정리한다."""
        target.unlink(missing_ok=True)
        try:
            directory.rmdir()
        except OSError:
            pass
        if created_asset_id:
            try:
                assets.soft_delete_asset(created_asset_id)
            except Exception:
                # 원래 업로드 오류를 보존한다. DB 장애 정리는 운영 로그/점검에서 처리한다.
                pass

    try:
        # 스트리밍 저장으로 요청 파일 전체를 메모리에 올리지 않는다. 읽으면서 SHA-256과
        # 크기를 계산해 중복 버전 판별 및 무결성 추적에 사용한다.
        with target.open("xb") as handle:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > settings.server.max_upload_mb * 1024 * 1024:
                    raise HTTPException(413, "용량 제한 초과")
                digest.update(chunk)
                handle.write(chunk)
        if size == 0:
            raise HTTPException(422, "빈 파일")
        digest_value = digest.hexdigest()
        resolved_title = title or name

        # 여러 API 프로세스가 같은 파일을 동시에 등록하려는 경우 DB session lock으로
        # 한 요청만 통과시킨다. 기다리게 하지 않고 409를 반환해 worker 고갈을 막는다.
        upload_lock = assets.try_acquire_upload_lock(digest_value)
        if upload_lock is None:
            raise HTTPException(
                status_code=409,
                detail="동일한 파일의 등록 요청이 처리 중입니다. 잠시 후 다시 시도해 주세요.",
                headers={"Retry-After": "2"},
            )

        # 동일 바이트의 이전 작업이 실패했거나 아직 진행 중이면 새 Asset/Version을
        # 만들지 않는다. 실패 작업은 기존 원본으로 재접수하고, 대기·처리 중 작업은
        # 같은 job_id를 돌려줘 화면이 기존 작업을 계속 추적하게 한다. completed일 때만
        # 아래의 일반 중복 확인 흐름으로 진행한다.
        exact_job = assets.find_exact_content_job(asset_type, digest_value)
        if duplicate_action == "check" and exact_job and exact_job["status"] != "completed":
            was_retried = False
            if exact_job["status"] in {"failed", "cancelled"}:
                resumed = jobs.retry_job(exact_job["job_id"])
                if resumed:
                    exact_job["status"] = resumed["status"]
                    was_retried = True
            if exact_job["status"] in {"queued", "processing"}:
                cleanup_upload()
                return {
                    "asset_id": exact_job["asset_id"],
                    "version_id": exact_job["version_id"],
                    "job_id": exact_job["job_id"],
                    "status": exact_job["status"],
                    "size": size,
                    "reused_existing_upload": True,
                    "message": (
                        "기존 실패 작업을 재접수했습니다."
                        if was_retried
                        else "동일 원본의 기존 처리 작업을 계속 확인합니다."
                    ),
                }

        # 사용자가 UUID를 직접 입력하지 않아도 되도록 서버가 파일 해시·파일명·제목을
        # 비교해 기존 Asset 후보를 찾는다. 후보가 있어도 자동 병합하지 않고 파일을
        # 정리한 뒤 409 응답으로 사용자 확인을 요청한다.
        duplicate_settings = settings.ingestion.duplicate_detection
        candidates = []
        if duplicate_settings.enabled and not asset_id:
            candidates = assets.find_duplicate_candidates(
                asset_type=asset_type,
                title=resolved_title,
                source_filename=name,
                sha256=digest_value,
                system_name=system_name,
                service_name=service_name,
                repository=repository,
                logical_path=logical_path,
                limit=duplicate_settings.max_candidates,
            )

        if duplicate_action in {"check", "confirm_similar", "new_similar_version"} and candidates:
            cleanup_upload()
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content=jsonable_encoder({
                    "status": "confirmation_required",
                    "code": "duplicate_confirmation_required",
                    "message": "기존 문서 후보가 발견되었습니다. 등록 방식을 확인해 주세요.",
                    "candidates": candidates,
                }),
            )

        replace_versions = {}
        if not asset_id and not candidates and duplicate_action in {"check", "confirm_similar", "new_similar_version"}:
            similar = assets.find_similar_filenames(
                name, duplicate_settings.max_candidates,
            ) if duplicate_settings.enabled else []
            if duplicate_action == "check" and similar:
                cleanup_upload()
                return JSONResponse(
                    status_code=status.HTTP_409_CONFLICT,
                    content=jsonable_encoder({
                        "status": "confirmation_required",
                        "code": "similar_filename_confirmation_required",
                        "message": "기 등록된 문서 중 유사하다고 판단되는 문서 리스트 입니다.",
                        "candidates": similar,
                    }),
                )
            available = {item["current_version_id"]: item["asset_id"] for item in similar}
            if similar_version:
                selected_similar_asset = available.get(confirmed_similar_version_id)
                if selected_similar_asset is None or str(selected_similar_asset) != confirmed_asset_id:
                    raise HTTPException(409, "선택한 문서의 버전이 변경되었습니다. 유사 문서를 다시 확인해 주세요.")
            else:
                requested = set(replace_version_ids or [])
                if not requested.issubset(available):
                    raise HTTPException(409, "삭제 대상이 변경되었습니다. 유사 문서를 다시 확인해 주세요.")
                replace_versions = {available[version_id]: version_id for version_id in requested}

        # 새 버전 선택은 직전 후보 목록 안의 Asset에만 허용한다. 확인 화면을 우회해
        # 임의 Asset UUID에 버전을 연결하는 요청을 차단한다.
        selected_asset_id = confirmed_asset_id if duplicate_action in {"new_version", "new_similar_version"} else asset_id
        if duplicate_action == "new_version":
            candidate_by_id = {str(item["asset_id"]): item for item in candidates}
            selected = candidate_by_id.get(confirmed_asset_id)
            if not selected:
                raise HTTPException(409, "확인한 기존 문서 후보를 다시 찾을 수 없습니다")
            if selected["asset_type"] != asset_type:
                raise HTTPException(409, "같은 자산유형의 문서만 새 버전으로 등록할 수 있습니다")
            if selected["exact_content"]:
                raise HTTPException(409, "선택한 기존 문서에 동일한 파일 내용이 이미 등록되어 있습니다")

        if selected_asset_id:
            # 기존 Asset의 새 버전 등록 경로. UUID, 존재 여부, 자산 유형 일치를 확인한다.
            try:
                resolved_asset_id = UUID(selected_asset_id)
            except ValueError as exc:
                raise HTTPException(422, "asset_id 형식이 올바르지 않습니다") from exc
            existing = assets.get_asset(resolved_asset_id)
            if not existing:
                raise HTTPException(404, "asset을 찾을 수 없습니다")
            if existing["asset_type"] != asset_type:
                raise HTTPException(409, "기존 asset_type과 업로드 유형이 다릅니다")
        else:
            # 신규 Asset 경로. 파일 저장이 끝난 후 메타데이터 원장을 만든다.
            if (
                use_uploader_department
                and not owner_org.strip()
                and not current_user.get("temporary_access")
            ):
                owner_org = (current_user.get("department") or "").strip()[:200]
            created = assets.create_asset(AssetCreate(
                asset_type=asset_type, subtype=subtype, title=resolved_title,
                vendor=vendor or None, product=product or None,
                system_name=system_name or None, service_name=service_name or None,
                component=component or None, owner_org=owner_org or None,
                security_level=security_level,
            ))
            resolved_asset_id = created["asset_id"]
            created_asset_id = resolved_asset_id
        # Version과 queue row는 repository의 단일 DB 트랜잭션으로 생성한다. 둘 중 하나가
        # 실패하면 모두 rollback되어 고아 Version/Job이 남지 않는다.
        version, job = assets.create_version_and_job(
            asset_id=resolved_asset_id, version_label=version_label, source_filename=name,
            source_path=str(target), sha256=digest_value, incident_occurred_on=incident_occurred_on,
            lifecycle_status=lifecycle_status, is_current=is_current,
            effective_from=None, effective_to=None, repository=repository, branch=branch,
            logical_path=logical_path, max_attempts=settings.worker.max_attempts,
            audit_action="new_version" if selected_asset_id else "new_asset",
            employee_id=current_user["employee_id"],
            employee_name=current_user["employee_name"],
            department=current_user.get("department") or "",
            upper_department=current_user.get("upper_department") or "",
            client_ip=normalize_client_ip(request.client.host if request.client else None),
            user_agent=request.headers.get("user-agent", "")[:500] or None,
            **({"replace_versions": replace_versions} if replace_versions else {}),
            **({"similar_base_version": confirmed_similar_version_id, "expected_asset_type": asset_type} if similar_version else {}),
        )
        return {"asset_id": resolved_asset_id, "version_id": version["version_id"],
                "job_id": job["job_id"], "status": job["status"], "size": size}
    except (assets.InactiveAssetTypeError, assets.SimilarUploadConflict) as exc:
        cleanup_upload()
        raise HTTPException(409, str(exc)) from exc
    except UniqueViolation as exc:
        # 같은 Asset에 동일 SHA-256 원본이 이미 있으면 중복 버전으로 판단한다.
        cleanup_upload()
        raise HTTPException(409, "동일한 원본 파일 버전이 이미 등록되어 있습니다") from exc
    except Exception:
        cleanup_upload()
        raise
    finally:
        if upload_lock is not None:
            assets.release_upload_lock(upload_lock)
        await file.close()


@router.get("/jobs/{job_id}")
def get_job(job_id: UUID):
    """화면 polling용 작업 상태 조회. 내부 파일경로와 worker lease 정보는 숨긴다."""
    result = jobs.get_job(job_id)
    if not result:
        raise HTTPException(404, "처리 작업을 찾을 수 없습니다")
    hidden = {"source_path", "worker_id", "locked_at", "heartbeat_at"}
    response = {key: value for key, value in result.items() if key not in hidden}
    report = result.get("report") or {}
    default_stage = {
        "queued": "queued",
        "processing": "preparing",
        "completed": "completed",
        "failed": "failed",
        "cancelled": "cancelled",
    }.get(result["status"], result["status"])
    response["processing_stage"] = report.get("processing_stage", default_stage)
    # 화면이 report 내부 구조를 알 필요 없이 현재 작업 설명과 진행량을 표시하게 한다.
    response["progress_detail"] = report.get("progress_detail")
    response["processed_items"] = report.get("processed_items")
    response["total_items"] = report.get("total_items")
    return response


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_job(job_id: UUID):
    """최종 failed/cancelled 작업을 queued 상태와 시도 횟수 0으로 되돌린다."""
    result = jobs.retry_job(job_id)
    if not result:
        raise HTTPException(409, "실패 또는 취소된 작업만 재시도할 수 있습니다")
    return {"job_id": result["job_id"], "status": result["status"]}
