"""Keep a related event's date attached to its subject in collected facts and copy."""

import re

from ani_menu_agent.models import ContentPackage, QualityIssue
from ani_menu_agent.review_rules import make_issue
from ani_menu_agent.source_freshness import event_subject_kinds, is_secondary_event_date, secondary_event_schedule


_COPY_DATE = re.compile(
    r"(?<!\d)(?:(?P<year>20\d\d)\s*년\s*)?(?P<month>1[0-2]|0?[1-9])\s*월"
    r"(?:\s*(?P<day>3[01]|[12]\d|0?[1-9])\s*일)?"
    r"|(?<!\d)(?P<iso>20\d\d-\d{2}(?:-\d{2})?)(?!\d)"
)
_SCHEDULE_ACTION = re.compile(r'개최|진행|열려|열렸|열릴|열린|열리|시작|마감|종료|개막')
_DATE_PREDICATE = re.compile(r'\s*(?:이야|이었어|이래|이네|예정)?\s*$')


def _copy_date_matches(match: re.Match, iso_date: str) -> bool:
    if match['iso']:
        return iso_date[:10] == match['iso']
    value = f"{match['year'] or iso_date[:4]}-{int(match['month']):02}"
    if match['day']:
        value += f"-{int(match['day']):02}"
    return iso_date[:10] == value


def event_schedule_issues(package: ContentPackage) -> list[QualityIssue]:
    if package.content_type not in {'event', 'news'} or not package.sources:
        return []
    source = package.sources[0]
    evidence = package.model_dump(mode='json', include={'sources', 'facts'})
    related = secondary_event_schedule(evidence)
    if not related:
        return []

    # Packages written before date attribution may retain a synthesized schedule
    # even when the top-level event_start is empty (e.g. a month without a day).
    stored = [{'event_start': package.event_start, 'event_end': package.event_end}]
    stored.extend(
        fact.details for fact in package.facts
        if source.id in fact.source_ids and fact.fact_type == 'source_schedule'
    )
    for field in related:
        for record in stored:
            value = record.get(field)
            if isinstance(value, str) and is_secondary_event_date(related, field, value):
                return [make_issue(code='EVENT_PERIOD_MISSING', message=(
                    f'{source.title}의 {field}에 다른 행사 일정({value})이 들어갔습니다. '
                    '원문에서 본 행사 일정을 확인해 수집 자료를 바로잡으세요.'
                ))]

    subjects = event_subject_kinds(source.title)
    other_dates = set().union(*related.values())
    sections = [(card.page, ' '.join([card.eyebrow, card.plain_title]), '\n'.join(card.body_sentences))
                for card in package.cards]
    issues = []
    for page, heading, body in [*sections, (None, '', package.detail_body)]:
        for clause in re.split(r'[.!?。！？;；\n,，]', '\n'.join([heading, body])):
            dates = list(_COPY_DATE.finditer(clause))
            if len(dates) != 1 or not any(_copy_date_matches(dates[0], d) for d in other_dates):
                continue
            # A viewer may watch a November stage greeting video in December.
            # Only treat an explicit schedule or date predicate as an attribution.
            if not (_SCHEDULE_ACTION.search(clause) or _DATE_PREDICATE.fullmatch(clause[dates[0].end():])):
                continue
            kinds = event_subject_kinds(clause)
            if not kinds and re.fullmatch(r'\s*(?:일정\s*[:：]?\s*)?', clause[:dates[0].start()]):
                kinds = event_subject_kinds(heading)
            if kinds != subjects:
                continue
            issues.append(make_issue(
                code='COPY_UNGROUNDED' if page is not None else 'DETAIL_BODY_FACTUAL_SUPPORT',
                page=page, message=(f'“{clause.strip()}”에서 다른 행사 날짜를 본 행사에 붙였어요. '
                                    '두 일정을 구분하고 해당 행사 이름과 날짜를 함께 적어 주세요.'),
            ))
            break
    return issues
