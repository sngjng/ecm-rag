"""구형 Office 원본을 작업 임시 디렉터리에서 OOXML로 변환한다."""
from __future__ import annotations

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from zipfile import is_zipfile


LEGACY_OFFICE_FILTERS = {
    ".doc": (".docx", "Office Open XML Text"),
    ".xls": (".xlsx", "Calc Office Open XML"),
    ".ppt": (".pptx", "Impress MS PowerPoint 2007 XML"),
}

_OFFICE_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
  </item>
</oor:items>
"""


@contextmanager
def convert_legacy_office(source: Path, work_root: Path, command: str) -> Iterator[Path]:
    """기존 파서가 사용할 변환 파일을 제공하고 처리 후 임시 파일을 정리한다."""
    suffix, export_filter = LEGACY_OFFICE_FILTERS[source.suffix.lower()]
    executable = which(command) if command else None
    if executable is None:
        raise RuntimeError("구형 Office 파일을 처리하려면 Worker 서버에 LibreOffice(soffice)가 필요합니다")

    with TemporaryDirectory(prefix=".legacy-office-", dir=work_root.resolve()) as directory:
        work = Path(directory)
        profile = work / "profile"
        profile_user = profile / "user"
        profile_user.mkdir(parents=True)
        (profile_user / "registrymodifications.xcu").write_text(_OFFICE_PROFILE, encoding="utf-8")
        try:
            subprocess.run(
                [executable, f"-env:UserInstallation={profile.as_uri()}", "--headless",
                 "--convert-to", f"{suffix[1:]}:{export_filter}", "--outdir", str(work), str(source.resolve())],
                check=True, timeout=120, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("구형 Office 파일 변환 시간이 120초를 초과했습니다") from None
        except (subprocess.CalledProcessError, OSError):
            raise RuntimeError("구형 Office 파일 변환에 실패했습니다") from None

        converted = work / source.with_suffix(suffix).name
        if not is_zipfile(converted):
            raise ValueError("구형 Office 파일을 변환할 수 없습니다. 파일이 손상되었거나 암호로 보호되어 있는지 확인해 주세요")
        yield converted
