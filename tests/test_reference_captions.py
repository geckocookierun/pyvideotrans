from videotrans.util import reference_captions as rc


def cue(start, end, text):
    return {'start_time': start, 'end_time': end, 'text': text}


SPEECH = [cue(0, 2000, '传说山海之心构建了整个山海世界'), cue(2500, 4500, '由十二至强山海兽守护'),
          cue(5000, 5600, '哈哈哈哈'), cue(8000, 10000, '想嘲讽我的人从山海彼岸而来')]


# ---------------------------------------------------------------- reading what the AI pasted
def test_plain_lines_pass_through():
    assert rc.parse_reference('你好\n\n世界') == ['你好', '世界']


def test_numbering_timestamps_fences_and_translation_are_dropped():
    pasted = '```\n1\n00:00:01,000 --> 00:00:02,000\n传说山海之心\n```\n[00:08] 他们有一天 — Một ngày nọ\n3. 想朝奉我的人\n- 一步一叩首'
    assert rc.parse_reference(pasted) == ['传说山海之心', '他们有一天', '想朝奉我的人', '一步一叩首']


def test_scene_title_notes_are_removed_but_the_rough_time_is_kept_as_a_hint():
    got = rc.parse_reference_hints('[01:53] 恶州 (tiêu đề chuyển cảnh)\n[05:00] 万法全开')
    assert got == [('恶州', 113000), ('万法全开', 300000)]


# ---------------------------------------------------------------- the alignment
def test_words_come_from_the_reference_and_times_from_the_speech():
    res = rc.align(['传说山海之心构建了整个山海世界', '由十二至强山海兽守护', '想朝奉我的人从山海彼岸而来'], SPEECH)
    texts = [c['text'] for c in res.cues]
    assert '想朝奉我的人从山海彼岸而来' in texts            # the speech had 嘲讽, the reference has 朝奉
    last = res.cues[-1]
    assert 7900 <= last['start'] <= 8200 and 9900 <= last['end'] <= 10200
    assert all(c['timed'] for c in res.cues)


def test_laughter_the_captions_do_not_show_is_kept_and_other_unwritten_speech_is_reported():
    res = rc.align(['传说山海之心构建了整个山海世界', '由十二至强山海兽守护', '想朝奉我的人从山海彼岸而来'], SPEECH)
    assert any(c['text'] == '哈哈哈哈' and 5000 <= c['start'] <= 5100 for c in res.cues)
    assert res.unwritten == []
    res = rc.align(['传说山海之心构建了整个山海世界'], SPEECH)
    assert '由十二至强山海兽守护' in res.unwritten


def test_pieces_of_one_sentence_are_joined_but_a_pause_keeps_them_apart():
    speech = [cue(0, 1000, '我觉得混乱'), cue(1000, 1800, '很好'), cue(4000, 5000, '换个说法')]
    res = rc.align(['我觉得混乱', '很好', '换个说法'], speech)
    assert [c['text'] for c in res.cues] == ['我觉得混乱，很好', '换个说法']


def test_a_finished_sentence_is_not_joined_to_the_next():
    speech = [cue(0, 1000, '我同意。'), cue(1000, 2000, '我们走吧')]
    res = rc.align(['我同意。', '我们走吧'], speech)
    assert len(res.cues) == 2


def test_a_line_the_speech_did_not_hear_is_placed_by_the_rough_time_when_there_is_one():
    speech = [cue(0, 1000, '前面一句话'), cue(20000, 21000, '后面一句话')]
    guess = rc.align(['前面一句话', '万法全开', '后面一句话'], speech)
    assert guess.unheard == ['万法全开'] and [c['timed'] for c in guess.cues] == [True, False, True]
    hinted = rc.align(['前面一句话', '万法全开', '后面一句话'], speech, hints=[None, 15000, None])
    mid = next(c for c in hinted.cues if c['text'] == '万法全开')
    assert 14900 <= mid['start'] <= 15100 and not mid['timed']


def test_times_never_overlap_or_run_backwards():
    res = rc.align(['传说山海之心构建了整个山海世界', '由十二至强山海兽守护', '想朝奉我的人从山海彼岸而来', '多出来的一句'], SPEECH)
    for a, b in zip(res.cues, res.cues[1:]):
        assert a['start'] < a['end'] <= b['start'] + 1
    assert all(c['end'] > c['start'] for c in res.cues)


def test_nothing_pasted_gives_nothing():
    assert rc.align([], SPEECH).cues == []


def test_the_prompt_asks_for_text_only_and_carries_the_glossary():
    p = rc.build_prompt('Chinese', ['齐天阁', '天凶族'])
    assert 'NO timestamps' in p and 'Chinese' in p and '齐天阁; 天凶族' in p


def test_a_guessed_line_is_as_long_as_it_takes_to_say_not_the_whole_gap():
    speech = [cue(0, 1000, '前面一句话'), cue(60000, 61000, '后面一句话')]
    res = rc.align(['前面一句话', '万法全开', '后面一句话'], speech)
    guess = next(c for c in res.cues if c['text'] == '万法全开')
    assert not guess['timed'] and 800 <= guess['end'] - guess['start'] <= 1500


def test_a_stray_single_character_is_not_a_caption():
    speech = [cue(0, 1000, '前面一句话'), cue(1500, 2500, '后面一句话')]
    res = rc.align(['前面一句话', '天', '后面一句话'], speech)
    assert all(c['text'] != '天' for c in res.cues)
