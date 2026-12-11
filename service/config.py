"""단일 Profile YAML 기반 애플리케이션 설정 로더.

``RAG_PROFILE``로 ``config/profiles/<profile>.yaml`` 하나를 선택한 뒤
`${ENV_NAME}` 또는 `${ENV_NAME:-default}` 표현식만 환경 변수로 치환한다. 공통 YAML과
profile을 병합하지 않으므로 최종 설정의 출처가 선택된 파일 하나로 명확하다.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[1]
PROFILE_DIR = ROOT / "config" / "profiles"
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RuntimeSettings(SettingsModel):
    environment: str = "local"
    os: str = "unknown"
    python: str = "3.11"


class ServerSettings(SettingsModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8300, ge=1, le=65535)
    api_prefix: str = "/api/v1"
    docs_enabled: bool = False
    workers: int = Field(default=2, ge=1, le=32)
    limit_concurrency: int = Field(default=100, ge=1, le=10000)
    backlog: int = Field(default=256, ge=1, le=65535)
    max_upload_mb: int = Field(default=10, ge=1)

    @field_validator("api_prefix")
    @classmethod
    def normalize_prefix(cls, value: str) -> str:
        value = "/" + value.strip("/")
        return "" if value == "/" else value


class PathSettings(SettingsModel):
    upload_root: Path = Path("artifacts/uploads")
    artifact_root: Path = Path("artifacts/processed")
    web_root: Path = Path("web")


class VectorStoreSettings(SettingsModel):
    provider: Literal["pgvector"] = "pgvector"
    distance_metric: Literal["cosine"] = "cosine"
    hnsw_ef_search: int = Field(default=100, ge=1)


class DatabasePoolSettings(SettingsModel):
    """프로세스별 PostgreSQL 동기 연결 풀 정책."""

    min_size: int = Field(default=0, ge=0, le=100)
    max_size: int = Field(default=10, ge=1, le=100)
    acquire_timeout_seconds: float = Field(default=10.0, gt=0)
    max_idle_seconds: float = Field(default=300.0, gt=0)
    max_lifetime_seconds: float = Field(default=3600.0, gt=0)

    @model_validator(mode="after")
    def validate_sizes(self) -> DatabasePoolSettings:
        if self.min_size > self.max_size:
            raise ValueError("database.pool.min_size는 max_size보다 클 수 없습니다")
        return self


class DatabaseSettings(SettingsModel):
    engine: Literal["postgresql"] = "postgresql"
    dsn: str = ""
    connect_timeout_seconds: int = Field(default=10, ge=1)
    schema_name: str = "rag"
    pool: DatabasePoolSettings = Field(default_factory=DatabasePoolSettings)
    vector: VectorStoreSettings = Field(default_factory=VectorStoreSettings)


class EndpointSettings(SettingsModel):
    provider: str = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    timeout_seconds: float = Field(default=120.0, gt=0)
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_backoff_seconds: float = Field(default=0.5, ge=0, le=60)
    retry_max_backoff_seconds: float = Field(default=5.0, ge=0, le=300)
    http_max_connections: int = Field(default=20, ge=1, le=1000)
    http_max_keepalive_connections: int = Field(default=10, ge=0, le=1000)


class LlmSettings(EndpointSettings):
    model: str = "gemma-4"
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1200, ge=64, le=8192)
    input_cost_per_million_krw: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    output_cost_per_million_krw: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    context_top_k: int = Field(default=8, ge=1, le=30)
    max_context_characters: int = Field(default=24000, ge=1000, le=200000)
    # 모델 tokenizer를 애플리케이션에 중복 탑재하지 않고도 prompt 초과를 방지하기
    # 위한 보수적 문자 예산이다. 코드/한글 혼합 문서는 1문자≈1토큰으로 계산한다.
    context_window_tokens: int = Field(default=8192, ge=2048, le=1048576)
    prompt_safety_tokens: int = Field(default=1000, ge=128, le=32768)
    estimated_characters_per_token: float = Field(default=1.0, ge=0.5, le=8.0)
    max_history_characters: int = Field(default=1500, ge=0, le=50000)
    # finish_reason=length이면 직전 답변을 이어 작성할 최대 횟수다.
    max_continuation_attempts: int = Field(default=3, ge=0, le=5)
    # 이어쓰기 요청에 직전 답변 전체를 다시 넣으면 긴 답변이 RAG 근거 공간을
    # 잠식한다. 자연스러운 연결에 필요한 마지막 부분만 전달한다.
    continuation_tail_characters: int = Field(default=2000, ge=500, le=10000)
    # 이어쓰기에서도 최소한 이만큼의 검색 근거 공간을 확보한다.
    continuation_min_context_characters: int = Field(default=1000, ge=0, le=20000)


class EmbeddingSettings(EndpointSettings):
    model: str = "bge-m3"
    dimension: int = Field(default=1024, ge=1)
    batch_size: int = Field(default=8, ge=1)
    max_input_characters: int = Field(default=24000, ge=1)


class RerankerSettings(SettingsModel):
    enabled: bool = False
    provider: str = "local_flag_embedding"
    model_path: str = ""
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    timeout_seconds: int = Field(default=30, ge=1)
    max_input_characters: int = Field(default=4000, ge=1)
    use_fp16: bool = False
    top_k: int = Field(default=10, ge=1)

    @model_validator(mode="after")
    def require_model_when_enabled(self) -> RerankerSettings:
        self.base_url = self.base_url.strip()
        self.model = self.model.strip()
        if not self.enabled:
            return self
        if self.base_url:
            url = urlsplit(self.base_url)
            if url.scheme not in {"http", "https"} or not url.hostname:
                raise ValueError("models.reranker.base_url에는 HTTP(S) 엔드포인트가 필요합니다")
            if not self.model:
                raise ValueError("원격 리랭커에는 models.reranker.model이 필요합니다")
        elif not self.model_path.strip():
            raise ValueError("models.reranker.enabled=true이면 model_path가 필요합니다")
        return self


class ModelSettings(SettingsModel):
    llm: LlmSettings = Field(default_factory=LlmSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    reranker: RerankerSettings = Field(default_factory=RerankerSettings)


class DoclingSettings(SettingsModel):
    artifacts_path: str = ""
    require_local_artifacts: bool = False
    table_mode: Literal["fast", "accurate"] = "accurate"
    do_cell_matching: bool = True


class DrmSettings(SettingsModel):
    enabled: bool = False
    provider: Literal["command", "fasoo_jpype"] = "command"
    command: str = ""
    timeout_seconds: int = Field(default=120, ge=1)
    fasoo_classpath: str = ""
    fasoo_fsdinit_dir: str = ""
    fasoo_fsn_code: str = ""
    jvm_path: str = ""
    native_library_path: str = ""

    @field_validator("enabled", mode="before")
    @classmethod
    def disable_drm_when_blank(cls, value: Any) -> Any:
        # .env에서 비워 둔 경우 DRM을 명시적으로 켤 때까지 비활성화한다.
        if isinstance(value, str) and not value.strip():
            return False
        return value

    @model_validator(mode="after")
    def require_provider_settings_when_enabled(self) -> DrmSettings:
        if not self.enabled:
            return self
        if self.provider == "command":
            required = ("command",)
        else:
            required = ("fasoo_classpath", "fasoo_fsdinit_dir", "fasoo_fsn_code")
        missing = [name for name in required if not getattr(self, name).strip()]
        if missing:
            raise ValueError(f"solutions.drm.{self.provider} 필수 설정: {', '.join(missing)}")
        return self


class JarDecompilerSettings(SettingsModel):
    """JAR 디컴파일 실행 정책과 압축 해제 자원 상한."""

    backend: Literal["cfr"] = "cfr"
    java_command: str = "java"
    cfr_jar_path: str = ""
    timeout_seconds: int = Field(default=300, ge=10, le=3600)
    max_class_files: int = Field(default=2000, ge=1, le=100000)
    max_uncompressed_mb: int = Field(default=200, ge=1, le=10240)
    max_java_file_kb: int = Field(default=2048, ge=64, le=102400)


class SolutionSettings(SettingsModel):
    document_parser: Literal["docling"] = "docling"
    legacy_office_command: str = "soffice"
    ocr: Literal["easyocr", "rapidocr", "disabled"] = "easyocr"
    easyocr_device: Literal["auto", "cpu", "gpu"] = "cpu"
    easyocr_languages: list[str] = Field(
        default_factory=lambda: ["ko", "en"], min_length=1
    )
    docling: DoclingSettings = Field(default_factory=DoclingSettings)
    drm: DrmSettings = Field(default_factory=DrmSettings)
    jar_decompiler: JarDecompilerSettings = Field(default_factory=JarDecompilerSettings)


class WorkerSettings(SettingsModel):
    poll_seconds: float = Field(default=3.0, ge=0.1)
    claim_batch_size: int = Field(default=1, ge=1, le=100)
    processes: int = Field(default=2, ge=1, le=32)
    lease_seconds: int = Field(default=900, ge=30)
    max_attempts: int = Field(default=3, ge=1)
    worker_name: str = ""


class DuplicateDetectionSettings(SettingsModel):
    """기존 문서 후보 판별 정책.

    기존 버전 후보는 정확히 일치하는 조건을 사용한다. 일치 후보가 없을 때만 별도의
    파일명 유사 후보를 보여주며, 두 목록 모두 사용자 확인 없이 병합하거나 삭제하지 않는다.
    """

    enabled: bool = True
    max_candidates: int = Field(default=5, ge=1, le=20)


class IngestionSettings(SettingsModel):
    default_lifecycle_status: Literal["draft", "approved"] = "approved"
    max_pending_jobs: int = Field(default=100, ge=1, le=100000)
    allowed_extensions: dict[str, list[str]] = Field(default_factory=dict)
    duplicate_detection: DuplicateDetectionSettings = Field(
        default_factory=DuplicateDetectionSettings
    )


class RetrievalSettings(SettingsModel):
    exact_top_k: int = Field(default=30, ge=1)
    lexical_top_k: int = Field(default=40, ge=1)
    vector_top_k: int = Field(default=40, ge=1)
    # pgvector cosine distance는 낮을수록 유사하다. 이 값보다 먼 후보는 단순히
    # "가장 가까운 문서"일 뿐 관련 근거로 보지 않아 일반대화를 차단한다.
    max_vector_distance: float = Field(default=0.55, ge=0.0, le=2.0)
    fusion_top_k: int = Field(default=30, ge=1)
    rrf_k: int = Field(default=60, ge=1)
    default_limit: int = Field(default=10, ge=1, le=100)
    max_limit: int = Field(default=30, ge=1, le=200)
    current_versions_only: bool = True
    approved_versions_only: bool = True
    expand_neighbors: int = Field(default=1, ge=0, le=1)


class IncidentGuidanceSettings(SettingsModel):
    """대량 로그에서 LLM 문맥으로 선별할 핵심 구간 예산."""

    # 전체 요청 로그는 별도로 보존하지 않으며, 오류 의심 행 주변에서 이 문자 수만큼만
    # LLM 근거로 선별한다. 실제 전달량은 models.llm의 문맥 예산에 의해 더 줄어들 수 있다.
    max_log_context_characters: int = Field(default=16000, ge=1000, le=200000)


class GraphRagSettings(SettingsModel):
    """PostgreSQL 기반 엔터티·관계 추출 및 검색 확장 정책."""

    enabled: bool = True
    extraction_provider: Literal["ollama_generate", "openai_compatible"] = (
        "ollama_generate"
    )
    extraction_max_chunks: int = Field(default=20, ge=1, le=100)
    extraction_max_characters: int = Field(default=16000, ge=1000, le=100000)
    extraction_max_tokens: int = Field(default=2400, ge=256, le=8192)
    max_entities: int = Field(default=50, ge=2, le=300)
    max_relations: int = Field(default=80, ge=1, le=500)
    query_max_entities: int = Field(default=30, ge=2, le=100)
    query_max_relations: int = Field(default=50, ge=1, le=200)


class AuthenticationSettings(SettingsModel):
    # 사내 로그인 연동 전까지 false로 두면 모든 보호 endpoint가 아래 임시 사용자로
    # 동작한다. Java 인증을 적용할 때 RAG_AUTH_ENABLED=true로 전환한다.
    enabled: bool = False
    provider: Literal["python_module", "java_command", "development_stub"] = "python_module"
    # 추후 프로젝트에 배치할 login.py의 import 모듈명. 기본값 login은 프로젝트
    # 루트의 login.py를 의미하며 service.login처럼 패키지 경로도 지정할 수 있다.
    python_module_name: str = "login"
    java_command: str = ""
    # 외부 login.py가 JPype로 사내 EAI Java VO를 호출할 때 사용할 수 있는 설정이다.
    # 애플리케이션 어댑터는 이 값에 의존하지 않으며 login.py가 필요에 따라 참조한다.
    jvm_path: str = ""
    java_base_dir: str = ""
    java_classpath: str = ""
    outbound_process_class: str = "cis.internal.process.outbound.OutboundProcess"
    encrypt_util_class: str = "cis.internal.util.EncryptUtil"
    request_vo_class: str = "ZZUL0001VO"
    response_vo_class: str = "ZZUL0002VO"
    interface_id: str = "IR_HI-FMSCLIENT_0001"
    system_id: str = "000164"
    timeout_seconds: int = Field(default=15, ge=1, le=120)
    session_hours: int = Field(default=8, ge=1, le=168)
    cookie_name: str = "ecm_rag_session"
    cookie_secure: bool = True
    cookie_samesite: Literal["strict", "lax"] = "strict"
    temporary_employee_id: str = "temporary"
    temporary_employee_name: str = "임시 사용자"
    temporary_department: str = "IDC본부"
    # 권한 테이블이 비어 있는 최초 구축 시 관리자 화면에 진입할 사번 목록이다.
    # 쉼표로 구분하며 운영 환경의 .env에서만 설정한다.
    bootstrap_admin_employee_ids: str = ""


class SecuritySettings(SettingsModel):
    authentication: AuthenticationSettings = Field(default_factory=AuthenticationSettings)


class AppSettings(SettingsModel):
    runtime: RuntimeSettings = Field(default_factory=RuntimeSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    paths: PathSettings = Field(default_factory=PathSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    models: ModelSettings = Field(default_factory=ModelSettings)
    solutions: SolutionSettings = Field(default_factory=SolutionSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    incident_guidance: IncidentGuidanceSettings = Field(
        default_factory=IncidentGuidanceSettings
    )
    graph_rag: GraphRagSettings = Field(default_factory=GraphRagSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)


def _expand_env(value: Any) -> Any:
    """YAML 전체에서 환경 변수 표현식을 치환한다. 비밀값을 YAML에 저장하지 않는다."""
    if isinstance(value, dict):
        return {key: _expand_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    if not isinstance(value, str):
        return value

    def replace(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        if name in os.environ:
            return os.environ[name]
        if default is not None:
            return default
        raise RuntimeError(f"필수 환경 변수 {name}가 설정되지 않았습니다")

    return _ENV_PATTERN.sub(replace, value)


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"설정 파일을 찾을 수 없습니다: {path}")
    with path.open("r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle) or {}
    if not isinstance(payload, dict):
        raise TypeError(f"설정 파일의 최상위 값은 mapping이어야 합니다: {path}")
    return payload


def _resolve_paths(settings: AppSettings) -> AppSettings:
    """상대 경로는 실행 위치가 아니라 프로젝트 루트를 기준으로 고정한다."""
    for field_name in ("upload_root", "artifact_root", "web_root"):
        value = getattr(settings.paths, field_name)
        value = value.resolve() if value.is_absolute() else (ROOT / value).resolve()
        setattr(settings.paths, field_name, value)
    return settings


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    """선택된 Profile YAML 하나를 읽고 환경변수 치환·형식 검증을 수행한다.

    ``RAG_PROFILE``이 없으면 개발 편의를 위해 ``local``을 사용한다. 파일명에 경로 구분자나
    상위 경로를 허용하지 않아 환경변수 변조로 profiles 디렉터리 밖의 YAML을 읽지 않는다.
    결과는 프로세스 동안 캐시하므로 설정 변경 후에는 API와 Worker를 재시작해야 한다.
    """
    profile = os.environ.get("RAG_PROFILE", "local").strip() or "local"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", profile):
        raise ValueError("RAG_PROFILE은 영문자·숫자·하이픈·밑줄만 사용할 수 있습니다")
    profile_path = PROFILE_DIR / f"{profile}.yaml"
    data = _read_yaml(profile_path)
    settings = AppSettings.model_validate(_expand_env(data))
    settings.runtime.environment = profile
    return _resolve_paths(settings)


def reload_settings() -> AppSettings:
    """테스트 또는 관리 도구가 환경 변수를 바꾼 뒤 설정을 다시 읽을 때 사용한다."""
    get_settings.cache_clear()
    return get_settings()
