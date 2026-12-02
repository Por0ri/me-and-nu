"""글자 다루는 도구. 판 0.1

예전 V3.7의 _cut · _drop_ending · _has_hangul · _name_key · _title_key · _split_directors를 옮겼다.
"""

import re

# 주변 이야기(한국어 위키 절 · 영어 위키 · 씨네21 기사)에서 결말 · 반전 · 마지막 장면을 말하는 줄은 뺀다.
# 오디션(1999) 영어 위키 Production 절에 마지막 고문 장면 이야기가 들어갔었다.
RE_ENDING_KO = re.compile(r"결말|엔딩|마지막 ?장면|라스트 ?[신씬]|반전|스포일러")
RE_ENDING_EN = re.compile(r"\b(?:ending|end of the film|final scene|climax|climactic|twist|spoiler)", re.I)


def cut(text: str, n: int) -> str:
    """n자에서 자르되 문장 끝(. ? !)에서 끊는다. 뒤 절반 안에 문장 끝이 없으면 그냥 자른다."""
    text = (text or "").strip()
    if len(text) <= n:
        return text
    head = text[:n]
    ends = [m.end() for m in re.finditer(r"[.?!](?=\s|$)", head)]
    return head[:ends[-1]].strip() if ends and ends[-1] > n // 2 else head.strip()


def drop_ending(text: str) -> str:
    """결말 · 반전 · 마지막 장면을 말하는 줄을 뺀다. 위키 · 기사 모두 줄 하나가 문단 하나다."""
    return "\n".join(ln for ln in (text or "").split("\n")
                     if not (RE_ENDING_KO.search(ln) or RE_ENDING_EN.search(ln))).strip()


def has_hangul(x: str | None) -> bool:
    return bool(re.search(r"[가-힣]", x or ""))


def name_key(x: str | None) -> str:
    """이름 대조용. 공백 · 가운뎃점 · 마침표 · 붙임표를 지우고 소문자로."""
    return re.sub(r"[\s·・.\-‐,'’]", "", x or "").lower()


def title_key(x: str | None) -> str:
    """제목 대조용. 글자 · 숫자만 남긴다."""
    return re.sub(r"[\W_]+", "", x or "").lower()


def split_directors(director) -> list[str]:
    """'봉준호, 박찬욱' 같은 글자나 목록을 이름 목록으로."""
    if isinstance(director, str):
        return [d.strip() for d in director.split(",") if d.strip()]
    return [d for d in (director or []) if d]
