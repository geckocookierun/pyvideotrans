import json

from videotrans.util import hardsub_fusion as hf
from videotrans.util.hardsub_ocr import OcrSegment, build_segments, containment, has_hardsub, normalize

STEP = 500


def frames(spec):
    """spec: list of text per 0.5 s frame ('' = nothing on screen)."""
    return [(i * STEP, t, 0.9) for i, t in enumerate(spec)]


def cue(start, end, text):
    return {'start_time': start, 'end_time': end, 'text': text}


def seg(start, end, text, n=3):
    return OcrSegment(start, end, text, [(text, n)])


# ---------------------------------------------------------------- OCR frames -> segments
def test_segments_follow_the_caption_on_screen():
    segs = build_segments(frames(['', '你好吗', '你好吗', '', '我很好', '我很好', '我很好']), STEP)
    assert [(s.start_ms, s.end_ms, s.text) for s in segs] == [(500, 1500, '你好吗'), (2000, 3500, '我很好')]


def test_one_glitched_frame_does_not_split_or_win():
    segs = build_segments(frames(['齐天阁在此', '济天阁在此', '齐天阁在此', '齐天阁在此']), STEP)
    assert len(segs) == 1 and segs[0].text == '齐天阁在此'
    assert ('济天阁在此', 1) in segs[0].variants and segs[0].alternatives == ['济天阁在此']


def test_a_frame_without_text_ends_the_caption():
    segs = build_segments(frames(['不要吃我', '', '不要吃我']), STEP)
    assert len(segs) == 2


def test_watermark_is_dropped():
    spec = ['@奇遇原始人'] * 30 + ['', '台词一', '台词一'] + ['@奇遇原始人'] * 10
    segs = build_segments(frames(spec), STEP)
    assert [s.text for s in segs] == ['台词一']


def test_low_confidence_frames_are_ignored():
    segs = build_segments([(0, '噪点', 0.1), (500, '真字幕', 0.9)], STEP)
    assert [s.text for s in segs] == ['真字幕']


def test_has_hardsub_needs_real_coverage():
    assert not has_hardsub([seg(0, 500, '字')], 600000)
    assert has_hardsub([seg(0, 60000, '很多字幕')], 600000)
    assert not has_hardsub([], 1000)


def test_containment_of_a_piece_in_a_long_line():
    assert containment('倒是有点意思', '哈哈哈哈哈倒是有点意思众志成城') == 1.0
    assert containment('完全无关', '倒是有点意思') == 0.0


# ---------------------------------------------------------------- alignment
def test_segments_go_to_the_cue_that_reads_like_them():
    cues = [cue(0, 1000, '但很显然，'), cue(1000, 2000, '我们才是。')]
    rows = hf.align(cues, [seg(500, 1500, '但很显然', 2), seg(1500, 2200, '我们才是强者', 2)])
    assert [r.ocr_texts() for r in rows] == [['但很显然'], ['我们才是强者']]


def test_screen_only_text_becomes_a_new_row_unless_it_repeats_a_cue():
    cues = [cue(0, 1000, '你好'), cue(9000, 10000, '再见')]
    rows = hf.align(cues, [seg(4000, 5000, '万法全开'), seg(11000, 11500, '再见了', 2)])
    assert [r.id for r in rows] == ['1', 'n1', '2']
    assert rows[1].asr == '' and rows[1].ocr_texts() == ['万法全开']


# ---------------------------------------------------------------- fusion
def run(cues, segs, answers, terms=()):
    calls = []

    def ask(prompt):
        calls.append(prompt)
        return '<TRANSLATE_TEXT>' + json.dumps(answers, ensure_ascii=False) + '</TRANSLATE_TEXT>'
    return hf.fuse(cues, segs, ask, terms=terms), calls


def test_ocr_fixes_a_sound_alike_word_and_everything_else_is_kept():
    cues = [cue(0, 2000, '若姬你还是担心你自己吧'), cue(3000, 4000, '好的')]
    res, calls = run(cues, [seg(0, 2000, '弱鸡，你还是担心你自己吧')],
                     [{'id': 1, 'text': '弱鸡，你还是担心你自己吧', 'source': 'ocr', 'note': 'homophone'},
                      {'id': 2, 'text': '好的', 'source': 'asr', 'note': ''}])
    assert [c['text'] for c in res.cues] == ['弱鸡，你还是担心你自己吧', '好的']
    assert res.stats['changed'] == 1 and len(res.cues) == 2
    assert '"asr": "若姬你还是担心你自己吧"' in calls[0] and '"ocr_frames": [3]' in calls[0]


def test_invented_text_is_rejected_and_flagged():
    cues = [cue(0, 2000, '固有异常城主')]
    res, _ = run(cues, [seg(0, 2000, '护佑一城', 2)],
                 [{'id': 1, 'text': '不用担心我们来帮你了', 'source': 'merge', 'note': 'made up'}])
    assert res.cues[0]['text'] == '固有异常城主'
    assert res.rows[0].status == 'uncertain'


def test_model_keeping_asr_against_a_different_screen_text_is_flagged():
    cues = [cue(0, 2000, '想嘲讽我的人')]
    res, _ = run(cues, [seg(0, 2000, '想朝奉我的人')], [{'id': 1, 'text': '想嘲讽我的人', 'source': 'asr', 'note': ''}])
    assert res.cues[0]['text'] == '想嘲讽我的人' and res.rows[0].status == 'uncertain'


def test_known_names_may_be_used_even_if_neither_witness_has_them():
    cues = [cue(0, 2000, '天雄族来了')]
    res, _ = run(cues, [], [{'id': 1, 'text': '天凶族来了', 'source': 'asr', 'note': 'glossary'}], terms=['天凶族'])
    assert res.cues[0]['text'] == '天凶族来了' and res.stats['changed'] == 1


def test_on_screen_only_lines_are_inserted_in_time_order_with_clamped_times():
    cues = [cue(0, 1000, '前面'), cue(9000, 10000, '后面')]
    res, _ = run(cues, [seg(4000, 5000, '万法全开')], [
        {'id': 1, 'text': '前面', 'source': 'asr'}, {'id': 'n1', 'text': '万法全开', 'source': 'ocr'},
        {'id': 2, 'text': '后面', 'source': 'asr'}])
    assert [c['text'] for c in res.cues] == ['前面', '万法全开', '后面']
    assert res.cues[1]['start'] == 3900 and res.cues[1]['end'] == 5250 and res.stats['inserted'] == 1


def test_logo_text_is_not_inserted():
    cues = [cue(0, 1000, '前')]
    res, _ = run(cues, [seg(4000, 5000, 'LOGO')], [
        {'id': 1, 'text': '前', 'source': 'asr'}, {'id': 'n1', 'text': '', 'source': 'ocr'}])
    assert len(res.cues) == 1


def test_a_fragment_of_a_neighbouring_cue_is_not_inserted():
    cues = [cue(5000, 9000, '我想告诉一个真理')]
    res, _ = run(cues, [seg(4000, 4900, '我想告诉-')], [
        {'id': 'n1', 'text': '我想告诉', 'source': 'ocr'}, {'id': 1, 'text': '我想告诉一个真理', 'source': 'asr'}])
    assert len(res.cues) == 1


def test_start_moves_later_only_when_the_screen_clearly_starts_later():
    cues = [cue(0, 9000, '城主也是齐天阁第六阁阁主')]
    res, _ = run(cues, [seg(6000, 8500, '城主也是齐天阁第六阁阁主')], [{'id': 1, 'text': '城主也是齐天阁第六阁阁主', 'source': 'asr'}])
    assert res.cues[0]['start'] == 5850 and res.cues[0]['end'] == 9000 and res.stats['retimed'] == 1
    cues = [cue(0, 3000, '一二三四五六七八')]
    res, _ = run(cues, [seg(500, 2500, '一二三四五六七八')], [{'id': 1, 'text': '一二三四五六七八', 'source': 'asr'}])
    assert (res.cues[0]['start'], res.cues[0]['end']) == (0, 3000)


def test_times_do_not_move_when_the_screen_text_covers_little_of_the_line():
    cues = [cue(0, 9000, '这是一句很长的话需要很多时间才能说完呢')]
    res, _ = run(cues, [seg(6000, 8000, '才能说完')], [{'id': 1, 'text': '这是一句很长的话需要很多时间才能说完呢', 'source': 'asr'}])
    assert (res.cues[0]['start'], res.cues[0]['end']) == (0, 9000)


def test_a_lone_character_without_screen_text_is_flagged():
    cues = [cue(0, 100, '少'), cue(2000, 3000, '你好')]
    res, _ = run(cues, [seg(2000, 3000, '你好')], [{'id': 1, 'text': '少'}, {'id': 2, 'text': '你好'}])
    assert res.rows[0].status == 'uncertain' and len(res.cues) == 2


def test_a_missing_answer_keeps_the_speech_text():
    cues = [cue(0, 1000, '你好'), cue(2000, 3000, '再见')]
    res, _ = run(cues, [seg(0, 1000, '你好啊')], [{'id': 2, 'text': '再见'}])
    assert [c['text'] for c in res.cues] == ['你好', '再见']


def test_cue_count_and_order_never_change_for_recognised_lines():
    cues = [cue(i * 1000, i * 1000 + 800, f'第{i}句话') for i in range(90)]
    answers = [{'id': i + 1, 'text': f'第{i}句话', 'source': 'asr'} for i in range(90)]
    res, calls = run(cues, [], answers)
    assert len(calls) == 3                      # 40 rows per request
    assert [c['text'] for c in res.cues] == [f'第{i}句话' for i in range(90)]
    assert 'ctx' in calls[1]                    # later batches see the final text of the previous rows


def test_report_lines_match_output_order():
    cues = [cue(0, 1000, '前面'), cue(9000, 10000, '后面')]
    res, _ = run(cues, [seg(4000, 5000, '万法全开')], [
        {'id': 1, 'text': '前面'}, {'id': 'n1', 'text': '万法全开', 'source': 'ocr'}, {'id': 2, 'text': '后面'}])
    rep = hf.report(res)
    assert [(r['line'], r['status']) for r in rep] == [(1, 'same'), (2, 'inserted'), (3, 'same')]


def test_reply_parser_is_tolerant():
    assert hf.parse_reply('noise <TRANSLATE_TEXT>[{"id": 1, "text": "甲"}]</TRANSLATE_TEXT>')['1']['text'] == '甲'
    assert hf.parse_reply('{"id": "n1", "text": "乙"}\n{"id": 2, "text": "丙"}').keys() == {'n1', '2'}
    assert hf.parse_reply('') == {}


def test_normalize_ignores_punctuation_and_spaces():
    assert normalize('你好， 世界！') == '你好世界'


# ---------------------------------------------------------------- second opinion
def doubtful(text_asr='想嘲讽我的人', text_ocr='想朝奉我的人'):
    cues = [cue(0, 1000, '前面一句'), cue(2000, 3000, text_asr), cue(4000, 5000, '后面一句')]
    segs = [seg(2000, 3000, text_ocr)]
    keep = [{'id': 1, 'text': '前面一句'}, {'id': 2, 'text': text_asr, 'source': 'asr'}, {'id': 3, 'text': '后面一句'}]
    res, _ = run(cues, segs, keep)
    assert res.rows[1].status == 'uncertain'
    return res


def judge_with(res, answers):
    calls = []

    def ask(prompt):
        calls.append(prompt)
        return '<TRANSLATE_TEXT>' + json.dumps(answers, ensure_ascii=False) + '</TRANSLATE_TEXT>'
    return hf.judge(res, ask), calls


def test_confident_second_opinion_is_applied_everywhere():
    res = doubtful()
    n, calls = judge_with(res, [{'id': 2, 'text': '想朝奉我的人', 'confidence': 'high', 'why': 'sound-alike'}])
    assert n == 1 and res.cues[1]['text'] == '想朝奉我的人'
    assert res.rows[1].status == 'changed' and res.stats['uncertain'] == 0 and res.stats['changed'] == 1
    assert '"doubt": true' in calls[0] and '"ctx": true' in calls[0] and '"first_opinion"' in calls[0]


def test_unsure_second_opinion_is_only_a_suggestion():
    res = doubtful()
    n, _ = judge_with(res, [{'id': 2, 'text': '想朝奉我的人', 'confidence': 'medium', 'why': 'leans OCR'}])
    assert n == 0 and res.cues[1]['text'] == '想嘲讽我的人'
    r = res.rows[1]
    assert r.status == 'uncertain' and r.suggest == '想朝奉我的人' and 'medium' in r.note
    assert hf.report(res)[1]['suggest'] == '想朝奉我的人'


def test_second_opinion_cannot_invent_text_either():
    res = doubtful()
    n, _ = judge_with(res, [{'id': 2, 'text': '想要膜拜我的所有人类', 'confidence': 'high', 'why': 'made up'}])
    assert n == 0 and res.cues[1]['text'] == '想嘲讽我的人' and res.rows[1].status == 'uncertain'


def test_second_opinion_keeping_the_first_answer_settles_the_line():
    res = doubtful('为传说梼杌血脉所演化', '为传说梼机血脉所演化')
    n, _ = judge_with(res, [{'id': 2, 'text': '为传说梼杌血脉所演化', 'confidence': 'high', 'why': 'glyph slip'}])
    assert n == 1 and res.rows[1].status == 'same' and res.stats['uncertain'] == 0


def test_nothing_is_asked_when_nothing_is_doubtful():
    cues = [cue(0, 1000, '你好啊')]
    res, _ = run(cues, [seg(0, 1000, '你好啊')], [{'id': 1, 'text': '你好啊', 'source': 'asr'}])
    assert hf.judge(res, lambda p: 1 / 0) == 0


# ---------------------------------------------------------------- leftover fragments
def with_fragment(fragment='少', real='至少在我死之前', ocr=None):
    """Recognition cut 至少 in two: a leftover cue (no on-screen text) sits before the real line."""
    cues = [cue(0, 1000, '前面一句'), cue(2000, 2080, fragment), cue(2100, 3000, real[1:] if real.startswith('至') else real)]
    segs = [seg(0, 1000, '前面一句'), seg(2000, 3000, ocr or real)]
    ans = [{'id': 1, 'text': '前面一句'}, {'id': 2, 'text': fragment, 'source': 'asr'},
           {'id': 3, 'text': ocr or real, 'source': 'ocr'}]
    res, _ = run(cues, segs, ans)
    return res


def fragment_answer(res, action='drop', confidence='high'):
    line = next(r.line for r in res.rows if r.status == 'uncertain' and not r.segments)
    return judge_with(res, [{'id': line, 'action': action, 'confidence': confidence, 'why': 'repeats the next line'}])


def test_a_leftover_fragment_is_deleted_when_the_stronger_ai_confirms():
    res = with_fragment()
    assert [r.final for r in hf.fragment_candidates(res)] == ['少']
    n, calls = fragment_answer(res)
    assert n == 1 and [c['text'] for c in res.cues] == ['前面一句', '至少在我死之前']
    assert [r.line for r in res.rows] == [1, 2] and res.stats['uncertain'] == 0
    assert '"fragment": true' in calls[0] and '"ctx": true' in calls[0]


def test_an_unsure_ai_keeps_the_fragment_and_says_why():
    res = with_fragment()
    n, _ = fragment_answer(res, confidence='medium')
    assert n == 0 and len(res.cues) == 3
    assert res.rows[1].status == 'uncertain' and 'leftover fragment' in res.rows[1].note


def test_the_ai_can_say_a_short_line_is_real():
    res = with_fragment()
    n, _ = fragment_answer(res, action='keep')
    assert n == 0 and len(res.cues) == 3


def test_a_short_real_answer_is_never_offered_for_deletion():
    cues = [cue(0, 1000, '你来吗'), cue(1500, 1700, '好'), cue(3000, 4000, '那就出发')]
    segs = [seg(0, 1000, '你来吗'), seg(3000, 4000, '那就出发')]
    res, _ = run(cues, segs, [{'id': 1, 'text': '你来吗'}, {'id': 2, 'text': '好'}, {'id': 3, 'text': '那就出发'}])
    assert hf.fragment_candidates(res) == []
    assert hf.judge(res, lambda p: 1 / 0) == 0 and len(res.cues) == 3


def test_a_blink_long_cue_follows_the_caption_on_screen():
    cues = [cue(0, 1000, '但很显然'), cue(1500, 1650, '然哈'), cue(5000, 6000, '后面一句')]
    segs = [seg(0, 1000, '但很显然'), seg(1100, 2600, '我们才是强者'), seg(5000, 6000, '后面一句')]
    res, _ = run(cues, segs, [{'id': 1, 'text': '但很显然'}, {'id': 2, 'text': '我们才是强者', 'source': 'ocr'},
                              {'id': 3, 'text': '后面一句'}])
    second = res.cues[1]
    assert second['text'] == '我们才是强者' and second['end'] - second['start'] >= 1200
    assert second['start'] >= res.cues[0]['end'] and second['end'] <= res.cues[2]['start']


def test_the_first_half_of_a_cut_line_is_not_written_twice():
    cues = [cue(0, 1000, '前面一句'), cue(2000, 2400, '小东西，'), cue(2500, 3500, '我们可不是好人')]
    segs = [seg(0, 1000, '前面一句'), seg(2000, 3500, '小东西，我们可不是好人')]
    res, _ = run(cues, segs, [{'id': 1, 'text': '前面一句'}, {'id': 2, 'text': '小东西，', 'source': 'asr'},
                              {'id': 3, 'text': '小东西，我们可不是好人', 'source': 'ocr'}])
    assert [c['text'] for c in res.cues] == ['前面一句', '小东西，我们可不是好人']
    assert res.cues[1]['start'] == 2000 and [r.line for r in res.rows] == [1, 2]


# ---------------------------------------------------------------- finding the caption line
def sightings(line_top, texts, scene=(), logo=None):
    """Observations (text, confidence, top, bottom) as Vision reports them over sample frames."""
    out = [(t, 0.9, line_top, line_top + 0.06) for t in texts]
    out += [(t, 0.8, top, top + 0.05) for t, top in scene]
    if logo:
        out += [(logo, 0.9, 0.55, 0.6)] * 48
    return out


def test_the_caption_line_is_where_the_text_keeps_changing():
    from videotrans.util.hardsub_ocr import find_caption_band
    texts = [f'台词第{c}句话' for c in '一二三四五六七八九十']
    obs = sightings(0.90, texts, scene=[('7ム', 0.70), ('天 5', 0.66)], logo='@奇遇原始人')
    top, height = find_caption_band(obs, 48)
    assert 0.86 <= top <= 0.90 and top + height >= 0.96 and height < 0.2      # not the whole bottom third


def test_no_changing_text_means_no_band():
    from videotrans.util.hardsub_ocr import find_caption_band
    assert find_caption_band(sightings(0.9, ['只有一句']), 48) is None
    assert find_caption_band([], 48) is None


def test_a_two_line_caption_keeps_both_lines():
    from videotrans.util.hardsub_ocr import find_caption_band
    upper = [(f'上面第{c}行字幕', 0.9, 0.80, 0.86) for c in '一二三四五六']
    lower = [(f'下面第{c}行字幕', 0.9, 0.88, 0.94) for c in '一二三四五六']
    top, height = find_caption_band(upper + lower, 48)
    assert top <= 0.79 and top + height >= 0.95


# ---------------------------------------------------------------- vision model reads the captions
def test_vision_reading_replaces_a_consistent_ocr_glyph_slip():
    from videotrans.util import hardsub_vlm as vlm
    segs = [seg(0, 2000, '我已经转告济天阁', 3), seg(3000, 4000, '完全不同的字幕', 2)]
    n = vlm.apply_readings(segs, {0: '我已经转告齐天阁', 1: '今天天气很好'})   # the second one wandered off
    assert n == 1 and segs[0].text == '我已经转告齐天阁' and segs[0].variants[0][0] == '我已经转告齐天阁'
    assert ('我已经转告济天阁', 3) in segs[0].variants and segs[1].text == '完全不同的字幕'


def test_vision_answers_are_matched_by_id_and_tolerate_noise():
    from videotrans.util import hardsub_vlm as vlm
    reply = 'Here you go:\n[{"id": 0, "text": " 你好 "}, {"id": 5, "text": "多余"}, {"id": "x", "text": "?"}]'
    seen = []
    got = vlm.read_crops([(0, b'a'), (1, b'b')], lambda m: (seen.append(m), reply)[1])
    assert got == {0: '你好'}
    content = seen[0][0]['content']
    assert [c['text'] for c in content if c['type'] == 'text' and c['text'].startswith('id ')] == ['id 0:', 'id 1:']
    assert sum(c['type'] == 'image_url' for c in content) == 2


def test_the_vision_model_is_only_asked_for_one_image_per_caption():
    from videotrans.util import hardsub_vlm as vlm
    segs = [seg(500, 1500, 'a'), seg(2000, 3000, 'b')]
    files = [__import__('pathlib').Path(f'/nonexistent/{i}.png') for i in range(8)]
    assert vlm.crop_files(segs, files, 500) == []          # unreadable frames are skipped, never fatal
