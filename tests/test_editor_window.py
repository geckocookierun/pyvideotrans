"""Offscreen checks of the CapCut-style window: assembly, opening a video, saving captions, review gate."""
import os
import subprocess
import sys
import json
from pathlib import Path

from PySide6.QtCore import Qt

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QMainWindow  # noqa: E402

from videotrans.configure import config  # noqa: E402

config.init_run()

from videotrans.editor.controller import EditorWindowMixin, expand_paths  # noqa: E402
from videotrans.editor.ui import Ui_EditorWindow  # noqa: E402
from videotrans.translator import LANGNAME_DICT  # noqa: E402


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


class Win(EditorWindowMixin, QMainWindow, Ui_EditorWindow):
    def __init__(self):
        super().__init__()
        self.resize(1500, 860)
        self.target_dir = None
        self.rawtitle = 'test'
        self.win_action = None
        self.setupUi(self)
        self._init_editor_window()
        names = list(LANGNAME_DICT.values())
        self.source_language.addItems(names)
        self.target_language.addItems(['-'] + names[:-1])
        self.source_language.setCurrentText(LANGNAME_DICT['en'])
        self.target_language.setCurrentText(LANGNAME_DICT['vi'])


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path, monkeypatch):
    """Never touch the real ``projects/`` folder (active project, recent list, templates)."""
    from videotrans.editor import project_store as store
    from videotrans.util import project_glossary as pg
    root = tmp_path / 'projects'
    monkeypatch.setattr(pg, 'PROJECT_ROOT', root)
    monkeypatch.setattr(pg, 'STATE_FILE', root / '_state.json')
    monkeypatch.setattr(store, 'RECENT_FILE', root / '_recent.json')
    monkeypatch.setattr(store, 'TEMPLATE_DIR', root / '_templates')


@pytest.fixture()
def win(app):
    w = Win()
    w.show()
    app.processEvents()
    yield w
    w.editor.shutdown()
    w.close()


@pytest.fixture(scope='module')
def clip(tmp_path_factory):
    d = tmp_path_factory.mktemp('media')
    path = d / 'clip.mp4'
    r = subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'testsrc=size=320x180:rate=10:duration=6',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=6', '-shortest', '-pix_fmt', 'yuv420p',
                        path.as_posix()], capture_output=True)
    if r.returncode:
        pytest.skip('ffmpeg missing')
    return path


def write_srts(win, clip):
    files = win.editor.files_for(clip.as_posix())
    Path(files['target_dir']).mkdir(parents=True, exist_ok=True)
    Path(files['source_sub']).write_text(
        '1\n00:00:00,500 --> 00:00:02,000\nHello there\n\n2\n00:00:02,500 --> 00:00:04,000\nHow are you\n',
        encoding='utf-8')
    Path(files['target_sub']).write_text(
        '1\n00:00:00,500 --> 00:00:02,000\nXin chao\n\n2\n00:00:02,500 --> 00:00:04,000\nBan khoe khong\n',
        encoding='utf-8')
    return files


def test_shell_hosts_legacy_widgets(win):
    # every re-homed control lives in the visible tree, none is a stray top-level window
    for name in ('startbtn', 'retrybtn', 'btn_get_video', 'tts_type', 'voice_role', 'translate_type',
                 'source_language', 'bgmvolume', 'logo_path', 'project_btn', 'glossary', 'subtitle_type'):
        w = getattr(win, name)
        assert w.window() is win, name
    assert [b.text() for b in win.rail_buttons.values()]
    assert win.pages.count() == 2


def test_open_video_and_captions(win, clip, tmp_path):
    files = write_srts(win, clip)
    win.editor.add_media([clip.as_posix()])
    m = win.model
    assert win.editor.active == clip.as_posix()
    assert m.video_ms > 4000
    assert [c.text for c in m.tracks['cap_tgt'].clips] == ['Xin chao', 'Ban khoe khong']
    assert [c.text for c in m.tracks['cap_src'].clips] == ['Hello there', 'How are you']
    assert m.tracks['cap_src'].clips[0].link == m.tracks['cap_tgt'].clips[0].link

    c = m.tracks['cap_tgt'].clips[0]
    m.checkpoint()
    m.set_text(c.id, 'Xin chao ban')
    assert m.dirty
    assert win.editor.save_captions()
    assert not m.dirty
    assert 'Xin chao ban' in Path(files['target_sub']).read_text(encoding='utf-8')
    assert Path(files['target_sub'] + '.editor-backup').is_file()


def test_text_overlays_persist(win, clip):
    write_srts(win, clip)
    ed = win.editor
    ed.add_media([clip.as_posix()])
    ed.add_text_at(1000)
    assert len(win.model.tracks['text'].clips) == 1
    ed.save_sidecar()
    ed.open_video(clip.as_posix())
    assert len(win.model.tracks['text'].clips) == 1


def test_gate_saves_and_releases(win, clip, monkeypatch):
    from videotrans.configure.config import app_cfg
    files = write_srts(win, clip)
    ed = win.editor
    ed.add_media([clip.as_posix()])

    released = []

    class FakeAction:
        def set_djs_timeout(self):
            released.append(1)

    win.win_action = FakeAction()
    monkeypatch.setattr(app_cfg, 'onlyone_name', clip.as_posix(), raising=False)
    monkeypatch.setattr(app_cfg, 'onlyone_target_sub', files['target_sub'], raising=False)
    assert ed.open_gate('edit_subtitle_target', {})
    assert not win.review_bar.isHidden()
    c = win.model.tracks['cap_tgt'].clips[1]
    win.model.checkpoint()
    win.model.set_text(c.id, 'Sua roi')
    ed.finish_gate(save=True)
    assert released == [1]
    assert win.review_bar.isHidden()
    assert 'Sua roi' in Path(files['target_sub']).read_text(encoding='utf-8')


def test_gate_falls_back_when_diarization(win, clip, monkeypatch):
    from videotrans.configure.config import app_cfg
    files = write_srts(win, clip)
    monkeypatch.setattr(app_cfg, 'onlyone_target_sub', files['target_sub'], raising=False)
    win.enable_diariz.setChecked(True)
    assert not win.editor.open_gate('edit_subtitle_target', {})


def test_voice_volume_is_the_tts_volume_setting(win):
    win.volume_rate.setValue(-50)
    assert abs(win.model.tracks['voice'].volume - 0.5) < 1e-6
    win.model.tracks['voice'].volume = 1.25
    win.editor._inspector_volume('voice', 1.25)
    assert win.volume_rate.value() == 25


def test_expand_paths(tmp_path):
    (tmp_path / 'a.mp4').write_bytes(b'x')
    (tmp_path / 'b.txt').write_text('x')
    assert expand_paths([tmp_path.as_posix()]) == [(tmp_path / 'a.mp4').as_posix()]


def test_caption_box_roundtrip(tmp_path):
    from videotrans.editor import caption_style as cs
    path = (tmp_path / 'ass.json').as_posix()
    base = cs.load(path)                       # missing file -> defaults
    assert cs.read_box(base)['enabled'] is False
    on = cs.apply_box(base, True, '#102030', 0.75, 6)
    assert on['BorderStyle'] == 3 and on['Outline'] == 6.0
    assert on['OutlineColour'] == on['Bottom_OutlineColour'] == '&H40302010&'
    box = cs.read_box(on)
    assert box['enabled'] and box['color'] == '#102030' and abs(box['opacity'] - 0.749) < 0.01 and box['padding'] == 6
    off = cs.apply_box(on, False, '#000000', 1, 1)
    assert off['BorderStyle'] == 1 and off['Outline'] == base['Outline'] and off['OutlineColour'] == base['OutlineColour']
    assert not any(k.startswith('EditorOutline') for k in off)


def test_caption_box_panel_writes_style(win, tmp_path, monkeypatch):
    from videotrans.editor import caption_style as cs
    path = (tmp_path / 'ass.json').as_posix()
    monkeypatch.setattr(cs, 'STYLE_FILE', path)
    panel = win.text_panel
    panel.box_check.setChecked(False)      # the real style file may already have the box on
    panel.box_check.setChecked(True)
    style = cs.load(path)
    assert style['BorderStyle'] == 3
    assert win.player.canvas.caption_style['box']['enabled']
    panel.box_check.setChecked(False)
    assert cs.load(path)['BorderStyle'] == 1
    assert win.player.canvas.caption_style['box'] is None


def test_caption_position_roundtrip():
    from videotrans.editor import caption_style as cs
    base = dict(cs.DEFAULT_STYLE)
    moved = cs.apply_position(base, 0.1, 0.3)
    assert moved['MarginL'] > moved['MarginR'] == 10
    x, b = cs.position_from_style(moved)
    assert abs(x - 0.1) < 0.01 and abs(b - 0.3) < 0.01
    left = cs.apply_position(base, -0.1, 0.05)
    assert left['MarginR'] > left['MarginL'] == 10


def test_drag_caption_saves_position(win, tmp_path, monkeypatch):
    from PySide6.QtCore import QPointF, Qt, QEvent
    from PySide6.QtGui import QMouseEvent
    from videotrans.editor import caption_style as cs
    path = (tmp_path / 'ass.json').as_posix()
    monkeypatch.setattr(cs, 'STYLE_FILE', path)
    cv = win.player.canvas
    cv.caption = 'Some subtitle text'
    cv.grab()                                           # paint once so the hit rectangle exists
    assert not cv._caption_rect.isNull()
    start = cv._caption_rect.center()
    def ev(kind, pos):
        return QMouseEvent(kind, pos, cv.mapToGlobal(pos), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    cv.mousePressEvent(ev(QEvent.MouseButtonPress, start))
    cv.mouseMoveEvent(ev(QEvent.MouseMove, start + QPointF(80, -60)))
    cv.mouseReleaseEvent(ev(QEvent.MouseButtonRelease, start + QPointF(80, -60)))
    style = cs.load(path)
    assert style['MarginL'] > 10 and style['MarginV'] > 10
    assert win.player.canvas.caption_style['xoff'] > 0


def _open_with_captions(win, clip):
    write_srts(win, clip)
    win.editor.add_media([clip.as_posix()])
    win.model.tracks['text'].clips = []        # a sidecar from an earlier test may have left overlays behind
    win.model.linked = True
    return win.model


def test_split_selected_cuts_only_that_clip(win, clip):
    m = _open_with_captions(win, clip)
    m.linked = False
    m.add_text(500, 3000, 'T')
    text = m.tracks['text'].clips[0]
    tgt = m.tracks['cap_tgt'].clips[0]            # 0.5s - 2.0s
    m.select(tgt.id)
    win.timeline.view.playhead = 1000
    win.timeline.run_action('split')
    assert len(m.tracks['cap_tgt'].clips) == 3
    assert len(m.tracks['cap_src'].clips) == 2    # unlinked source captions untouched
    assert len(m.tracks['text'].clips) == 1 and text.end == 3500


def test_split_without_selection_cuts_every_track(win, clip):
    m = _open_with_captions(win, clip)
    m.add_text(500, 3000, 'T')
    m.select(0)
    win.timeline.view.playhead = 1000
    win.timeline.run_action('split')
    assert len(m.tracks['text'].clips) == 2
    assert len(m.tracks['cap_tgt'].clips) == 3
    assert len(m.tracks['cap_src'].clips) == 3     # linked pair cut together, not cut twice
    m.undo()
    assert len(m.tracks['text'].clips) == 1 and len(m.tracks['cap_tgt'].clips) == 2


def test_split_selected_outside_playhead_does_nothing(win, clip):
    m = _open_with_captions(win, clip)
    m.select(m.tracks['cap_tgt'].clips[0].id)
    win.timeline.view.playhead = 3000              # inside the second caption, not the selected one
    win.timeline.run_action('split')
    assert len(m.tracks['cap_tgt'].clips) == 2


def test_old_audio_settings_never_change_the_sound(win, clip):
    # the legacy 30% / 80% defaults of the all-in-one pipeline must not leak into what the editor plays or exports
    write_srts(win, clip)
    win.original_volume.setText('0.3')
    win.bgmvolume.setText('0.8')
    win.keep_original_audio.setChecked(True)
    win.editor.add_media([clip.as_posix()])
    win.editor.pull_volumes()
    for kind in ('video', 'orig', 'vocal', 'music', 'bgm'):
        assert win.model.tracks[kind].volume == 1.0, kind
    assert abs(win.player.audio.volume() - 1.0) < 1e-6


def test_listen_caption_builds_tts_job(win, monkeypatch):
    calls = {}

    class FakeJob:
        def __init__(self, parent=None, queue_tts=None, language=None, tts_type=None):
            calls.update(queue=queue_tts, lang=language)
            self.uito = type('S', (), {'connect': lambda s, f: calls.update(done=f)})()

        def start(self):
            calls['started'] = True

    import videotrans.util.ListenVoice as lv
    monkeypatch.setattr(lv, 'ListenVoice', FakeJob)
    win.voice_role.addItems(['No', 'vi-VN-HoaiMyNeural'])
    win.voice_role.setCurrentText('vi-VN-HoaiMyNeural')
    win.editor.listen_caption('Xin chao')
    assert calls['started'] and calls['queue'][0]['text'] == 'Xin chao'
    assert calls['queue'][0]['role'] == 'vi-VN-HoaiMyNeural' and calls['lang']
    calls['done']('ok')
    assert win.inspector.cap_listen.isEnabled()


def test_ai_round_trip_changes_text_only(win, clip, monkeypatch):
    from videotrans.editor import ai_bridge
    from PySide6.QtWidgets import QApplication, QMessageBox
    m = _open_with_captions(win, clip)
    rows, line_to_clip = ai_bridge.review_rows(m)
    assert [r.line for r in rows] == [1, 2]
    assert rows[0].source == 'Hello there' and rows[0].text == 'Xin chao'
    start_before = [(c.start, c.end) for c in m.tracks['cap_tgt'].clips]

    monkeypatch.setattr(QMessageBox, 'information', staticmethod(lambda *a, **k: 0))
    monkeypatch.setattr(QMessageBox, 'question', staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(win.editor, '_ask_ai_reply', lambda clip_text: '1|Xin chào các bạn\n2|Ban khoe khong')
    win.editor.paste_from_ai()
    assert [c.text for c in m.tracks['cap_tgt'].clips] == ['Xin chào các bạn', 'Ban khoe khong']
    assert [(c.start, c.end) for c in m.tracks['cap_tgt'].clips] == start_before
    assert len(win.timeline.view.flagged) == 1
    win.editor.revert_ai()
    assert [c.text for c in m.tracks['cap_tgt'].clips][0] == 'Xin chao'
    assert not win.timeline.view.flagged


def test_copy_for_ai_puts_prompt_on_clipboard(win, clip, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    _open_with_captions(win, clip)
    monkeypatch.setattr(QMessageBox, 'information', staticmethod(lambda *a, **k: 0))
    win.editor.copy_for_ai()
    text = QApplication.clipboard().text()
    assert '[1]' in text and 'Hello there' in text and 'Xin chao' in text


def test_paste_dialog_prefills_only_answer_like_clipboard(app):
    from videotrans.editor.dialogs import PasteAIDialog
    assert PasteAIDialog(None, '1|abc').reply() == '1|abc'
    assert PasteAIDialog(None, 'random text').reply() == ''


def test_fusion_report_marks_lines_and_lists_them(win, clip):
    import json
    from videotrans.task._stage_hardsub import fusion_file_for
    files = write_srts(win, clip)
    win.editor.add_media([clip.as_posix()])
    fusion_file_for(files['source_sub']).write_text(json.dumps({
        'stats': {'changed': 1, 'inserted': 0, 'uncertain': 1, 'retimed': 0},
        'rows': [{'line': 1, 'status': 'changed', 'asr': 'Hello thre', 'ocr': ['Hello there'], 'final': 'Hello there'},
                 {'line': 2, 'status': 'uncertain', 'asr': 'How are you', 'ocr': ['How are yu'], 'final': 'How are you',
                  'note': 'kept ASR', 'suggest': 'How are you?'}]}), encoding='utf-8')
    win.editor.reload_captions()
    summary = win.editor._load_fusion(files['source_sub'])
    src = win.model.tracks['cap_src'].clips
    view = win.timeline.view
    assert view.flagged == {src[0].id} and view.review == {src[1].id}
    assert win.captions_panel.ocr_list.count() == 2 and '1 corrected' in summary
    assert 'How are you?' in win.captions_panel.ocr_list.item(1).text()
    assert win.captions_panel.ocr_list.item(1).data(Qt.UserRole) == src[1].start
    win.editor.reload_captions()
    assert not view.flagged and not view.review and win.captions_panel.ocr_list.count() == 0
    fusion_file_for(files['source_sub']).unlink()


def test_pipeline_step_writes_fused_srt_and_report(tmp_path):
    from types import SimpleNamespace
    from videotrans.task._stage_hardsub import HardsubMixin, fusion_file_for
    from videotrans.util import hardsub_fusion as hf
    from videotrans.util._srt_parse import get_subtitle_from_srt
    srt = tmp_path / 'zh-cn.srt'
    srt.write_text('1\n00:00:00,000 --> 00:00:02,000\n若姬快走\n', encoding='utf-8')

    class Step(HardsubMixin):
        cfg = SimpleNamespace(source_sub=str(srt))
        source_srt_list = get_subtitle_from_srt(str(srt))
        signals = []

        def signal(self, text='', type=''):
            self.signals.append(text)

        def _save_srt_target(self, items, path):
            from videotrans.util._srt_parse import get_srt_from_list
            Path(path).write_text(get_srt_from_list(items), encoding='utf-8')

    step = Step()
    from videotrans.util.hardsub_ocr import OcrSegment
    result = hf.fuse(step.source_srt_list, [OcrSegment(0, 2000, '弱鸡快走', [('弱鸡快走', 3)])],
                     lambda p: '[{"id": 1, "text": "弱鸡快走", "source": "ocr", "note": "x"}]')
    step._apply_fusion(result, hf)
    assert '弱鸡快走' in srt.read_text(encoding='utf-8')
    assert step.source_srt_list[0]['text'] == '弱鸡快走'
    assert json.loads(fusion_file_for(str(srt)).read_text(encoding='utf-8'))['stats']['changed'] == 1
    assert any('1 corrected' in s for s in step.signals)


def test_pipeline_step_is_skipped_for_audio(tmp_path):
    from types import SimpleNamespace
    from videotrans.task import _stage_hardsub as mod

    class Step(mod.HardsubMixin):
        cfg = SimpleNamespace(name=str(tmp_path / 'a.mp3'), translate_type=10, source_sub='x')
        source_srt_list = [{'end_time': 1000}]
        is_audio_trans = False
        called = False

        def _exit(self):
            return False

        def signal(self, **kw):
            Step.called = True

    (tmp_path / 'a.mp3').write_bytes(b'x')
    step = Step()
    step.hardsub_check()                       # not a video file -> nothing happens
    assert not Step.called


# ---------------------------------------------------------------- separate steps / export
class _FakeActions:
    """Stands in for ``win_action``: the editor only needs the settings and the checks."""

    def collect_cfg(self):
        return {'source_language_code': 'en', 'target_language_code': 'vi', 'keep_original_audio': True,
                'is_separate': True, 'embed_bgm': True, 'background_music': '/x/music.mp3',
                'translate_type': 0, 'clear_cache': True}

    def check_reccogn(self):
        return True

    def check_tts(self):
        return True


def _wait_for_step(win, app, timeout=10.0):
    import time
    end = time.time() + timeout
    while win.editor.stage_job is not None and time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    assert win.editor.stage_job is None, 'the step did not finish'


@pytest.fixture()
def stepwin(win, clip, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win.win_action = _FakeActions()
    monkeypatch.setattr(win.editor, '_persist', lambda cfg: None)
    monkeypatch.setattr(QMessageBox, 'question', staticmethod(lambda *a, **k: QMessageBox.Yes))
    win.notices = []
    monkeypatch.setattr(win.editor, '_notify', lambda *a, **k: win.notices.append((a, k)))
    return win


def test_every_module_has_its_own_run_button_and_start_became_export(win):
    cp, ap = win.captions_panel, win.audio_panel
    for b in (cp.run_recognize_btn, cp.run_ocr_btn, cp.run_translate_btn, ap.run_voice_btn):
        assert b.window() is win and b.isEnabled()
    assert win.startbtn.text() == 'Export'
    assert not win.output_btn.isVisible() and not win.retrybtn.isVisible()


def test_translate_step_lands_on_the_timeline(stepwin, clip, app, monkeypatch):
    from videotrans.task import stage_job
    files = write_srts(stepwin, clip)
    ed = stepwin.editor
    ed.add_media([clip.as_posix()])
    seen = {}

    def fake_run(kind, cfg, file, opts=None):
        seen.update(kind=kind, cfg=cfg, opts=opts, uuid=file['uuid'])
        Path(files['target_sub']).write_text(
            '1\n00:00:00,500 --> 00:00:02,000\nXin chao ban\n\n2\n00:00:02,500 --> 00:00:04,000\nBan khoe khong\n',
            encoding='utf-8')
        return files['target_sub']

    monkeypatch.setattr(stage_job, 'run_step', fake_run)
    assert ed.run_step('translate')
    assert not stepwin.timeline.isEnabled() and not stepwin.captions_panel.run_translate_btn.isEnabled()
    assert not stepwin.stage_bar.isHidden()
    _wait_for_step(stepwin, app)
    assert seen['kind'] == 'translate'
    assert [c.text for c in stepwin.model.tracks['cap_tgt'].clips][0] == 'Xin chao ban'
    assert stepwin.timeline.isEnabled() and stepwin.captions_panel.run_translate_btn.isEnabled()
    assert stepwin.stage_bar.isHidden()


def test_a_second_step_waits_while_one_runs_and_stop_cancels(stepwin, clip, app, monkeypatch):
    import threading
    from videotrans.configure.config import app_cfg
    from videotrans.task import stage_job
    write_srts(stepwin, clip)
    ed = stepwin.editor
    ed.add_media([clip.as_posix()])
    gate = threading.Event()

    def slow(kind, cfg, file, opts=None):
        gate.wait(5)
        if file['uuid'] in app_cfg.stoped_uuid_set:
            raise stage_job.Cancelled()
        return ''

    monkeypatch.setattr(stage_job, 'run_step', slow)
    assert ed.run_step('voice')
    assert ed.run_step('translate') is False            # busy
    ed.stop_step()
    gate.set()
    _wait_for_step(stepwin, app)
    assert not stepwin.notices                           # a stop is not an error
    assert ed.run_step('ocr')                            # free again
    _wait_for_step(stepwin, app)


def test_a_failed_step_tells_the_user(stepwin, clip, app, monkeypatch):
    from videotrans.task import stage_job
    write_srts(stepwin, clip)
    ed = stepwin.editor
    ed.add_media([clip.as_posix()])

    def boom(kind, cfg, file, opts=None):
        raise RuntimeError('no key')

    monkeypatch.setattr(stage_job, 'run_step', boom)
    assert ed.run_step('translate')
    _wait_for_step(stepwin, app)
    assert stepwin.notices and 'no key' in stepwin.notices[0][0][1]
    assert stepwin.timeline.isEnabled()


def test_export_gathers_the_timeline(stepwin, clip, app, monkeypatch):
    from videotrans.task import stage_job
    files = write_srts(stepwin, clip)
    Path(files['target_dir'], 'editor.json').unlink(missing_ok=True)      # overlays / sound left by an earlier test
    ed = stepwin.editor
    ed.add_media([clip.as_posix()])
    subprocess.run(['ffmpeg', '-y', '-i', clip.as_posix(), '-vn', files['dub_audio']], capture_output=True, check=True)
    if not stepwin.subtitle_type.count():
        stepwin.subtitle_type.addItems(['none', 'hard', 'soft', 'hard x2', 'soft x2'])
    ed.files = ed.files_for(clip.as_posix())
    m = stepwin.model
    m.tracks['voice'].volume = 0.5
    ed.audio_action('audio_extract')
    m.tracks['orig'].muted = True
    ed.add_text_at(500)
    got = {}

    def fake_run(kind, cfg, file, opts=None):
        got.update(kind=kind, cfg=cfg, opts=opts)
        return Path(files['target_dir'], 'out.mp4').as_posix()

    monkeypatch.setattr(stage_job, 'run_step', fake_run)
    summary = ed._export_summary()
    assert 'Voice-over: 50%' in summary and 'Original audio: muted' in summary and 'Text overlays: 1' in summary
    assert ed.run_export({'name': 'out', 'export_video': True, 'subtitle_type': 2, 'burn_text': True,
                          'resolution': '720p'})
    _wait_for_step(stepwin, app)
    o = got['opts']
    assert got['kind'] == 'export'
    assert o['voice'] is True and o['voice_volume'] == 0.5
    assert o['layers'] == [{'kind': 'voice', 'volume': 0.5}]       # the original track is muted on the timeline
    assert got['cfg']['keep_original_audio'] is False and got['cfg']['is_separate'] is False
    assert got['cfg']['embed_bgm'] is False and got['cfg']['background_music'] == ''
    assert got['cfg']['original_audio_volume'] == 1.0 and got['cfg']['backaudio_volume'] == 1.0
    assert len(o['overlays']) == 1 and o['out_dir'] == files['target_dir']
    assert stepwin.subtitle_type.currentIndex() == 2
    assert stepwin.notices                                # "Exported: ..." with a show-in-folder button

    m.tracks['voice'].muted = True
    assert ed.run_export({'name': 'out', 'export_video': True, 'burn_text': False})
    _wait_for_step(stepwin, app)
    assert got['opts']['voice'] is False and got['opts']['overlays'] == []


def test_export_without_voice_over_uses_original_sound(stepwin, clip, app, monkeypatch):
    from videotrans.task import stage_job
    files = write_srts(stepwin, clip)
    Path(files['dub_audio']).unlink(missing_ok=True)      # the clip folder is shared between tests
    Path(files['target_dir'], 'editor.json').unlink(missing_ok=True)
    ed = stepwin.editor
    ed.add_media([clip.as_posix()])
    got = {}
    ed.files = ed.files_for(clip.as_posix())
    monkeypatch.setattr(stage_job, 'run_step', lambda kind, cfg, file, opts=None: got.update(opts=opts) or '')
    assert 'not generated yet' in ed._export_summary()
    assert ed.run_export({'name': 'x', 'export_video': True})
    _wait_for_step(stepwin, app)
    assert got['opts']['voice'] is False
    assert got['opts']['layers'] == [{'kind': 'video', 'volume': 1.0}]      # nothing touched: the video as it is


def test_the_export_dialog_options(win):
    d = win.export_dialog
    win.subtitle_type.addItems(['No subtitles', 'Hard subtitles', 'Soft subtitles'])   # added after the window is built
    win.subtitle_type.setCurrentIndex(2)
    d.prepare('episode 1', 'Voice-over: 100%')
    d.resolution.setCurrentIndex(d.resolution.findData('720p'))
    d.audio_check.setChecked(True)
    d.srt_check.setChecked(True)
    d.srt_source.setChecked(True)
    o = d.options()
    assert o['name'] == 'episode 1' and o['resolution'] == '720p' and o['audio_format'] == 'm4a'
    assert d.captions.count() == 3 and o['subtitle_type'] == 2
    assert o['srt_source'] and o['srt_target'] and o['export_video']
    d.video_check.setChecked(False)
    assert not d.resolution.isEnabled()
    assert not d.options()['export_video']


def test_source_check_prompt_marks_only_the_doubtful_lines(win, clip, monkeypatch):
    import json
    from PySide6.QtWidgets import QApplication, QMessageBox
    from videotrans.task._stage_hardsub import fusion_file_for
    files = write_srts(win, clip)
    win.editor.add_media([clip.as_posix()])
    fusion_file_for(files['source_sub']).write_text(json.dumps({
        'stats': {}, 'rows': [
            {'line': 1, 'status': 'same', 'asr': 'Hello there', 'ocr': ['Hello there'], 'final': 'Hello there'},
            {'line': 2, 'status': 'uncertain', 'asr': 'How are you', 'ocr': ['How are yu'], 'final': 'How are you',
             'suggest': 'How are you?'}]}), encoding='utf-8')
    win.editor.reload_captions()
    monkeypatch.setattr(QMessageBox, 'information', staticmethod(lambda *a, **k: 0))
    win.editor.copy_source_for_ai()
    text = QApplication.clipboard().text()
    assert '[2] CHECK' in text and '[1] CHECK' not in text
    assert 'ASR: How are you' in text and 'ON SCREEN: How are yu' in text and 'AUTOMATIC SUGGESTION' in text
    assert '[1] Hello there' in text                     # the whole script is the context

    monkeypatch.setattr(QMessageBox, 'question', staticmethod(lambda *a, **k: QMessageBox.Yes))
    # line 1 is not up for a decision: an answer for it is ignored
    monkeypatch.setattr(win.editor, '_ask_ai_reply', lambda t: '1|Changed\n2|How are you, friend')
    src = win.model.tracks['cap_src'].clips
    win.timeline.view.review = {src[1].id}
    win.editor.paste_source_from_ai()
    assert [c.text for c in src] == ['Hello there', 'How are you, friend']
    assert src[1].id in win.timeline.view.flagged and src[1].id not in win.timeline.view.review
    fusion_file_for(files['source_sub']).unlink()


def test_source_check_without_evidence_asks_about_every_line(win, clip, monkeypatch):
    from videotrans.editor import ai_bridge
    _open_with_captions(win, clip)
    rows, _map = ai_bridge.source_rows(win.model, [])
    assert [r.doubt for r in rows] == [True, True]
    # evidence that no longer matches the caption is not trusted
    rows, _map = ai_bridge.source_rows(win.model, [
        {'line': 2, 'status': 'uncertain', 'asr': 'x', 'ocr': ['y'], 'final': 'something else'}])
    assert [r.doubt for r in rows] == [True, True] and rows[1].ocr == []


# ---------------------------------------------------------------- reference captions from Gemini
def test_reference_captions_replace_the_words_and_keep_the_speech_timing(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from videotrans.editor import dialogs
    win.model.load_cues('cap_src', [{'start_time': 0, 'end_time': 2000, 'text': '想嘲讽我的人从山海彼岸而来'},
                                    {'start_time': 5000, 'end_time': 6000, 'text': '哈哈哈'}])
    win.model.load_cues('cap_tgt', [])
    ed = win.editor
    monkeypatch.setattr(dialogs.PasteAIDialog, 'exec', lambda self: True)
    monkeypatch.setattr(dialogs.PasteAIDialog, 'reply', lambda self: '1. 想朝奉我的人\n从山海彼岸而来\n[00:20] 万法全开')
    monkeypatch.setattr(QMessageBox, 'question', staticmethod(lambda *a, **k: QMessageBox.Yes))
    ed.paste_reference()
    clips = win.model.tracks['cap_src'].clips
    texts = [c.text for c in clips]
    assert '想朝奉我的人，从山海彼岸而来' in texts and '万法全开' in texts and '哈哈哈' in texts
    first = next(c for c in clips if c.text.startswith('想朝奉'))
    assert first.start < 100 and 1900 <= first.end <= 2100
    guessed = next(c for c in clips if c.text == '万法全开')
    assert guessed.id in win.timeline.view.review and 19000 <= guessed.start <= 21000
    win.model.undo()
    assert [c.text for c in win.model.tracks['cap_src'].clips] == ['想嘲讽我的人从山海彼岸而来', '哈哈哈']


def test_reference_needs_recognised_speech_first(win):
    win.model.load_cues('cap_src', [])
    win.editor.paste_reference()
    assert win.model.tracks['cap_src'].clips == []


# ---------------------------------------------------------------- sound, the CapCut way
def _open(win, clip):
    write_srts(win, clip)
    Path(win.editor.files_for(clip.as_posix())['target_dir'], 'vocal.wav').unlink(missing_ok=True)
    Path(win.editor.files_for(clip.as_posix())['target_dir'], 'instrument.wav').unlink(missing_ok=True)
    Path(win.editor.files_for(clip.as_posix())['target_dir'], 'editor.json').unlink(missing_ok=True)
    win.editor.add_media([clip.as_posix()])
    win.editor.pull_volumes()


def _rows(win):
    return {k for k, r in win.audio_panel.mix_rows.items() if not r.isHidden()}


def test_a_fresh_video_is_only_a_video(win, clip):
    _open(win, clip)
    m = win.model
    assert m.audio_state == 'video'
    assert all(not m.tracks[k].clips for k in ('orig', 'vocal', 'music', 'bgm'))
    shown = win.timeline.view.visible_tracks()
    assert 'video' in shown and not any(k in shown for k in ('orig', 'vocal', 'music', 'bgm'))
    ap = win.audio_panel
    assert ap.extract_btn.isEnabled() and ap.separate_btn.isEnabled() and ap.merge_btn.isHidden()
    assert _rows(win) == {'video'}
    assert win.player.audio.volume() == 1.0                        # the video sounds as it always did


def test_extract_audio_adds_the_track_and_keeps_the_loudness(win, clip):
    _open(win, clip)
    m, ap = win.model, win.audio_panel
    ap.mix_rows['video'].slider.setValue(70)                       # the one thing the user drags
    assert abs(m.tracks['video'].volume - 0.7) < 1e-6 and abs(win.player.audio.volume() - 0.7) < 1e-6
    ap.extract_btn.click()
    assert m.audio_state == 'extracted'
    assert [c.text for c in m.tracks['orig'].clips] == [clip.name]
    assert m.tracks['orig'].clips[0].end == m.video_ms
    assert abs(m.tracks['orig'].volume - 0.7) < 1e-6              # carried over, not reset to a default
    assert abs(win.player.audio.volume() - 0.7) < 1e-6            # still the same sound in the preview
    assert m.is_silent('video') and not m.is_silent('orig')
    assert _rows(win) == {'orig'} and ap.extract_btn.isHidden() and not ap.merge_btn.isHidden()
    ap.mix_rows['orig'].mute.click()
    assert win.player.audio.volume() == 0.0 and m.layers() == []
    ap.merge_btn.click()
    assert m.audio_state == 'video' and not m.tracks['orig'].clips
    assert m.tracks['video'].muted is True and m.tracks['video'].volume == 0.7     # the mute came back with it


def test_audio_state_and_volumes_are_remembered_per_video(win, clip, tmp_path):
    _open(win, clip)
    win.editor.audio_action('audio_extract')
    win.audio_panel.mix_rows['orig'].slider.setValue(130)
    music = tmp_path / 'm.wav'
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=330:duration=2', music.as_posix()],
                   capture_output=True, check=True)
    win.back_audio.setText(music.as_posix())
    win.audio_panel.mix_rows['bgm'].slider.setValue(40)
    win.editor.save_sidecar()
    win.editor.open_video(clip.as_posix())                         # reopened: everything as it was left
    m = win.model
    assert m.audio_state == 'extracted' and abs(m.tracks['orig'].volume - 1.3) < 1e-6
    assert abs(m.tracks['bgm'].volume - 0.4) < 1e-6 and win.back_audio.text() == music.as_posix()
    assert m.tracks['bgm'].clips
    # another video does not inherit the music or the volumes
    other = tmp_path / 'other.mp4'
    other.write_bytes(clip.read_bytes())
    win.editor.add_media([other.as_posix()])
    assert win.back_audio.text() == '' and not m.tracks['bgm'].clips and m.audio_state == 'video'
    assert m.tracks['orig'].volume == 1.0 and m.tracks['bgm'].volume == 1.0


def _fake_stems(win, clip):
    d = Path(win.editor.files_for(clip.as_posix())['target_dir'])
    d.mkdir(parents=True, exist_ok=True)
    for name, hz in (('vocal.wav', 440), ('instrument.wav', 220)):
        subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', f'sine=frequency={hz}:duration=6', (d / name).as_posix()],
                       capture_output=True, check=True)


def test_separating_gives_vocals_and_music_at_the_same_loudness(stepwin, clip, app, monkeypatch):
    from videotrans.task import stage_job
    _open(stepwin, clip)
    ed, m = stepwin.editor, stepwin.model
    ed.files = ed.files_for(clip.as_posix())
    stepwin.audio_panel.mix_rows['video'].slider.setValue(80)
    ran = {}

    def fake_run(kind, cfg, file, opts=None):
        ran.update(kind=kind, cfg=cfg, opts=opts or {})
        _fake_stems(stepwin, clip)
        return ''

    monkeypatch.setattr(stage_job, 'run_step', fake_run)
    stepwin.audio_panel.separate_btn.click()
    _wait_for_step(stepwin, app)
    assert ran['kind'] == 'separate' and ran['cfg']['is_separate'] is False      # the step turns it on itself
    assert m.audio_state == 'separated'
    assert [c.text for c in m.tracks['vocal'].clips] == ['Vocals'] and m.tracks['music'].clips
    assert abs(m.tracks['vocal'].volume - 0.8) < 1e-6 and abs(m.tracks['music'].volume - 0.8) < 1e-6
    assert stepwin.player.audio.volume() == 0.0                      # the video itself is silent now
    assert stepwin.player.has_layer('vocal') and stepwin.player.has_layer('music')
    assert _rows(stepwin) == {'vocal', 'music'}
    assert [x['kind'] for x in m.layers()] == ['vocal', 'music']
    m.tracks['vocal'].muted = True
    assert [x['kind'] for x in m.layers()] == ['music']              # CapCut: mute the voices, keep the music
    # asking again always re-runs (old noisy stems must be replaceable)
    ran.clear()
    ed.audio_action('audio_separate')
    _wait_for_step(stepwin, app)
    assert ran['kind'] == 'separate' and ran['opts'].get('redo') is True
    assert m.audio_state == 'separated'
    assert stepwin.audio_panel.separate_btn.text() == 'Separate again'


def test_export_sends_every_sound_at_its_own_volume(stepwin, clip, app, monkeypatch, tmp_path):
    from videotrans.task import stage_job
    _open(stepwin, clip)
    ed, m = stepwin.editor, stepwin.model
    ed.files = ed.files_for(clip.as_posix())
    Path(ed.files['dub_audio']).unlink(missing_ok=True)
    music = tmp_path / 'm.wav'
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=330:duration=2', music.as_posix()],
                   capture_output=True, check=True)
    stepwin.back_audio.setText(music.as_posix())
    stepwin.audio_panel.musicLoopChanged.emit(True)
    m.tracks['bgm'].volume = 0.25
    got = {}
    monkeypatch.setattr(stage_job, 'run_step', lambda kind, cfg, file, opts=None: got.update(opts=opts) or '')
    assert ed.run_export({'name': 'x', 'export_video': True})
    _wait_for_step(stepwin, app)
    o = got['opts']
    assert o['layers'] == [{'kind': 'video', 'volume': 1.0}, {'kind': 'bgm', 'volume': 0.25}]
    assert o['bgm_path'] == music.as_posix() and o['bgm_loop'] is True and o['voice'] is False
    summary = ed._export_summary()
    assert 'Video sound: 100%' in summary and 'Added music: 25%' in summary


def test_voice_over_hint_keeps_the_original_sound(win, clip):
    _open(win, clip)
    hint = win.editor._voice_hint()
    assert 'own volume' in hint and 'mute' not in hint.lower()
