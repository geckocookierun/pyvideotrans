from videotrans.util import ai_review as ar


def rows():
    return [
        ar.ReviewRow(1, 'Chào bạn', '你好', 0, 2000),
        ar.ReviewRow(2, 'Thiếu...', '少', 2000, 2080),
        ar.ReviewRow(5, 'Một câu rất dài rất dài rất dài rất dài', '很长', 3000, 4000),
    ]


def test_prompt_has_rules_cues_speed_flag_and_glossary():
    p = ar.build_review_prompt(rows(), target_language='Vietnamese', source_language='Simplified Chinese',
                               glossary='| a | b |')
    assert 'NUMBER|corrected text' in p and 'Vietnamese' in p and '# Glossary (mandatory)' in p
    assert '[1] 2.0s' in p and 'SRC: 你好' in p and 'CUR: Chào bạn' in p
    assert '[2] 0.1s' in p and p.count('SLOW') >= 2  # rule text + the flagged cues
    assert '[5]' in p and ar.GLOSSARY_MARK in p
    assert 'Now answer with the 3 lines' in p
    assert '# Glossary' not in ar.build_review_prompt(rows(), target_language='Vietnamese')


def test_parse_tolerates_markdown_and_never_blanks_a_cue():
    reply = """```
1|Xin chào bạn
**2**|Thiếu một chút...
[5] | 
7|ghost
1|duplicate
```
###GLOSSARY###
- 恶州 = Ngạc Châu
天雄族 => Thiên Hung Tộc | Hung Tộc
"""
    r = ar.parse_reply(reply, [1, 2, 5])
    assert r.texts == {1: 'Xin chào bạn', 2: 'Thiếu một chút...'}
    assert r.empty == [5] and r.unknown == [7] and r.duplicate == [1] and r.missing == []
    assert r.glossary == [{'source': '恶州', 'targets': ['Ngạc Châu']},
                          {'source': '天雄族', 'targets': ['Thiên Hung Tộc', 'Hung Tộc']}]


def test_missing_and_changed_lines():
    r = ar.parse_reply('1|Chào bạn\n2|Thiếu một chút...', [1, 2, 5])
    assert r.missing == [5]
    assert ar.changed_lines(rows(), r) == [2]


def test_pipe_inside_text_is_kept():
    r = ar.parse_reply('3|a | b', [3])
    assert r.texts == {3: 'a | b'}


def test_cps_ignores_spaces_and_handles_zero_duration():
    assert round(ar.ReviewRow(1, 'ab cd', '', 0, 1000).cps) == 4
    assert ar.ReviewRow(1, 'abc', '', 5, 5).cps == 0
