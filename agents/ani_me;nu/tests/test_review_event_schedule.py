import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ani_menu_agent.agents.reviewer import agent as reviewer
from ani_menu_agent.agents.reviewer.event_schedule import event_schedule_issues
from ani_menu_agent.models import ContentPackage
from ani_menu_agent.nodes import route_review


@pytest.fixture
def report():
    source_title = '劇場版『遊☆戯☆王』リバイバル上映公開記念舞台挨拶が開催！'
    source_text = (
        '2026年12月から開催される「高橋和希原画展 YU-GI-OH! ART WORKS」にあわせ、'
        '劇場版のリバイバル上映が、2026年11月20日(金)からスタートしました！\n'
        '上映初日には、新宿バルト9で公開記念舞台挨拶が実施。\n'
        '12月12日(土)より開幕する「高橋和希原画展 YU-GI-OH! ART WORKS」についても話題に。'
    )
    sample = Path(__file__).resolve().parents[1] / 'examples' / 'sample_content.json'
    data = json.loads(sample.read_text(encoding='utf-8'))
    data.update(content_type='news', topic=source_title, event_start=None, event_end=None)
    data['sources'] = [dict(data['sources'][0], id='eeo', title=source_title, published_at='2026-11-26')]
    data['facts'] = [dict(id='article', fact_type='source_page_capture', source_ids=['eeo'], statement=source_text)]
    for card in data['cards']:
        card.update(eyebrow='', title_lines=['유희왕의 귀환'], body_sentences=[], fact_ids=['article'])
    data['detail_body'] = '무대인사는 11월 20일에 열렸어. 12월에 열릴 원화전도 기대가 돼!'
    return data


@pytest.fixture
def offline_review(monkeypatch):
    monkeypatch.setattr(reviewer, 'get_settings', lambda: SimpleNamespace(openai_api_key=None))
    monkeypatch.setattr(reviewer, 'ChatOpenAI', lambda **_: pytest.fail('unexpected paid review'))
    monkeypatch.setattr(reviewer, 'AgentRepository', lambda: SimpleNamespace(persist_generated_content=lambda *a, **k: None))
    return lambda data: reviewer.review_content({'package': data, 'minimal_review': True, 'review_failures': 1})


@pytest.mark.parametrize('location', ['stored_fact', 'event_start'])
def test_related_date_in_primary_schedule_goes_to_collection(report, offline_review, location):
    if location == 'stored_fact':
        report['facts'].append(dict(id='schedule', source_ids=['eeo'], fact_type='source_schedule',
                                    statement='행사 시작 2026-12', details={'event_start': '2026-12'}))
    else:
        report['event_start'] = '2026-12'
    result = offline_review(report)
    assert result['status'] == 'needs_crawler_update'
    assert result['revision_owner'] == 'crawler'
    assert result['review_failures'] == 1
    assert route_review(result) == 'crawler_update_required'


@pytest.mark.parametrize('date_text', ['12월', '12월 12일'])
def test_wrong_date_in_copy_only_returns_to_writers(report, offline_review, date_text):
    report['cards'][0].update(title_lines=['무대인사 일정'], body_sentences=[f'{date_text}부터 열려!'])
    report['detail_body'] = f'{date_text}에는 무대인사가 열려!'
    result = offline_review(report)
    assert result['status'] == 'review_returned'
    assert route_review(result) == 'revision_checkpoint'
    assert {issue['code'] for issue in result['qa_report']} == {'COPY_UNGROUNDED', 'DETAIL_BODY_FACTUAL_SUPPORT'}
    assert set(result['revision_owners']) == {'copy_writer', 'detail_writer'}


def test_named_upcoming_exhibition_with_correct_report_has_no_schedule_failure(report):
    report['cards'][0].update(eyebrow='무대인사 뒷이야기', title_lines=['다음은 원화전'], body_sentences=['12월부터 열려!'])
    report['detail_body'] += ' 무대인사 영상은 12월에 한 번 더 보려고!'
    assert event_schedule_issues(ContentPackage.model_validate(report)) == []


def test_month_from_other_event_does_not_override_specific_day_or_different_year(report):
    report['event_start'] = '2026-12-21'
    report['detail_body'] = '2025년 12월에도 무대인사가 열렸어.'
    assert event_schedule_issues(ContentPackage.model_validate(report)) == []


@pytest.mark.parametrize('day', [12, 21])
def test_primary_event_and_exhibition_both_in_december(report, day):
    report['sources'][0]['title'] = '12月の劇場版舞台挨拶が決定'
    report['facts'][0]['statement'] = (
        f'舞台挨拶は2026年12月{day}日に開催。'
        '2026年12月から開催される「高橋和希原画展」。'
        '12月12日(土)より開幕する「高橋和希原画展 YU-GI-OH! ART WORKS」。'
    )
    report['event_start'] = f'2026-12-{day}'
    report['detail_body'] = f'12월엔 무대인사가 열려. 무대인사는 12월 {day}일에 시작해. 원화전은 12월 12일이야.'
    assert event_schedule_issues(ContentPackage.model_validate(report)) == []
