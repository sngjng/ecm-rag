"""워커의 DRM 복호화와 사내 Fasoo SDK의 FSN 암호화."""
from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import astuple, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from service.config import DrmSettings, get_settings

logger = logging.getLogger(__name__)
_JVM_LOCK = Lock()
_EXTRACT_PACKAGER = "com.fasoo.adk.packager.WorkPackager"
_ENCRYPT_PACKAGER = "com.fasoo.fcwpkg.packager.WorkPackager"
_FASOO_FSN = 103
_PLAIN_FILE = 29


@dataclass(frozen=True)
class FasooPrincipal:
    employee_id: str
    name: str
    department_code: str
    department_name: str


def _new_packager(class_name: str, settings: DrmSettings):
    # DRM을 사용하는 워커에서만 JVM을 로드하고, 호출별로 상태를 갖는 SDK 객체를 만든다.
    import jpype

    with _JVM_LOCK:
        if not jpype.isJVMStarted():
            classpath = [entry for entry in settings.fasoo_classpath.split(os.pathsep) if entry]
            options = []
            if settings.native_library_path:
                options.append(f"-Djava.library.path={settings.native_library_path}")
            jpype.startJVM(*options, jvmpath=settings.jvm_path or None, classpath=classpath)
        packager_class = jpype.JClass(class_name)
    packager = packager_class()
    packager.setOverWriteFlag(False)
    return packager


def _sdk_failure(packager, operation: str) -> RuntimeError:
    code = packager.getLastErrorNum()
    logger.debug("Fasoo SDK %s 오류 code=%s detail=%s", operation, code, packager.getLastErrorStr())
    return RuntimeError(f"Fasoo {operation} 실패 (SDK 코드 {code})")


def _validate_output(staged: Path, operation: str) -> None:
    if not staged.is_file() or staged.stat().st_size == 0:
        raise RuntimeError(f"Fasoo {operation} 결과 파일이 없거나 비어 있습니다")
    staged.chmod(0o600)


def decrypt(input_path: Path, output_path: Path) -> Path:
    """원본 또는 SDK가 만든 평문 경로를 반환한다. 평문 삭제는 워커에서 처리한다."""
    settings = get_settings().solutions.drm
    if not settings.enabled:
        return input_path
    if settings.provider == "fasoo_jpype":
        packager = _new_packager(_EXTRACT_PACKAGER, settings)
        source = str(input_path.resolve())
        file_type = int(packager.GetFileType(source))
        if file_type == _PLAIN_FILE:
            return input_path
        if file_type != _FASOO_FSN:
            raise ValueError(f"Fasoo FSN으로 복호화할 수 없는 파일입니다 (SDK 파일 유형 {file_type})")
        if input_path.resolve() == output_path.resolve():
            raise ValueError("복호화 결과 경로는 원본 경로와 달라야 합니다")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".fasoo-", dir=output_path.parent.resolve()) as directory:
            staged = Path(directory) / output_path.name
            if not packager.DoExtract(
                settings.fasoo_fsdinit_dir, settings.fasoo_fsn_code, source, str(staged),
            ):
                raise _sdk_failure(packager, "복호화")
            _validate_output(staged, "복호화")
            staged.replace(output_path)
        return output_path

    output_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [settings.command, str(input_path), str(output_path)],
        check=True, timeout=settings.timeout_seconds, capture_output=True,
    )
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("DRM adapter가 성공 반환했지만 출력 파일이 비어 있습니다")
    return output_path


def encrypt(
    input_path: Path,
    output_path: Path,
    *,
    policy_code: str,
    author: FasooPrincipal,
    secondary_principal: FasooPrincipal,
    security_id: str = "none",
    security_name: str = "none",
) -> Path:
    """일반 문서를 FSN으로 암호화한다. 두 사용자 정보는 SDK의 인자 순서를 따른다."""
    settings = get_settings().solutions.drm
    if not settings.enabled or settings.provider != "fasoo_jpype":
        raise RuntimeError("Fasoo JPype DRM이 활성화되어 있어야 암호화할 수 있습니다")
    if not policy_code.strip():
        raise ValueError("Fasoo FSN 보안등급 코드를 입력해 주세요")
    if input_path.resolve() == output_path.resolve():
        raise ValueError("암호화 결과 경로는 원본 경로와 달라야 합니다")
    if output_path.exists():
        raise FileExistsError(f"암호화 결과 파일이 이미 있습니다: {output_path.name}")
    packager = _new_packager(_ENCRYPT_PACKAGER, settings)
    source = str(input_path.resolve())
    file_type = int(packager.GetFileType(source))
    if file_type != _PLAIN_FILE:
        raise ValueError(f"Fasoo FSN으로 암호화할 수 없는 파일입니다 (SDK 파일 유형 {file_type})")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".fasoo-", dir=output_path.parent.resolve()) as directory:
        staged = Path(directory) / output_path.name
        if not packager.DoPackagingFsn2(
            settings.fasoo_fsdinit_dir,
            settings.fasoo_fsn_code,
            source,
            str(staged),
            output_path.name,
            security_id,
            security_name,
            *astuple(author),
            *astuple(secondary_principal),
            policy_code,
        ):
            raise _sdk_failure(packager, "암호화")
        _validate_output(staged, "암호화")
        output_path.hardlink_to(staged)
    return output_path
