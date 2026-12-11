"""자연어 후속 질문에서 직전 검색 결과에 적용할 범위 조건을 읽는다."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable


DATE_FROM = re.compile(
    r"(?<!\d)(?:(?P<iso_year>\d{4})[-./]\s*(?P<iso_month>\d{1,2})[-./]\s*(?P<iso_day>\d{1,2})\.?"
    r"|(?P<year>\d{4})\s*년(?:\s*(?P<month>\d{1,2})\s*월(?:\s*(?P<day>\d{1,2})\s*일)?)?"
    r"|(?P<month_only>\d{1,2})\s*월\s*(?P<day_only>\d{1,2})\s*일)"
    r"\s*(?:이후|부터)"
)
REFERENCE = re.compile(r"\[(\d{1,3})\]|(?<!\d)(\d{1,3})\s*번\s*(?:문서|자료|파일|근거|만)")
REFERENCE_CONTEXT = re.compile(r"검색\s*(?:된\s*)?결과|인용|근거|문서|자료|파일|\[\d{1,3}\]\s*번")
LATEST = re.compile(r"최신\s*(?:등록\s*)?(?:문서|자료|파일)|(?:가장|제일)\s*(?:최신|최근)(?![\w-])")
YEAR_IN_HISTORY = re.compile(r"(?<!\d)(\d{4})(?:\s*년|[-./]\d{1,2}[-./])")
YEAR_REPLY = re.compile(r"(\d{4})\s*(?:년\s*(?:이야|이에요|입니다|이요|기준)?\s*)?[.!]?")
GLOBAL_SEARCH = re.compile(
    r"^\s*(?:(?:이번에는|다시)\s+)?전체\s*"
    r"(?:(?:등록\s*)?(?:문서|자료|파일)\s*(?:에서|중|[을를]?\s*대상(?:으로)?)|(?=검색))"
)
GLOBAL_RETRY = re.compile(
    r"\s*(?:다시\s*|한\s*번\s*)*"
    r"(?:(?:재\s*검색|검색|조회|찾아(?:\s*봐)?)(?:\s*(?:을|를))?"
    r"(?:\s*(?:해\s*)?(?:줘(?:요)?|주세요|주실래요|주실\s*수\s*있나요|부탁(?:해요|합니다)?|할래|해))?)"
    r"[\s.!?？。]*"
)


@dataclass(frozen=True)
class FollowupScope:
    query: str
    citations: tuple[int, ...] = ()
    registered_from: date | None = None
    latest: bool = False
    clarification: str = ""
    needs_year: bool = False


def requests_global_search(query: str) -> bool:
    return bool(GLOBAL_SEARCH.search(query))


def requests_global_retry(query: str) -> bool:
    prefix = GLOBAL_SEARCH.match(query)
    return bool(prefix and GLOBAL_RETRY.fullmatch(query[prefix.end():]))


def parse_followup_scope(
    query: str, previous_questions: Iterable[str] = (), pending_query: str | None = None,
) -> FollowupScope | None:
    year_reply = YEAR_REPLY.fullmatch(query.strip()) if pending_query else None
    if year_reply:
        query = f"{pending_query} (등록 기준 연도 {year_reply[1]}년)"

    bracket_reference = bool(REFERENCE_CONTEXT.search(query) or re.fullmatch(r"\s*\[\d{1,3}\]\s*", query))
    citations = tuple(dict.fromkeys(
        int(first or second) for first, second in REFERENCE.findall(query)
        if second or bracket_reference
    ))
    latest = bool(LATEST.search(query))
    has_date_scope = "등록" in query or re.search(r"(?:이후|부터)\s*(?:최신\s*)?(?:문서|자료|파일)", query)
    specified_date = DATE_FROM.search(query) if has_date_scope else None
    if not (citations or latest or specified_date):
        return None
    if not specified_date:
        return FollowupScope(query, citations, latest=latest)

    year = specified_date["iso_year"] or specified_date["year"]
    if year is None and year_reply:
        year = year_reply[1]
    if year is None:
        for previous in previous_questions:
            years = set(YEAR_IN_HISTORY.findall(previous))
            if years:
                if len(years) == 1:
                    year = years.pop()
                break
    if year is None:
        return FollowupScope(query, clarification="등록일의 연도를 알려 주세요. 예를 들어 ‘2025년’이라고 답할 수 있습니다.", needs_year=True)

    month = specified_date["iso_month"] or specified_date["month"] or specified_date["month_only"] or "1"
    day = specified_date["iso_day"] or specified_date["day"] or specified_date["day_only"] or "1"
    try:
        registered_from = date(int(year), int(month), int(day))
    except ValueError:
        return FollowupScope(query, clarification="유효한 등록일을 연도·월·일과 함께 입력해 주세요.")
    return FollowupScope(query, citations, registered_from, latest)
