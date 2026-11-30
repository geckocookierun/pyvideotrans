"""Timeline model: linked editing, split/merge, undo/redo, SRT round trip."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest

from videotrans.editor.timeline_model import TimelineModel, split_text, join_text, MIN_CLIP_MS


def cues(*rows):
    return [{'start_time': a, 'end_time': b, 'text': t} for a, b, t in rows]


@pytest.fixture
def m():
    m = TimelineModel()
    m.set_video(20000)
    m.load_cues('cap_src', cues((0, 2000, '你好'), (2000, 4000, '世界'), (5000, 7000, '再见')))
    m.load_cues('cap_tgt', cues((0, 2000, 'Xin chao'), (2000, 4000, 'The gioi'), (5000, 7000, 'Tam biet')))
    return m


def ids(m, k):
    return [c.id for c in m.tracks[k].clips]




def test_translated_caption_hides_the_original_on_the_video(m):
    assert m.caption_at(500) == 'Xin chao'
    assert m.caption_at(2500) == 'The gioi'
    # a gap in the translation must stay empty — never fall back to Chinese
    m.tracks['cap_tgt'].clips[1].text = '   '
    assert m.caption_at(2500) == ''
    m.load_cues('cap_tgt', [])
    assert m.caption_at(500) == '你好'


def test_no_voice_over_before_it_is_generated(m):
    assert m.tracks['voice'].clips == []
    m.set_voice_ready(True)
    assert len(m.tracks['voice'].clips) == 3
    m.set_voice_ready(False)
    assert m.tracks['voice'].clips == []


def test_pairing_and_voice(m):
    m.set_voice_ready(True)
    s, t = m.tracks['cap_src'].clips, m.tracks['cap_tgt'].clips
    assert all(a.link == b.link and a.link for a, b in zip(s, t))
    assert [c.text for c in m.tracks['voice'].clips] == [c.text for c in t]
    assert m.resolve(m.tracks['voice'].clips[0].id) is t[0]


def test_unequal_counts_not_linked():
    m = TimelineModel()
    m.load_cues('cap_src', cues((0, 1000, 'a'), (1000, 2000, 'b')))
    m.load_cues('cap_tgt', cues((0, 2000, 'x')))
    assert m.partners(m.tracks['cap_tgt'].clips[0]) == []


def test_move_moves_partner_and_respects_neighbours(m):
    c = m.tracks['cap_tgt'].clips[2]
    m.move_clip(c.id, 4500)                    # cannot enter previous clip (ends 4000)
    assert c.start == 4500 and c.end == 6500
    m.move_clip(c.id, 100)                     # blocked at previous end
    assert c.start == 4000
    assert m.tracks['cap_src'].clips[2].start == 4000


def test_resize_edges(m):
    c = m.tracks['cap_tgt'].clips[0]
    m.resize_edge(c.id, 'r', 1500)
    assert (c.start, c.end) == (0, 1500)
    assert m.tracks['cap_src'].clips[0].end == 1500
    m.resize_edge(c.id, 'r', 99999)            # blocked by next clip
    assert c.end == 2000
    m.resize_edge(c.id, 'r', c.start + 5)      # min length
    assert c.end == c.start + MIN_CLIP_MS


def test_split_both_tracks(m):
    c = m.tracks['cap_tgt'].clips[0]
    new = m.split(c.id, 1000)
    assert new
    assert len(m.tracks['cap_tgt'].clips) == 4 and len(m.tracks['cap_src'].clips) == 4
    assert [(x.start, x.end) for x in m.tracks['cap_src'].clips[:2]] == [(0, 1000), (1000, 2000)]
    left, right = m.tracks['cap_tgt'].clips[:2]
    assert left.link == m.tracks['cap_src'].clips[0].link
    assert right.link == m.tracks['cap_src'].clips[1].link != left.link
    assert (left.text + ' ' + right.text).split() == ['Xin', 'chao']
    assert m.split(c.id, 50) == 0              # too close to the edge


def test_merge_and_delete(m):
    a = m.tracks['cap_tgt'].clips[0]
    assert m.merge_next(a.id)
    assert len(m.tracks['cap_tgt'].clips) == 2 and len(m.tracks['cap_src'].clips) == 2
    assert a.text == 'Xin chao The gioi' and a.end == 4000
    assert m.tracks['cap_src'].clips[0].text == '你好世界'
    assert m.delete(a.id)
    assert len(m.tracks['cap_tgt'].clips) == 1 and len(m.tracks['cap_src'].clips) == 1
    assert not m.merge_next(m.tracks['cap_tgt'].clips[0].id)   # last cue


def test_unlinked_edit_only_touches_one_track(m):
    m.linked = False
    c = m.tracks['cap_tgt'].clips[0]
    m.resize_edge(c.id, 'r', 1500)
    assert m.tracks['cap_src'].clips[0].end == 2000


def test_undo_redo(m):
    m.set_voice_ready(True)
    c = m.tracks['cap_tgt'].clips[0]
    m.checkpoint(); m.set_text(c.id, 'Hello')
    m.checkpoint(); m.delete(c.id)
    assert len(m.tracks['cap_tgt'].clips) == 2
    m.undo()
    assert len(m.tracks['cap_tgt'].clips) == 3 and m.tracks['cap_tgt'].clips[0].text == 'Hello'
    m.undo()
    assert m.tracks['cap_tgt'].clips[0].text == 'Xin chao'
    assert not m.can_undo() and m.can_redo()
    m.redo(); m.redo()
    assert len(m.tracks['cap_tgt'].clips) == 2
    assert [v.text for v in m.tracks['voice'].clips] == ['The gioi', 'Tam biet']


def test_unchanged_checkpoint_is_dropped(m):
    m.checkpoint()
    m.drop_checkpoint_if_unchanged()
    assert not m.can_undo() and not m.dirty
    m.checkpoint(); m.move_clip(m.tracks['cap_tgt'].clips[2].id, 5500)
    m.drop_checkpoint_if_unchanged()
    assert m.can_undo() and m.dirty


def test_add_caption_fits_gap(m):
    cid = m.add_caption('cap_tgt', 4100, 5000)
    c = m.clip(cid)
    assert c.start == 4100 and c.end == 5000          # clipped by next cue at 5000
    assert m.add_caption('cap_tgt', 1000) != 0         # inside existing clip -> pushed after it
    late = m.clip(m.add_caption('cap_tgt', 6999, 500))
    assert late.start == 7000                          # pushed past the cue that held 6999


def test_srt_round_trip(m):
    m.set_text(m.tracks['cap_tgt'].clips[1].id, '')
    srt = m.to_srt('cap_tgt')
    assert srt.startswith('1\n00:00:00,000 --> 00:00:02,000\nXin chao')
    assert '2\n00:00:05,000 --> 00:00:07,000\nTam biet' in srt   # empty cue dropped, renumbered
    from videotrans.util._srt_parse import get_subtitle_from_srt
    back = get_subtitle_from_srt(srt, is_file=False)
    assert [b['text'] for b in back] == ['Xin chao', 'Tam biet']


def test_text_overlays_round_trip():
    m = TimelineModel()
    m.load_texts([{'text': 'Hi', 'start': 1.0, 'end': 2.5, 'x': 0.2, 'y': 0.3, 'size': 0.08,
                   'color': '#FF0000', 'vertical': True, 'font': 'Arial', 'bold': True, 'outline': True}])
    c = m.tracks['text'].clips[0]
    assert (c.start, c.end, c.text) == (1000, 2500, 'Hi')
    m.set_data(c.id, size=0.1)
    out = m.text_overlays()[0]
    assert out['start'] == 1.0 and out['end'] == 2.5 and out['size'] == 0.1 and out['vertical'] is True


def test_shift_all(m):
    assert m.shift_all('cap_tgt', 500)
    assert m.tracks['cap_tgt'].clips[0].start == 500
    assert m.shift_all('cap_tgt', -9999)
    assert m.tracks['cap_tgt'].clips[0].start == 0


def test_text_helpers():
    assert split_text('hello brave new world', 0.5)[0] in ('hello brave', 'hello brave new')
    assert join_text('你', '好') == '你好' and join_text('a', 'b') == 'a b' and join_text('', 'b') == 'b'


def test_split_text_prefers_punctuation():
    from videotrans.editor.timeline_model import split_text, split_index
    assert split_text('传说，山海之心构建了整个山海世界的秩序与平衡。', 0.17) == ('传说，', '山海之心构建了整个山海世界的秩序与平衡。')
    assert split_text('Tương truyền, Trái Tim Sơn Hải đã tạo nên', 0.3)[0] == 'Tương truyền,'
    assert split_index('abcdef', 2) == ('ab', 'cdef')


def test_split_at_caret_index():
    m = TimelineModel()
    m.set_video(10000)
    m.load_cues('cap_tgt', [{'start_time': 0, 'end_time': 4000, 'text': 'one two three four'}])
    c = m.tracks['cap_tgt'].clips[0]
    assert m.split(c.id, 2000, text_at=8)
    assert [x.text for x in m.tracks['cap_tgt'].clips] == ['one two', 'three four']
