from videotrans.util import quick_text as qt


def test_vertical_stacks_characters_and_horizontal_keeps_lines():
    v = qt.TextOverlay(text='AB C\nD', vertical=True)
    assert qt.text_lines(v) == ['A', 'B', ' ', 'C', 'D']
    h = qt.TextOverlay(text='one\ntwo\n\n')
    assert qt.text_lines(h) == ['one', 'two']


def test_ass_helpers():
    assert qt.ass_color('#FF8000') == '&H0080FF&'
    assert qt.ass_color('bad') == '&HFFFFFF&'
    assert qt.ass_time(3725.456) == '1:02:05.46'
    assert qt.ass_time(-1) == '0:00:00.00'


def test_build_ass_positions_size_time_and_escapes():
    o = qt.TextOverlay(text='Hi {x}\nbye', start=1.0, end=2.5, x=0.5, y=0.25, size=0.1, color='#00FF00')
    v = qt.TextOverlay(text='A B', vertical=True, start=0, end=1, x=0.9, y=0.1, size=0.05)
    skip = qt.TextOverlay(text='   ', start=0, end=1)
    bad_time = qt.TextOverlay(text='x', start=2, end=2)
    ass = qt.build_ass([o, v, skip, bad_time], 1280, 720)
    assert 'PlayResX: 1280' in ass and 'PlayResY: 720' in ass
    lines = [x for x in ass.splitlines() if x.startswith('Dialogue')]
    assert len(lines) == 2
    assert r'\pos(640,180)' in lines[0] and r'\fs72' in lines[0] and r'\1c&H00FF00&' in lines[0]
    assert '0:00:01.00,0:00:02.50' in lines[0]
    assert r'Hi \{x\}\Nbye' in lines[0]
    assert lines[1].endswith(r'A\N\h\NB')  # vertical: one char per line, space kept as a gap


def test_no_outline_and_size_clamp():
    o = qt.TextOverlay(text='x', outline=False, size=5.0, end=1)
    line = [x for x in qt.build_ass([o], 1000, 1000).splitlines() if x.startswith('Dialogue')][0]
    assert r'\bord0' in line and r'\fs500' in line


def test_unique_output(tmp_path):
    assert qt.unique_output(str(tmp_path), 'v').endswith('v-text.mp4')
    (tmp_path / 'v-text.mp4').write_bytes(b'')
    assert qt.unique_output(str(tmp_path), 'v').endswith('v-text-2.mp4')


def test_render_requires_text(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        qt.render_video('x.mp4', [qt.TextOverlay(text='')], 100, 100, str(tmp_path), str(tmp_path))
