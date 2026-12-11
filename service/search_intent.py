"""문서조회에 실제 검색 질문과 질문에서 읽을 수 있는 단서를 제공한다."""
from __future__ import annotations

import re


DATE_HINT = re.compile(
    r"(?:19|20)\d{2}(?:-\d{1,2}-\d{1,2}|\s*년(?:\s*(?:상반기|하반기|[1-4]\s*분기|\d{1,2}\s*월(?:\s*\d{1,2}\s*일)?))?)"
    r"(?:\s*(?:이후|이전|부터|까지))?|\d{1,2}\s*월\s*\d{1,2}\s*일(?:\s*(?:이후|이전|부터|까지))?"
)
DOCUMENT_HINT = re.compile(
    r"\bSOP\b|장애\s*사례|오류\s*로그|소스\s*코드|(?:운영\s*|업무\s*)?매뉴얼|가이드|보고서|회의록|체크리스트|계약서|규정집",
    re.IGNORECASE,
)
VERSION_HINT = re.compile(r"최신(?:\s*(?:버전|개정본))?|최종\s*(?:버전|개정본)|\bv\d+(?:\.\d+)*\b", re.IGNORECASE)
QUERY_WORD = re.compile(r"[\w]+(?:[./$:#-][\w]+)*", re.UNICODE)
TOPIC_BOUNDARY = re.compile(
    r"[;|\r\n]+|(?<!\d),|,(?!\d)|[.!?]\s+|\s+/\s+"
    r"|(?<!\w)(?:그리고|또는|혹은|및|and|or|versus|vs\.?)(?!\w)"
    r"|(?:(?<=[가-힣]{2})|(?<=[A-Za-z0-9]))(?:하고|와|과)(?=\s)",
    re.IGNORECASE,
)
PARTICLE = re.compile(r"(?<=[가-힣]{2})(?:에서의|에서는|에서|으로|까지|부터|만|의|을|를|은|는|이|가)$")
FILLER = {
    "검색", "검색해", "검색해줘", "찾아", "찾아줘", "알려", "알려줘", "보여줘", "정리", "정리해줘", "해줘", "주세요",
    "관련", "대한", "중", "문서", "자료", "파일", "좀", "내용", "뭐야", "무엇", "무엇인가요", "있나요", "어떻게",
    "몇", "언제", "다시", "그리고", "show", "find", "please", "what", "how", "the", "for", "and",
    "각각", "비교해", "비교해줘", "설명해", "설명해줘", "확인해", "확인해줘",
}


def search_intent(query: str, *, class_reference: str | None = None) -> dict:
    """표시용 단서는 최종 질문에서만 추출하며 실제 검색 조건으로 전달하지 않는다."""
    remainder = TOPIC_BOUNDARY.sub("|", query)
    hints = []
    for label, pattern in (("기간 단서", DATE_HINT), ("문서 단서", DOCUMENT_HINT), ("버전 단서", VERSION_HINT)):
        values = list(dict.fromkeys(" ".join(match.group().split()) for match in pattern.finditer(remainder)))
        if values:
            hints.extend({"label": label, "value": value} for value in values[:2])
            remainder = pattern.sub(" ", remainder)

    if class_reference:
        hints.append({"label": "클래스", "value": class_reference})
    else:
        topics = {}
        for phrase in remainder.split("|"):
            words = [PARTICLE.sub("", word) for word in QUERY_WORD.findall(phrase) if word.casefold() not in FILLER]
            topic = " ".join(word for word in words if len(word) >= 2 and word.casefold() not in FILLER)[:100].rstrip()
            if not topic:
                continue
            topics.setdefault(topic.casefold(), topic)
            if len(topics) == 5:
                break
        hints[:0] = [{"label": "주제 단서", "value": topic} for topic in topics.values()]
    return {"query": query, "hints": hints}
