"""Glue between the CapCut-style shell and the unchanged pipeline.

The controller owns *editor* state (imported videos, which one is open, caption tracks, the
review step while the pipeline is paused) and delegates every real job to ``win.win_action``.
"""
import json
import shutil
import threading
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QCheckBox, QInputDialog, QListWidgetItem, QMessageBox)

from videotrans.configure import constants
from videotrans.configure.config import app_cfg, logger, params, tr
from videotrans.configure.signal_hub import SignalHub
from videotrans.editor import ai_bridge, caption_style, media_probe
from videotrans.editor import project_store as store
from videotrans.editor.player import overlay_from_dict
from videotrans.editor.strings import trf
from videotrans.editor.timeline_model import AUDIO_STATES
from videotrans.util import project_glossary as pg

MEDIA_EXTS = {e.lower() for e in constants.VIDEO_EXTS + constants.AUDIO_EXITS}
VOLUME_WIDGETS = {'voice': 'volume_rate'}      # the voice-over volume is the TTS volume; every other track is per video
SOUND_NAMES = {'video': 'Video sound', 'orig': 'Original audio', 'vocal': 'Vocals', 'music': 'Music',
               'bgm': 'Added music', 'voice': 'Voice-over'}
RAIL_ORDER = ['media', 'captions', 'audio', 'text', 'effects', 'tools']


def _is_media(path: str) -> bool:
    return Path(path).suffix.lower().lstrip('.') in MEDIA_EXTS


def expand_paths(paths) -> List[str]:
    """Files as given; folders contribute the media files directly inside them."""
    out = []
    for p in paths:
        pp = Path(p)
        if pp.is_dir():
            out.extend(sorted(f.as_posix() for f in pp.iterdir() if f.is_file() and _is_media(f.name)))
        elif pp.is_file() and _is_media(pp.name):
            out.append(pp.as_posix())
    return out


class _BurnJob(threading.Thread):
    """Burn the free-text overlays into the finished video without blocking the UI."""

    def __init__(self, video, overlays, width, height, out_dir, temp_dir, on_done):
        super().__init__(daemon=True)
        self.args = (video, overlays, width, height, out_dir, temp_dir)
        self.on_done = on_done

    def run(self):
        from videotrans.util.quick_text import render_video
        try:
            self.on_done(render_video(*self.args), '')
        except Exception as e:  # noqa
            logger.exception(f'burn text failed: {e}')
            self.on_done('', str(e))


class EditorController(QObject):
    burnFinished = Signal(str, str)

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.media: List[str] = []
        self.active = ''
        self.files: Dict[str, str] = {}
        self.gate: Optional[dict] = None
        self.bypass = False
        self._backed_up = set()
        self._workers = []
        self._effects_sig = None
        self._style_mtime = None
        self._ai_undo_len = -1
        self._syncing_volume = False
        self._has_audio = True
        self._music_loop = False
        self._loading_sidecar = False
        self._sidecar_timer = QTimer(self)
        self._sidecar_timer.setSingleShot(True)
        self._sidecar_timer.setInterval(600)
        self._sidecar_timer.timeout.connect(self.save_sidecar)
        self.stage_job = None
        self._last_log = ''

        win.home.files_for = self.files_for
        self._build_batch_check()
        self._connect()
        self._effects_timer = QTimer(self)
        self._effects_timer.setInterval(900)
        self._effects_timer.timeout.connect(self.refresh_effects)
        self._effects_timer.start()
        self.refresh_caption_style(force=True)
        self.refresh_pool()
        self.update_canvas()

    # ------------------------------------------------------------------ wiring
    def _build_batch_check(self):
        self.batch_check = QCheckBox(tr('Process all imported videos together (batch)'))
        self.batch_check.setToolTip(tr('Off: Start only processes the video that is open in the editor.'))
        self.win.media_panel.batch_slot.addWidget(self.batch_check)

    def _connect(self):
        w = self.win
        m, tl, ins, pl, cv = w.model, w.timeline, w.inspector, w.player, w.player.canvas

        w.rail_group.idClicked.connect(self.show_tool)
        w.home_btn.clicked.connect(self._toggle_home)
        w.settings_btn.clicked.connect(self.open_settings)
        w.output_btn.clicked.connect(self.open_output)
        w.export_dialog.open_btn.clicked.connect(self.open_output_folder)
        w.mode_dub.clicked.connect(lambda: w.action_biaozhun.trigger())
        w.mode_caps.clicked.connect(lambda: w.action_tiquzimu.trigger())
        for act in (w.action_biaozhun, w.action_tiquzimu):
            act.changed.connect(self._sync_mode)

        # model <-> views
        m.changed.connect(self.update_canvas)
        m.selectionChanged.connect(lambda _i: self.update_canvas())
        m.changed.connect(tl.refresh_buttons)
        m.undoChanged.connect(tl.refresh_buttons)
        m.selectionChanged.connect(tl.refresh_buttons)
        m.changed.connect(self._mark_title)
        tl.seekRequested.connect(self.seek)
        tl.playToggleRequested.connect(pl.toggle)
        tl.status.connect(self.say)
        tl.addTextRequested.connect(self.add_text_at)
        tl.saveRequested.connect(self.save_captions)
        tl.view.clipActivated.connect(self._clip_activated)
        tl.view.trackChanged.connect(self._track_changed)
        pl.positionChanged.connect(self._on_position)
        pl.durationChanged.connect(self._on_duration)
        pl.playingChanged.connect(lambda _p: None)

        tl.caret_provider = ins.caret_index
        ins.playRange.connect(pl.play_range)
        ins.action.connect(tl.run_action)
        ins.trackVolume.connect(self._inspector_volume)
        ins.audioAction.connect(self.audio_action)
        tl.audioRequested.connect(self.audio_action)
        ins.gotoCaption.connect(self.seek)
        ins.listenCaption.connect(self.listen_caption)
        ins.redubLine.connect(self.redub_selected_line)

        # player canvas editing of free text
        cv.captionMoved.connect(self._caption_moved)
        cv.textSelected.connect(m.select)
        cv.textDragStarted.connect(m.checkpoint)
        cv.textChanged.connect(self._canvas_text_changed)
        cv.textDragFinished.connect(m.drop_checkpoint_if_unchanged)

        # panels
        w.text_panel.resetCaptionPosition.connect(self.reset_caption_position)
        w.text_panel.captionBoxChanged.connect(self._caption_box_changed)
        w.text_panel.addTextClicked.connect(lambda: self.add_text_at(pl.position()))
        w.text_panel.openQuickText.connect(lambda: w.fn_quicktext.trigger())
        w.media_panel.pool.itemDoubleClicked.connect(lambda it: self.open_video(it.data(Qt.UserRole)))
        w.media_panel.open_video_folder_btn.clicked.connect(self.open_video_folder)
        w.media_panel.open_results_folder_btn.clicked.connect(self.open_output_folder)

        # review bar
        rb = w.review_bar
        rb.continue_btn.clicked.connect(lambda: self.finish_gate(save=True))
        rb.skip_btn.clicked.connect(lambda: self.finish_gate(save=False))
        rb.advanced_btn.clicked.connect(self.gate_advanced)
        rb.ai_copy_btn.clicked.connect(self.copy_for_ai)
        rb.ai_paste_btn.clicked.connect(self.paste_from_ai)
        cp = w.captions_panel
        cp.ocr_check.setChecked(bool(params.get('ocr_hardsub_check', False)))
        cp.ocr_check.toggled.connect(self._ocr_check_toggled)
        cp.ocr_judge.setChecked(bool(params.get('ocr_judge', False)))
        cp.ocr_judge_model.setText(str(params.get('ocr_judge_model', '') or ''))
        cp.ocr_judge.toggled.connect(lambda on: self._save_param('ocr_judge', bool(on)))
        cp.ocr_judge_model.editingFinished.connect(
            lambda: self._save_param('ocr_judge_model', cp.ocr_judge_model.text().strip()))
        cp.fusionLineActivated.connect(self.goto_ms)
        cp.copyForAI.connect(self.copy_for_ai)
        cp.pasteFromAI.connect(self.paste_from_ai)
        cp.revertAI.connect(self.revert_ai)
        rb.stop_btn.clicked.connect(self.gate_stop)

        # one run button per module; the result lands on the timeline
        cp.runRecognize.connect(lambda: self.run_step('recognize'))
        cp.runOcr.connect(lambda: self.run_step('ocr'))
        cp.runTranslate.connect(lambda: self.run_step('translate'))
        cp.replaceTargetSrt.connect(self.replace_target_srt)
        w.audio_panel.runVoice.connect(lambda: self.run_step('voice'))
        cp.copySourceForAI.connect(self.copy_source_for_ai)
        cp.pasteSourceFromAI.connect(self.paste_source_from_ai)
        cp.copyReferencePrompt.connect(self.copy_reference_prompt)
        cp.pasteReference.connect(self.paste_reference)
        w.stage_bar.stop_btn.clicked.connect(self.stop_step)
        SignalHub.instance().new_message.connect(self._on_hub)

        # home page
        h = w.home
        h.openVideo.connect(self._home_open)
        h.importVideos.connect(self._home_import)
        h.manageProjects.connect(self._manage_projects)
        h.projectChosen.connect(self._project_chosen)
        h.applyTemplate.connect(self.apply_template)
        h.saveTemplate.connect(self.save_template)
        h.deleteTemplate.connect(self._delete_template)
        h.saveProjectSettings.connect(self.save_project_settings)
        h.applyProjectSettings.connect(self.apply_project_settings)

        # settings that drive the preview / timeline
        w.back_audio.textChanged.connect(lambda _t: self.refresh_bgm())
        for key, attr in VOLUME_WIDGETS.items():
            sig = getattr(w, attr)
            (sig.valueChanged if hasattr(sig, 'valueChanged') else sig.editingFinished).connect(
                lambda *_a: self.pull_volumes())
        ap = w.audio_panel
        ap.extractAudio.connect(lambda: self.audio_action('audio_extract'))
        ap.separateAudio.connect(lambda: self.audio_action('audio_separate'))
        ap.mergeAudio.connect(lambda: self.audio_action('audio_merge'))
        ap.volumeChanged.connect(self._panel_volume)
        ap.muteToggled.connect(self._panel_mute)
        ap.addMusic.connect(self.add_music)
        ap.removeMusic.connect(lambda: w.back_audio.setText(''))
        ap.musicLoopChanged.connect(self._music_loop_changed)
        w.source_language.currentTextChanged.connect(lambda _t: self._languages_changed())
        w.target_language.currentTextChanged.connect(lambda _t: self._languages_changed())

        self.burnFinished.connect(self._burn_done)
        QShortcut(QKeySequence.Save, w, activated=self.save_captions)

    def bind(self):
        """Called once ``win_action`` exists."""
        w = self.win
        w.startbtn.clicked.connect(self.open_export)
        w.btn_save_dir.clicked.connect(self._languages_changed)
        self.refresh_home()
        self._sync_mode()
        self.pull_volumes()

    # --------------------------------------------------------------------- misc
    @property
    def wa(self):
        return getattr(self.win, 'win_action', None)

    def say(self, text: str, ms: int = 6000):
        try:
            self.win.statusBar.showMessage(text, ms)
        except Exception:
            pass

    def _sync_mode(self):
        w = self.win
        biaozhun = w.action_biaozhun.isChecked()
        w.mode_dub.setChecked(biaozhun)
        w.mode_caps.setChecked(not biaozhun)

    def _mark_title(self):
        title = getattr(self.win, 'rawtitle', '') or ''
        name = Path(self.active).name if self.active else ''
        mark = ' *' if self.win.model.dirty else ''
        if name:
            title = f'{name}{mark} - {title}'
        self.win.setWindowTitle(title)

    # ---------------------------------------------------------------- languages
    def codes(self):
        from videotrans.translator import get_code
        w = self.win
        try:
            src = get_code(show_text=w.source_language.currentText())
            tgt = get_code(show_text=w.target_language.currentText())
        except Exception:
            src = tgt = None
        return src, tgt

    def base_dir(self) -> Optional[str]:
        return getattr(self.win, 'target_dir', None) or None

    def files_for(self, video: str) -> Dict[str, str]:
        src, tgt = self.codes()
        f = store.episode_files(video, self.base_dir(), src, tgt)
        if src == 'auto':
            # the real code is only known after recognition: take whatever srt is there
            tdir = Path(f['target_dir'])
            skip = Path(f['target_sub']).name if f['target_sub'] else ''
            if tdir.is_dir():
                found = sorted(p for p in tdir.glob('*.srt') if p.name != skip)
                if found:
                    f['source_sub'] = found[0].as_posix()
        if f['source_sub'] and f['source_sub'] == f['target_sub']:
            f['target_sub'] = ''
        return f

    def _languages_changed(self):
        if not self.active or self.gate:
            return
        self.files = self.files_for(self.active)
        if self.win.model.dirty:
            self.say(tr('Language changed: save or discard your caption edits to load the other language files.'))
            return
        self.reload_captions()
        self.load_dub()

    # ---------------------------------------------------------------- pages/tools
    def show_editor(self):
        self.win.pages.setCurrentIndex(1)
        self.win.home_btn.setChecked(False)

    def show_home(self):
        self.refresh_home()
        self.win.pages.setCurrentIndex(0)
        self.win.home_btn.setChecked(True)

    def _toggle_home(self):
        if self.win.pages.currentIndex() == 0:
            self.show_editor()
        else:
            self.show_home()

    def show_tool(self, index: int):
        self.win.panel_stack.setCurrentIndex(index)
        if RAIL_ORDER[index] == 'effects':
            self.refresh_effects()

    def select_tool(self, key: str):
        self.win.rail_buttons[key].click()

    def open_settings(self):
        self.win.settings_dialog.show()
        self.win.settings_dialog.raise_()

    def open_output(self):
        self.open_export()

    def open_output_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        folder = self.files.get('target_dir') if self.files else self.base_dir()
        if folder:
            Path(folder).mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        else:
            self.say(tr('Open a video first'))

    def open_video_folder(self):
        """Reveal the folder that holds the source video currently open in the editor."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        path = self.active or (self.media[0] if self.media else '')
        if not path:
            self.say(tr('Open a video first'))
            return
        folder = Path(path).resolve().parent
        if not folder.is_dir():
            self.say(tr('The video folder was not found'))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder.as_posix()))

    # -------------------------------------------------------------------- media
    def refresh_pool(self):
        pool = self.win.media_panel.pool
        pool.clear()
        for path in self.media:
            files = self.files_for(path)
            state = store.episode_state(files)
            from videotrans.editor.home import state_label
            it = QListWidgetItem(f'{Path(path).name}\n{state_label(state)}')
            it.setData(Qt.UserRole, path)
            it.setToolTip(path)
            if path == self.active:
                f = it.font()
                f.setBold(True)
                it.setFont(f)
            pool.addItem(it)
        self.win.media_panel.pool_hint.setVisible(not self.media)
        self.batch_check.setVisible(False)       # every step works on the open video; batch was the old Start button

    def add_media(self, paths, open_first: bool = True) -> List[str]:
        added = []
        for p in expand_paths(paths):
            if p not in self.media:
                self.media.append(p)
                added.append(p)
        self._push_queue()
        self.refresh_pool()
        if open_first and (added or paths):
            target = added[0] if added else (expand_paths(paths) or [''])[0]
            if target:
                self.open_video(target)
        return added

    def _push_queue(self):
        """Keep ``win_action.queue_mp4`` equal to what Start would process (also used by the cover preview)."""
        wa = self.wa
        if wa is None:
            return
        if self.batch_check.isChecked() and self.media:
            wa.queue_mp4 = list(self.media)
        elif self.active:
            wa.queue_mp4 = [self.active]
        else:
            wa.queue_mp4 = list(self.media[:1])

    def handle_drop(self, paths):
        files = expand_paths(paths)
        if not files:
            self.say(tr('No supported video or audio file in the drop'))
            return
        self.add_media(files)
        self.show_editor()

    def import_clicked(self):
        """The Select button: run the existing picker, then mirror what it chose into the editor."""
        wa = self.wa
        if wa is None:
            return
        before = list(getattr(wa, 'queue_mp4', None) or [])
        wa.get_mp4()
        after = list(getattr(wa, 'queue_mp4', None) or [])
        files = [q for q in after if Path(str(q)).is_file()]
        if not files or after == before:
            return
        if not self._confirm_leave():
            wa.queue_mp4 = before
            return
        self.media = []
        self.add_media(files)
        self.show_editor()

    def _home_import(self):
        self.import_clicked()

    def _home_open(self, path: str):
        if not self._confirm_leave():
            return
        if path not in self.media:
            self.media.append(path)
        self._push_queue()
        self.open_video(path)
        self.show_editor()

    # --------------------------------------------------------------- open video
    def _confirm_leave(self) -> bool:
        """True when it is fine to replace the caption tracks (nothing unsaved or user agreed)."""
        if not self.win.model.dirty:
            return True
        box = QMessageBox(self.win)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr('Unsaved caption edits'))
        box.setText(tr('You have caption edits that are not saved to the SRT files.'))
        save = box.addButton(tr('Save'), QMessageBox.AcceptRole)
        discard = box.addButton(tr('Discard'), QMessageBox.DestructiveRole)
        box.addButton(tr('Cancel'), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is save:
            return self.save_captions()
        return box.clickedButton() is discard

    def open_video(self, path: str):
        if not path or not Path(path).is_file():
            self.say(tr('The file is missing'))
            return
        if path != self.active and not self._confirm_leave():
            return
        if self.active and path != self.active:
            self.save_sidecar()
        w = self.win
        info = media_probe.probe(path) or {}
        duration = int(info.get('time') or 0)
        self.active = path
        self.gate = None
        w.review_bar.hide()
        self.files = self.files_for(path)
        self._backed_up = set()

        w.player.load(path)
        w.model.clear_all()
        w.model.set_video(duration)
        w.player.canvas.set_video_size(int(info.get('width') or 0), int(info.get('height') or 0))
        w.timeline.view.thumbs = []
        w.timeline.view.peaks = {}
        name = Path(path).name
        self._has_audio = bool(info.get('streams_audio', 1))     # the sound stays inside the video until it is extracted
        has_video = bool(info.get('width'))
        if has_video and duration:
            self._thumbs(path, duration)
        self.reload_captions()
        self.load_sidecar()
        self.refresh_bgm()
        self.load_dub()
        self.pull_volumes()
        w.timeline.view.fit()
        w.timeline.set_playhead(0)
        self._push_queue()
        store.add_recent(path)
        project = pg.get_active()
        if project:
            store.add_episode(project, path)
        self.refresh_pool()
        self._mark_title()
        self.update_canvas()
        self.say(trf('Opened {}', name))

    def _wave(self, kind: str, path: str):
        job = media_probe.WaveWorker(kind, path, self)
        job.done.connect(self._wave_done)
        job.finished.connect(lambda j=job: self._workers.remove(j) if j in self._workers else None)
        self._workers.append(job)
        job.start()

    def _wave_done(self, kind, peaks, duration):
        view = self.win.timeline.view
        view.peaks[kind] = (peaks, duration)
        view.update()

    def _thumbs(self, path: str, duration: int):
        job = media_probe.ThumbWorker(path, duration, 24, self)
        job.done.connect(self._thumbs_done)
        job.finished.connect(lambda j=job: self._workers.remove(j) if j in self._workers else None)
        self._workers.append(job)
        self._thumb_path = path
        job.start()

    def _thumbs_done(self, items):
        if self._thumb_path != self.active:
            return
        view = self.win.timeline.view
        view.thumbs = [(ms, QPixmap.fromImage(img)) for ms, img in items]
        view.update()

    # ----------------------------------------------------------------- captions
    @staticmethod
    def _read_cues(path: str) -> List[dict]:
        if not path or not Path(path).is_file():
            return []
        try:
            from videotrans.util._srt_parse import get_subtitle_from_srt
            return [{'start_time': c['start_time'], 'end_time': c['end_time'], 'text': c['text']}
                    for c in get_subtitle_from_srt(path)]
        except Exception as e:  # noqa
            logger.warning(f'cannot read {path}: {e}')
            return []

    def reload_captions(self):
        m = self.win.model
        self.win.timeline.view.flagged = set()
        self.win.timeline.view.review = set()
        self._ai_undo_len = -1
        self.win.captions_panel.ai_revert_btn.setEnabled(False)
        self.win.captions_panel.ocr_list.clear()
        self.win.captions_panel.ocr_list.hide()
        self.win.captions_panel.ocr_note.hide()
        m.load_cues('cap_src', self._read_cues(self.files.get('source_sub', '')))
        m.load_cues('cap_tgt', self._read_cues(self.files.get('target_sub', '')))
        self._mark_title()

    def replace_target_srt(self):
        """Pick any .srt and install it as the translated captions file for the open video."""
        from PySide6.QtWidgets import QFileDialog
        from videotrans.util.help_misc import show_error
        if not self.active:
            return show_error(tr('Open a video first'))
        self.files = self.files_for(self.active)
        dst = self.files.get('target_sub', '')
        if not dst:
            return show_error(tr('Choose a target language first'))
        path, _ = QFileDialog.getOpenFileName(
            self.win, tr('Replace translated SRT...'),
            params.get('last_opendir', '') or str(Path(self.active).parent),
            'Subtitles (*.srt)')
        if not path:
            return
        src = Path(path)
        try:
            text = src.read_text(encoding='utf-8-sig')
        except Exception:
            try:
                text = src.read_text(encoding='utf-8')
            except Exception as e:
                return show_error(str(e))
        if not text.strip():
            return show_error(tr('This subtitle file is empty.'))
        # quick sanity: at least one cue-looking block
        if '-->' not in text:
            return show_error(tr('This does not look like an SRT file.'))
        out = Path(dst)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.is_file():
            self._backup(out.as_posix())
        try:
            out.write_text(text, encoding='utf-8')
        except Exception as e:
            return show_error(str(e))
        params['last_opendir'] = src.parent.as_posix()
        params.save()
        self.files = self.files_for(self.active)
        self.reload_captions()
        n = len(self.win.model.tracks['cap_tgt'].clips)
        self.say(trf('Translated captions replaced: {} lines from {}', n, src.name), 10000)
        self.select_tool('captions')

    def _ocr_check_toggled(self, on: bool):
        self._save_param('ocr_hardsub_check', bool(on))

    @staticmethod
    def _save_param(key: str, value):
        params[key] = value
        params.save()

    def goto_ms(self, ms: int):
        """Jump the playhead to a line and select its caption."""
        w = self.win
        w.player.seek_to(int(ms))
        for c in w.model.tracks['cap_src'].clips:
            if c.start <= ms < c.end or abs(c.start - ms) < 50:
                w.model.select(c.id)
                break

    def _load_fusion(self, source_path: str) -> str:
        """Mark the lines the on-screen caption check touched; returns a one-line summary."""
        from videotrans.task._stage_hardsub import fusion_file_for
        file = fusion_file_for(source_path)
        if not file.is_file():
            return ''
        try:
            data = json.loads(file.read_text(encoding='utf-8'))
            rows = data.get('rows', [])
        except (OSError, ValueError):
            return ''
        w = self.win
        clips = w.model.tracks['cap_src'].clips
        flagged, review = set(), set()
        lst = w.captions_panel.ocr_list
        lst.clear()
        labels = {'changed': tr('corrected'), 'inserted': tr('added'), 'uncertain': tr('check'), 'retimed': tr('retimed')}
        for r in rows:
            i = int(r.get('line', 0)) - 1
            status = r.get('status', 'same')
            if not 0 <= i < len(clips) or status == 'same':
                continue
            clip = clips[i]
            (review if status == 'uncertain' else flagged).add(clip.id)
            if status == 'retimed':
                before = ''
            elif status == 'uncertain':
                before = f"{r.get('asr', '')}  /  {' '.join(r.get('ocr', []))}"
                if r.get('suggest'):
                    before += f"  \u2192  {tr('AI suggests')}: {r['suggest']}  |  "
            elif status == 'inserted':
                before = ''
            else:
                before = f"{r.get('asr', '')}  \u2192  "
            item = QListWidgetItem(f"{clip.start / 1000:.1f}s  [{labels.get(status, status)}]  {before}{r.get('final', '')}"
                                   + (f"\n{r.get('note', '')}" if r.get('note') else ''))
            item.setData(Qt.UserRole, clip.start)
            lst.addItem(item)
        w.timeline.view.flagged, w.timeline.view.review = flagged, review
        w.timeline.view.update()
        s = data.get('stats', {})
        summary = trf('On-screen caption check: {} corrected, {} added, {} to review.',
                      s.get('changed', 0), s.get('inserted', 0), s.get('uncertain', 0))
        if lst.count():
            lst.show()
            w.captions_panel.ocr_note.setText(summary + ' ' + tr('Green = fixed from the screen, amber = please check. Click a line to jump to it.'))
            w.captions_panel.ocr_note.show()
        return summary

    def load_dub(self):
        path = self.files.get('dub_audio', '')
        play = path
        # light cache-bust after re-dub: a small .play.m4a copy (not a full PCM wav — that made
        # the preview stutter). Prefer it when it is at least as new as the deliverable.
        if path and Path(path).is_file():
            play_copy = Path(path).with_name(Path(path).stem + '.play.m4a')
            if play_copy.is_file() and play_copy.stat().st_mtime >= Path(path).stat().st_mtime - 1:
                play = play_copy.as_posix()
        self.win.player.set_dub(play if play and Path(play).is_file() else '')
        self.win.model.set_voice_ready(self._voice_ready())
        self.refresh_voice_wave()
        self.apply_player_volumes()
        self.refresh_audio_ui()

    def refresh_voice_wave(self):
        path = self.files.get('dub_audio', '')
        view = self.win.timeline.view
        view.peaks.pop('voice', None)
        if path and Path(path).is_file():
            self._wave('voice', path)

    def _backup(self, path: str):
        if path in self._backed_up or not Path(path).is_file():
            return
        self._backed_up.add(path)
        try:
            shutil.copy2(path, path + '.editor-backup')
        except OSError as e:
            logger.warning(f'backup failed for {path}: {e}')

    def _blocked_by_pipeline(self) -> bool:
        return app_cfg.current_status == 'ing' and not self.gate

    def save_captions(self) -> bool:
        m = self.win.model
        if not self.active:
            return True
        if self._blocked_by_pipeline():
            self.say(tr('The pipeline is running. Captions can be saved when it pauses for review.'))
            return False
        saved = []
        try:
            for kind, key in (('cap_src', 'source_sub'), ('cap_tgt', 'target_sub')):
                path = self.files.get(key, '')
                if not path or not m.tracks[kind].clips:
                    continue
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                self._backup(path)
                Path(path).write_text(m.to_srt(kind), encoding='utf-8')
                saved.append(Path(path).name)
        except OSError as e:
            QMessageBox.critical(self.win, tr('Save'), str(e))
            return False
        m.dirty = False
        self.win.timeline.refresh_buttons()
        self.save_sidecar()
        self._mark_title()
        self.refresh_pool()
        self.say(trf('Saved {}', ', '.join(saved)) if saved else tr('Nothing to save'))
        return True

    # ------------------------------------------------------------------ sidecar
    def save_sidecar(self):
        if not self.active or self._loading_sidecar:
            return
        m = self.win.model
        kinds = ('video', 'orig', 'vocal', 'music', 'bgm')
        data = {
            'texts': m.text_overlays(),
            'audio_state': m.audio_state,
            'volumes': {k: m.tracks[k].volume for k in kinds},
            'muted': {k: m.tracks[k].muted for k in kinds + ('voice',)},
            'music': self.win.back_audio.text().strip(),
            'music_loop': self._music_loop,
        }
        try:
            store.save_sidecar(self.active, self.base_dir(), data)
        except Exception as e:  # noqa
            logger.warning(f'sidecar not saved: {e}')

    def load_sidecar(self):
        data = store.load_sidecar(self.active, self.base_dir()) or {}
        m = self.win.model
        w = self.win
        self._loading_sidecar = True
        try:
            m.load_texts(data.get('texts') or [])
            for k, v in (data.get('volumes') or {}).items():
                if k in m.tracks and k != 'voice':
                    m.tracks[k].volume = max(0.0, min(2.0, float(v)))
            for k, v in (data.get('muted') or {}).items():
                if k in m.tracks:
                    m.tracks[k].muted = bool(v)
            state = data.get('audio_state') or 'video'
            m.audio_state = state if state in AUDIO_STATES and self._has_audio else 'video'
            if m.audio_state == 'separated' and not self._separated_files():
                m.audio_state = 'extracted'
            self._music_loop = bool(data.get('music_loop', False))
            w.back_audio.setText(str(data.get('music') or ''))     # music belongs to the video, not to the app
        finally:
            self._loading_sidecar = False
        self.apply_audio_state()
        m.dirty = False

    def _sidecar_soon(self):
        if not self._loading_sidecar:
            self._sidecar_timer.start()

    # ------------------------------------------------------------------- player
    def seek(self, ms: int):
        self.win.player.seek_to(ms)
        self._on_position(ms)

    def _on_position(self, ms: int):
        self.win.timeline.set_playhead(ms, follow=self.win.player.is_playing())
        self.update_canvas()

    def _on_duration(self, ms: int):
        m = self.win.model
        if m.video_ms == 0 and ms > 0:
            m.set_video(ms)
            self.win.timeline.view.fit()

    def update_canvas(self):
        w = self.win
        m = w.model
        pos = w.player.position()
        texts = []
        for c in m.tracks['text'].clips:
            d = dict(c.data)
            d.update(text=c.text, start=c.start / 1000.0, end=c.end / 1000.0)
            try:
                texts.append((c.id, overlay_from_dict(d)))
            except TypeError:
                continue
        sel = m.resolve(m.selected) if m.selected else None
        w.player.canvas.set_state(caption=m.caption_at(pos), texts=texts, now_ms=pos,
                                  sel_text=sel.id if sel and sel.track == 'text' else 0)

    def _canvas_text_changed(self, cid: int, x: float, y: float, size: float):
        self.win.model.set_data(cid, x=round(x, 4), y=round(y, 4), size=round(size, 4))

    def _clip_activated(self, cid: int):
        c = self.win.model.resolve(cid)
        if c is None:
            return
        self.seek(c.start)
        if c.track == 'text':
            self.select_tool('text')
        elif c.track in ('cap_src', 'cap_tgt'):
            self.select_tool('captions')
        elif c.track in ('voice', 'orig', 'vocal', 'music', 'bgm'):
            self.select_tool('audio')

    def _track_changed(self, kind: str):
        """Mute / volume changed on the timeline headers."""
        m = self.win.model
        t = m.tracks.get(kind)
        if t is None:
            return
        if kind == 'video' and m.audio_state != 'video':
            self.say(tr('The sound is on its own track now: mute or turn down that track.'))
        self.apply_player_volumes()
        self.refresh_audio_ui()
        self.win.inspector.refresh()
        self._sidecar_soon()

    def add_text_at(self, at: int):
        m = self.win.model
        if not self.active:
            self.say(tr('Open a video first'))
            return
        m.checkpoint()
        cid = m.add_text(max(0, int(at)), 3000, tr('Text'))
        m.select(cid)
        self.select_tool('text')

    # ------------------------------------------------------------------- volume
    def listen_caption(self, text: str):
        """Speak one caption with the dubbing voice currently chosen (same engine as the Listen button)."""
        import tempfile
        import time
        from videotrans.util.ListenVoice import ListenVoice
        from videotrans.util.help_misc import show_error
        w = self.win
        text = (text or '').strip()
        if not text:
            return
        lang = self.codes()[1]
        role = w.voice_role.currentText()
        if not lang:
            return show_error(tr('Please select the target language first'))
        if not role or role == 'No':
            return show_error(tr('mustberole'))
        if role == 'clone':
            return show_error(tr('The original sound clone cannot be auditioned'))
        rate, vol, pitch = int(w.voice_rate.value()), int(w.volume_rate.value()), int(w.pitch_rate.value())
        tts_type = w.tts_type.currentIndex()
        folder = Path(tempfile.gettempdir()) / 'pyvideotrans'
        folder.mkdir(parents=True, exist_ok=True)
        obj = {
            'text': text, 'role': role, 'tts_type': tts_type, 'language': lang,
            'filename': f'{folder.as_posix()}/{tts_type}-{time.time()}.wav',
            'rate': f'+{rate}%' if rate >= 0 else f'{rate}%',
            'volume': f'+{vol}%' if vol >= 0 else f'{vol}%',
            'pitch': f'+{pitch}Hz' if pitch >= 0 else f'{pitch}Hz',
        }
        btn = w.inspector.cap_listen
        label = btn.text()
        btn.setEnabled(False)
        btn.setText(tr('Generating the voice...'))
        self.win.player.pause()

        def done(msg):
            btn.setEnabled(True)
            btn.setText(label)
            if msg != 'ok':
                show_error(msg)

        job = ListenVoice(parent=w, queue_tts=[obj], language=lang, tts_type=tts_type)
        job.uito.connect(done)
        job.start()

    def redub_selected_line(self):
        """Re-synthesise the selected voice-over / translated caption and splice it into the dub file.

        Uses the same stage bar / busy lock as "Generate voice-over" so progress is obvious."""
        from PySide6.QtCore import QThread, Signal as _Signal
        from videotrans.configure._paths import DUBBING_CACHE
        from videotrans.editor.redub import splice_into_dub
        from videotrans.util.help_misc import get_md5, show_error, wav_has_audio

        w = self.win
        if self._busy():
            return
        if not self._voice_ready():
            return show_error(tr('Generate the voice-over first, then re-dub individual lines.'))
        raw = w.model.selected_clip()
        if raw is None:
            return show_error(tr('Select a voice-over or translated caption first.'))
        cap = w.model.resolve(raw.id) if raw.track == 'voice' else raw
        if cap is None or cap.track != 'cap_tgt':
            return show_error(tr('Select a voice-over or translated caption first.'))
        # text: prefer what the user typed on the voice page, else the caption box, else the clip
        if raw.track == 'voice':
            text = w.inspector.voice_text.toPlainText().strip()
        elif w.inspector.stack.currentIndex() == 1:
            text = w.inspector.cap_text.toPlainText().strip()
        else:
            text = (cap.text or '').strip()
        if not text:
            return show_error(tr('This caption is empty.'))
        if text != (cap.text or '').strip():
            w.model.checkpoint()
            w.model.set_text(cap.id, text)
        lang = self.codes()[1]
        role = w.voice_role.currentText()
        if not lang:
            return show_error(tr('Please select the target language first'))
        if not role or role == 'No':
            return show_error(tr('mustberole'))
        if role == 'clone':
            return show_error(tr('The original sound clone cannot be re-dubbed line by line here'))
        rate, pitch = int(w.voice_rate.value()), int(w.pitch_rate.value())
        tts_type = w.tts_type.currentIndex()
        rate_s = f'+{rate}%' if rate >= 0 else f'{rate}%'
        # unity TTS volume: the full voice-over was already levelled; the mixer controls loudness
        vol_s = '+0%'
        pitch_s = f'+{pitch}Hz' if pitch >= 0 else f'{pitch}Hz'
        # same cache key as the full dubbing step, so a later "Generate voice-over" keeps this line
        from videotrans.configure.config import settings
        key = get_md5(
            f"{lang}-{text}-{role}-{rate_s}-{vol_s}-{pitch_s}-{tts_type}-"
            f"{settings.get('remove_dubb_silence', True)}-{settings.get('remove_dubb_all_silence', True)}-"
            f"{settings.get('remove_dubb_silence_level', 'default')}")
        line_i = w.model.tracks['cap_tgt'].clips.index(cap)
        folder = Path(self.files.get('target_dir') or Path(self.files['dub_audio']).parent) / 'redub_cache'
        folder.mkdir(parents=True, exist_ok=True)
        wav = (folder / f'{line_i}-{key}.wav').as_posix()
        Path(wav).unlink(missing_ok=True)
        Path(DUBBING_CACHE, f'{key}.wav').unlink(missing_ok=True)
        obj = {
            'text': text, 'role': role, 'tts_type': tts_type, 'language': lang,
            'filename': wav, 'rate': rate_s, 'volume': vol_s, 'pitch': pitch_s,
            'start_time': cap.start, 'end_time': cap.end, 'line': line_i + 1,
        }
        w.player.pause()
        # release the file handle before the worker overwrites the .m4a (otherwise the player
        # keeps the old bytes and the splice may not stick in preview)
        w.player.set_dub('')
        start_ms, end_ms = cap.start, cap.end
        dub_path = self.files.get('dub_audio', '')
        self._redub_stop = False

        class _Job(QThread):
            uito = _Signal(str)

            def run(self_):
                try:
                    from videotrans import tts as tts_mod
                    tts_mod.run(queue_tts=[obj], language=lang, play=False, tts_type=tts_type)
                    if self._redub_stop:
                        self_.uito.emit('cancelled')
                        return
                    if not wav_has_audio(wav):
                        self_.uito.emit(tr('The voice for this line could not be created'))
                        return
                    from videotrans.task.stage_job import level_voice
                    level_voice(wav, wav)
                    if self._redub_stop:
                        self_.uito.emit('cancelled')
                        return
                    # keep the shared dubbing cache so a full re-run does not bring the old take back
                    Path(DUBBING_CACHE).mkdir(parents=True, exist_ok=True)
                    import shutil
                    shutil.copy2(wav, Path(DUBBING_CACHE, f'{key}.wav'))
                    # backup first: a bad splice used to wipe the whole .m4a
                    try:
                        if Path(dub_path).is_file():
                            shutil.copy2(dub_path, dub_path + '.editor-backup')
                    except OSError:
                        pass
                    splice_into_dub(dub_path, start_ms, end_ms, wav, dub_path)
                    # cheap cache-bust for Qt (copy m4a — avoid decoding a full preview.wav)
                    play_copy = Path(dub_path).with_name(Path(dub_path).stem + '.play.m4a')
                    shutil.copy2(dub_path, play_copy)
                    # drop the old heavy PCM preview if a previous build left one
                    Path(dub_path).with_name(Path(dub_path).stem + '.preview.wav').unlink(missing_ok=True)
                    self_.uito.emit('ok')
                except Exception as e:  # noqa
                    from videotrans.configure.excepts import get_msg_from_except
                    import traceback
                    self_.uito.emit(f'{get_msg_from_except(e)}\n{traceback.format_exc()}')

        def done(msg):
            self._redub_job = None
            w.stage_bar.hide()
            self._set_busy(False)
            if msg == 'cancelled':
                self.say(tr('Stopped.'), 4000)
                return
            if msg != 'ok':
                show_error(msg)
                self.load_dub()
                return
            w.player.set_dub('')
            self.load_dub()
            self.say(tr('This line was re-dubbed.'), 6000)
            w.player.play_range(start_ms, end_ms)

        job = _Job(parent=w)
        self._redub_job = job
        job.uito.connect(done)
        self._set_busy(True)
        w.stage_bar.begin(tr(self.STEP_TITLES['voice']))
        w.stage_bar.log(tr('Re-dubbing this line...'))
        job.start()

    def _widget_value(self, attr: str) -> float:
        wd = getattr(self.win, attr)
        try:
            if attr == 'volume_rate':
                return max(0.0, min(3.0, 1.0 + float(wd.value()) / 100.0))
            return max(0.0, min(3.0, float(wd.text().strip() or 0)))
        except (TypeError, ValueError):
            return 1.0

    def pull_volumes(self):
        """The voice-over volume is the TTS volume setting; everything else lives on the timeline."""
        if self._syncing_volume:
            return
        m = self.win.model
        for kind, attr in VOLUME_WIDGETS.items():
            m.tracks[kind].volume = self._widget_value(attr)
        self.apply_player_volumes()
        self.win.timeline.view.update()
        self.win.inspector.refresh()
        self.refresh_audio_ui()

    def _inspector_volume(self, kind: str, vol: float):
        """Inspector slider -> the track (already stored by the inspector) and, for the voice, the TTS setting."""
        attr = VOLUME_WIDGETS.get(kind)
        if attr:
            wd = getattr(self.win, attr)
            self._syncing_volume = True
            try:
                wd.setValue(int(round((vol - 1.0) * 100)))
            finally:
                self._syncing_volume = False
        self.apply_player_volumes()
        self.refresh_audio_ui()
        self._sidecar_soon()

    def _panel_volume(self, kind: str, vol: float):
        t = self.win.model.tracks.get(kind)
        if t is None:
            return
        t.volume = vol
        self._inspector_volume(kind, vol)
        self.win.inspector.refresh()

    def _panel_mute(self, kind: str, on: bool):
        t = self.win.model.tracks.get(kind)
        if t is None:
            return
        t.muted = on
        self.win.timeline.view.update()
        self.apply_player_volumes()
        self.win.inspector.refresh()
        self._sidecar_soon()

    def apply_player_volumes(self):
        """What the preview plays. The video's own sound is that of the 'video' track until it is extracted,
        then of the 'orig' track; once separated it is silent and the two stems play instead.

        Preview volume stops at 100% (Qt). Quieter still works; louder than 100% is only applied on export."""
        m = self.win.model

        def level(kind: str) -> float:
            return 0.0 if m.is_silent(kind) else m.tracks[kind].volume

        own = {'video': 'video', 'extracted': 'orig'}.get(m.audio_state)
        self.win.player.set_volumes(orig=level(own) if own else 0.0, dub=level('voice'),
                                    vocal=level('vocal'), music=level('music'), bgm=level('bgm'))

    def refresh_audio_ui(self):
        """Audio panel rows and buttons follow the model."""
        w = self.win
        w.audio_panel.sync(w.model, self._has_audio, self._voice_ready(),
                           Path(w.back_audio.text().strip()).name if w.back_audio.text().strip() else '',
                           self._music_loop)

    # ------------------------------------------------------------------ sound of the video
    def _separated_files(self) -> Dict[str, str]:
        """vocal.wav / instrument.wav left next to the results by an earlier separation, if both exist."""
        d = self.files.get('target_dir', '')
        if not d:
            return {}
        found = {'vocal': Path(d, 'vocal.wav'), 'music': Path(d, 'instrument.wav')}
        if all(p.is_file() and p.stat().st_size > 0 for p in found.values()):
            return {k: p.as_posix() for k, p in found.items()}
        return {}

    def apply_audio_state(self):
        """Build the audio tracks that the current ``audio_state`` asks for, and load them into the preview."""
        w = self.win
        m = w.model
        view = w.timeline.view
        for kind in ('orig', 'vocal', 'music'):
            m.set_media_bar(kind, '', 0)
            view.peaks.pop(kind, None)
        stems = self._separated_files() if m.audio_state == 'separated' else {}
        w.player.set_layer('vocal', stems.get('vocal', ''))
        w.player.set_layer('music', stems.get('music', ''))
        if m.audio_state == 'extracted' and self.active:
            m.set_media_bar('orig', Path(self.active).name, m.video_ms)
            self._wave('orig', self.active)
        elif m.audio_state == 'separated':
            m.set_media_bar('vocal', tr('Vocals'), m.video_ms)
            m.set_media_bar('music', tr('Music'), m.video_ms)
            self._wave('vocal', stems['vocal'])
            self._wave('music', stems['music'])
        self.apply_player_volumes()
        view.update()
        w.inspector.refresh()
        self.refresh_audio_ui()

    def _set_audio_state(self, state: str):
        """Move the sound between the video and its own tracks. The loudness is carried over, never changed."""
        m = self.win.model
        old = m.audio_state
        if state == old:
            return
        src = {'video': 'video', 'extracted': 'orig', 'separated': 'vocal'}[old]
        vol, mute = m.tracks[src].volume, m.tracks[src].muted
        m.audio_state = state
        dst = {'video': ['video'], 'extracted': ['orig'], 'separated': ['vocal', 'music']}[state]
        for kind in dst:
            m.tracks[kind].volume, m.tracks[kind].muted = vol, mute
        self.apply_audio_state()
        self._sidecar_soon()

    def audio_action(self, name: str):
        w = self.win
        m = w.model
        if not self.active:
            self.say(tr('Open a video first'))
            return
        if not self._has_audio:
            self.say(tr('This video has no sound.'))
            return
        if name == 'audio_extract':
            if m.audio_state != 'video':
                return
            self._set_audio_state('extracted')
            self.select_tool('audio')
            self.say(tr('The sound is on its own track now, at the same volume. Drag its volume if you want to change it.'),
                     10000)
        elif name == 'audio_merge':
            if m.audio_state == 'video':
                return
            self._set_audio_state('video')
            self.say(tr('The sound is back inside the video.'))
        elif name == 'audio_separate':
            if self._busy():
                return
            # always re-run: old stems (often from the weaker spleeter default) must not be reused
            self._prefer_hq_separator()
            cfg = self._step_cfg()
            self._persist(cfg)
            self._start_step('separate', cfg, {'redo': True})

    def _prefer_hq_separator(self):
        """Spleeter was the old default and sounds noisy; move existing installs to UVR HQ once."""
        from videotrans.configure.config import settings
        model = str(settings.get('uvr_models') or '')
        if model.startswith('spleeter') or not model:
            settings['uvr_models'] = 'UVR-MDX-NET-Inst_HQ_4'
            try:
                settings._save_to_disk()
            except Exception:  # noqa
                pass

    def _finish_separation(self):
        if not self._separated_files():
            self.say(tr('The vocals and the music could not be separated'), 10000)
            return
        self._set_audio_state('separated')
        self.select_tool('audio')
        self.say(tr('Vocals and music are on their own tracks, at the same volume as the original sound.'), 10000)

    def add_music(self):
        from PySide6.QtWidgets import QFileDialog
        fmt = ' '.join('*.' + f for f in constants.AUDIO_EXITS)
        path, _ = QFileDialog.getOpenFileName(self.win, tr('Add music...'), params.get('last_opendir', ''),
                                              f'Audio ({fmt})')
        if path:
            self.win.back_audio.setText(Path(path).as_posix())

    def _music_loop_changed(self, on: bool):
        self._music_loop = bool(on)
        self.refresh_bgm()
        self._sidecar_soon()

    # ------------------------------------------------------------------ effects
    def refresh_bgm(self):
        w = self.win
        path = w.back_audio.text().strip()
        if path and Path(path).is_file():
            info = media_probe.probe(path) or {}
            dur = int(info.get('time') or 0)
            if w.model.video_ms:
                dur = w.model.video_ms if self._music_loop else (min(dur, w.model.video_ms) if dur else w.model.video_ms)
            w.model.set_media_bar('bgm', Path(path).name, dur)
            self._wave('bgm', path)
            w.player.set_layer('bgm', path)
        else:
            w.model.set_media_bar('bgm', '', 0)
            w.timeline.view.peaks.pop('bgm', None)
            w.player.set_layer('bgm', '')
        self.apply_player_volumes()
        self.refresh_audio_ui()
        self._sidecar_soon()

    def refresh_caption_style(self, force: bool = False):
        """Mirror ass.json (also edited by the full style dialog) onto the preview and the panel."""
        try:
            mtime = Path(caption_style.STYLE_FILE).stat().st_mtime
        except OSError:
            mtime = 0
        if not force and mtime == self._style_mtime:
            return
        self._style_mtime = mtime
        style = caption_style.load()
        self.win.text_panel.set_box(caption_style.read_box(style))
        self.win.player.canvas.caption_style = {**self.win.player.canvas.caption_style,
                                                **caption_style.preview_params(style)}
        self.win.player.canvas.update()

    def _caption_moved(self, xoff: float, bottom: float, final: bool):
        """Dragging a subtitle on the video moves the burned-in position of every subtitle."""
        if not final:
            return
        caption_style.save_position(xoff, bottom)
        try:
            self._style_mtime = Path(caption_style.STYLE_FILE).stat().st_mtime
        except OSError:
            self._style_mtime = None
        self.say(tr('All subtitles moved'), 4000)

    def reset_caption_position(self):
        caption_style.save_position(0.0, 10 / caption_style.PLAY_RES_Y)
        self.refresh_caption_style(force=True)
        self.say(tr('Subtitle position reset'), 4000)

    def _caption_box_changed(self, enabled: bool, color: str, opacity: float, padding: int):
        caption_style.save_box(enabled, color, opacity, padding)
        try:
            self._style_mtime = Path(caption_style.STYLE_FILE).stat().st_mtime
        except OSError:
            self._style_mtime = None
        style = caption_style.load()
        cv = self.win.player.canvas
        cv.caption_style = {**cv.caption_style, **caption_style.preview_params(style)}
        cv.update()
        if enabled:
            st = self.win.subtitle_type
            if st.currentIndex() == 0:
                self.say(tr('Subtitle background is applied when subtitles are burned into the video.'))

    def refresh_effects(self):
        """Cover box and logo from the settings widgets onto the preview."""
        w = self.win
        self.refresh_caption_style()
        cv = w.player.canvas
        sig = (
            w.cover_source_hardsub.isChecked(), getattr(w, 'cover_hardsub_x', 0), getattr(w, 'cover_hardsub_y', -1),
            getattr(w, 'cover_hardsub_w', 1), w.cover_hardsub_pct.text() if hasattr(w, 'cover_hardsub_pct') else '',
            w.embed_logo.isChecked(), w.logo_path.text(), w.logo_size.text(), w.logo_margin.text(),
            w.logo_pos.currentIndex(),
        )
        if sig == self._effects_sig:
            return
        self._effects_sig = sig
        cover = None
        if sig[0]:
            try:
                from videotrans.component.cover_hardsub_pos import cover_box_from_window
                b = cover_box_from_window(w)
                cover = (b['cover_hardsub_x'], b['cover_hardsub_y'], b['cover_hardsub_w'],
                         b['cover_source_hardsub_pct'])
            except Exception:
                cover = None
        logo = None
        if sig[5] and sig[6] and Path(sig[6]).is_file():
            pm = QPixmap(sig[6])
            try:
                lw, lh = [int(float(v)) for v in sig[7].lower().replace('×', 'x').split('x')[:2]]
            except (ValueError, TypeError):
                lw, lh = 150, 150
            try:
                margin = int(float(sig[8] or 10))
            except ValueError:
                margin = 10
            if not pm.isNull():
                logo = {'pixmap': pm, 'pos': sig[9], 'w': lw, 'h': lh, 'margin': margin}
        cv.cover = cover
        cv.logo = logo
        cv.update()

    # ------------------------------------------------------------- start / run
    def start_clicked(self):
        """Replaces the old direct ``check_start`` binding."""
        wa = self.wa
        if wa is None:
            return
        if app_cfg.current_status == 'ing':
            wa.check_start()
            return
        if not self.media and getattr(wa, 'queue_mp4', None):
            self.add_media(list(wa.queue_mp4), open_first=True)
        if not self.media:
            wa.check_start()      # shows the usual "select a video" message
            return
        self._push_queue()
        if not self._prepare_run():
            return
        wa.check_start()

    def _prepare_run(self) -> bool:
        w = self.win
        m = w.model
        if self.gate:
            return True
        if m.dirty:
            if not self.save_captions():
                return False
        else:
            self.save_sidecar()
        has_files = any(Path(p).is_file() for p in (self.files.get('source_sub', ''), self.files.get('target_sub', ''))
                        if p)
        if w.clear_cache.isChecked() and has_files:
            box = QMessageBox(w)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle(tr('Clear existing files'))
            box.setText(tr('"Clear existing files" is on. Starting will delete the captions you edited.'))
            keep = box.addButton(tr('Keep my edits'), QMessageBox.AcceptRole)
            wipe = box.addButton(tr('Clear and start over'), QMessageBox.DestructiveRole)
            box.addButton(tr('Cancel'), QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is keep:
                w.clear_cache.setChecked(False)
            elif box.clickedButton() is not wipe:
                return False
        return True

    def on_status(self, kind: str):
        """Called by ``update_status`` with 'ing' / 'stop' / 'end'."""
        w = self.win
        if kind == 'ing':
            w.review_bar.hide()
            self.say(tr('Processing... the editor pauses here when the captions need checking.'), 10000)
            return
        self.gate = None
        w.review_bar.hide()
        self._push_queue()
        if kind == 'end' and self.active:
            self.files = self.files_for(self.active)
            self.reload_captions()
            self.load_dub()
            self.refresh_pool()
            self.say(tr('Finished'))
            self._burn_texts()
        self.refresh_home()

    # --------------------------------------------------------------- review gate
    def open_gate(self, kind: str, d) -> bool:
        """Show the review bar for a paused pipeline. Returns False to use the legacy dialog."""
        if self.bypass:
            self.bypass = False
            return False
        w = self.win
        if kind == 'edit_subtitle_target' and w.enable_diariz.isChecked():
            return False
        path = app_cfg.onlyone_source_sub if kind == 'edit_subtitle_source' else app_cfg.onlyone_target_sub
        if not path or not Path(str(path)).is_file():
            return False
        video = str(getattr(app_cfg, 'onlyone_name', '') or '')
        if video and video != self.active and Path(video).is_file():
            if video not in self.media:
                self.media.append(video)
            self.active = video
            w.player.load(video)
        key = 'source_sub' if kind == 'edit_subtitle_source' else 'target_sub'
        self.files[key] = str(path)
        self.gate = {'kind': kind, 'd': d, 'path': str(path)}
        self.reload_captions()
        self.load_dub()
        text = (tr('Check the original captions, then continue.') if kind == 'edit_subtitle_source'
                else tr('Check the translated captions, then continue to dubbing.'))
        if kind == 'edit_subtitle_source':
            summary = self._load_fusion(str(path))
            if summary:
                text += '  ' + summary
        w.review_bar.label.setText(text)
        w.review_bar.show()
        self.show_editor()
        self.select_tool('captions')
        w.timeline.view.fit()
        w.activateWindow()
        w.raise_()
        return True

    def finish_gate(self, save: bool = True):
        g = self.gate
        if not g:
            return
        if save and not self.save_captions_for_gate():
            return
        self.gate = None
        self.win.review_bar.hide()
        wa = self.wa
        if g['kind'] == 'edit_subtitle_target':
            app_cfg.line_roles = {}
        if wa:
            wa.set_djs_timeout()

    def save_captions_for_gate(self) -> bool:
        kind = self.gate['kind']
        m = self.win.model
        track = 'cap_src' if kind == 'edit_subtitle_source' else 'cap_tgt'
        path = self.gate['path']
        if not m.tracks[track].clips:
            QMessageBox.warning(self.win, tr('Captions'), tr('There are no captions to continue with.'))
            return False
        try:
            self._backup(path)
            Path(path).write_text(m.to_srt(track), encoding='utf-8')
        except OSError as e:
            QMessageBox.critical(self.win, tr('Save'), str(e))
            return False
        m.dirty = False
        self.win.timeline.refresh_buttons()
        self._mark_title()
        return True

    def gate_advanced(self):
        g = self.gate
        if not g or not self.wa:
            return
        if self.win.model.dirty:
            self.save_captions_for_gate()
        self.gate = None
        self.win.review_bar.hide()
        self.bypass = True
        self.wa.update_data('', g['d'])
        self.bypass = False
        # the legacy dialog saved its own version of the file
        self.reload_captions()

    def gate_stop(self):
        self.gate = None
        self.win.review_bar.hide()
        if self.wa:
            self.wa.update_status('stop')

    # ---------------------------------------------------------- external AI review
    def _lang_name(self, combo_text: str) -> str:
        return combo_text if combo_text and combo_text != '-' else ''

    def _source_gate(self) -> bool:
        return bool(self.gate and self.gate.get('kind') == 'edit_subtitle_source')

    def copy_for_ai(self):
        if self._source_gate():
            return self.copy_source_for_ai()
        from PySide6.QtWidgets import QApplication
        from videotrans.util.ai_review import TARGET_CPS, build_review_prompt, glossary_text
        rows, _map = ai_bridge.review_rows(self.win.model)
        if not rows:
            self.say(tr('There are no translated captions to review yet.'))
            return
        w = self.win
        prompt = build_review_prompt(
            rows,
            target_language=self._lang_name(w.target_language.currentText()),
            source_language=self._lang_name(w.source_language.currentText()),
            glossary=glossary_text('\n'.join(r.source for r in rows)),
        )
        QApplication.clipboard().setText(prompt)
        slow = sum(1 for r in rows if r.cps > TARGET_CPS)
        QMessageBox.information(
            w, tr('Copy for AI review'),
            trf('Copied {} captions ({} are too fast to dub). Paste them into Gemini, copy its answer, '
                'then click "Paste AI result".', len(rows), slow))

    def _ask_ai_reply(self, clipboard_text: str):
        from videotrans.editor.dialogs import PasteAIDialog
        dlg = PasteAIDialog(self.win, clipboard_text)
        return dlg.reply() if dlg.exec() else None

    def _fusion_data(self) -> dict:
        """What the on-screen caption check stored next to the original captions."""
        from videotrans.task._stage_hardsub import fusion_file_for
        src = self.files.get('source_sub', '')
        if not src:
            return {}
        file = fusion_file_for(src)
        if not file.is_file():
            return {}
        try:
            return json.loads(file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def copy_source_for_ai(self):
        """Prompt for the doubtful original-language lines: the whole script as context + the evidence per line."""
        from PySide6.QtWidgets import QApplication
        from videotrans.util.ai_review import build_source_check_prompt, glossary_text
        w = self.win
        rows, _map = ai_bridge.source_rows(w.model, self._fusion_data().get('rows', []))
        if not rows:
            self.say(tr('There are no original captions yet.'))
            return
        doubts = [r for r in rows if r.doubt]
        if not doubts:
            self.say(tr('No doubtful lines: nothing to verify.'))
            return
        prompt = build_source_check_prompt(
            rows, source_language=self._lang_name(w.source_language.currentText()),
            glossary=glossary_text('\n'.join(r.text for r in rows)))
        QApplication.clipboard().setText(prompt)
        QMessageBox.information(
            w, tr('Copy doubtful lines for AI'),
            trf('Copied the prompt with {} doubtful lines (of {}). Paste it into Gemini, copy its answer, '
                'then click "Paste AI answer".', len(doubts), len(rows)))

    def paste_source_from_ai(self):
        w = self.win
        rows, line_to_clip = ai_bridge.source_rows(w.model, self._fusion_data().get('rows', []))
        doubts = [r for r in rows if r.doubt]
        if not doubts:
            return
        self._paste_reply(len(doubts), line_to_clip, lambda reply: ai_bridge.plan_source_changes(rows, reply),
                          glossary=False)

    # ------------------------------------------------------------------ reference captions (words from Gemini)
    def copy_reference_prompt(self):
        from PySide6.QtWidgets import QApplication
        from videotrans.util import reference_captions as rc
        w = self.win
        name = pg.get_active()
        terms = [t['source'] for t in pg.load_project(name)['terms'] if t.get('source')] if name else []
        QApplication.clipboard().setText(rc.build_prompt(self._lang_name(w.source_language.currentText()), terms))
        QMessageBox.information(
            w, tr('Reference captions (Gemini)'),
            tr('Copied the prompt. Open Gemini, attach the video, paste the prompt, copy its answer, '
               'then click "Paste Gemini text".'))

    def paste_reference(self):
        """Words from the pasted transcript, timing from the recognised speech (one undo step)."""
        from PySide6.QtWidgets import QApplication
        from videotrans.editor.dialogs import PasteAIDialog
        from videotrans.util import reference_captions as rc
        w = self.win
        m = w.model
        speech = m.to_cues('cap_src')
        if not speech:
            self.say(tr('Recognise the speech first: the timing comes from it.'))
            return
        dlg = PasteAIDialog(
            w, QApplication.clipboard().text() if len(QApplication.clipboard().text()) > 200 else '',
            title=tr('Reference captions (Gemini)'),
            label=tr("Paste Gemini's text here (one caption per line; numbers, times and translations are ignored):"),
            placeholder='...\n...\n...', any_text=True)
        if not dlg.exec():
            return
        pairs = rc.parse_reference_hints(dlg.reply())
        if not pairs:
            QMessageBox.warning(w, tr('Reference captions (Gemini)'), tr('No caption lines found in the pasted text.'))
            return
        res = rc.align([p[0] for p in pairs], speech, hints=[p[1] for p in pairs])
        guessed = res.stats.get('guessed', 0)
        question = trf('{} reference lines become {} captions (they were {} before).', len(pairs), len(res.cues), len(speech))
        if guessed:
            question += '\n' + trf('{} lines were not heard by speech recognition: their time is a guess (amber).', guessed)
        if res.unwritten:
            question += '\n' + trf('{} spoken lines are not in the reference and will be removed, for example: {}',
                                   len(res.unwritten), '; '.join(res.unwritten[:3]))
        if m.tracks['cap_tgt'].clips:
            question += '\n\n' + tr('The translated captions no longer match: translate again afterwards.')
        if QMessageBox.question(w, tr('Reference captions (Gemini)'), question + '\n\n' + tr('Apply? (Ctrl+Z undoes)')) \
                != QMessageBox.Yes:
            return
        ids = m.replace_cues('cap_src', res.cues)
        review = {cid for cid, c in zip(ids, res.cues) if not c['timed']}
        w.timeline.view.flagged = set()
        w.timeline.view.review = review
        w.timeline.view.update()
        self.say(trf('{} captions from the reference. Amber ones need a look; Ctrl+Z undoes; remember to save.',
                     len(ids)), 12000)

    def paste_from_ai(self):
        if self._source_gate():
            return self.paste_source_from_ai()
        w = self.win
        rows, line_to_clip = ai_bridge.review_rows(w.model)
        if not rows:
            return
        self._paste_reply(len(rows), line_to_clip, lambda reply: ai_bridge.plan_changes(rows, reply))

    def _paste_reply(self, total: int, line_to_clip, plan, glossary: bool = True):
        from PySide6.QtWidgets import QApplication
        w = self.win
        reply = self._ask_ai_reply(QApplication.clipboard().text())
        if reply is None:
            return
        parsed, changed = plan(reply)
        if not parsed.texts:
            QMessageBox.warning(w, tr('Paste AI result'),
                                tr('No "NUMBER|text" lines found. Paste the full AI answer.'))
            return
        notes = []
        if parsed.missing:
            notes.append(trf('Missing captions kept as they are: {}', len(parsed.missing)))
        if parsed.unknown:
            notes.append(trf('Ignored unknown numbers: {}', len(set(parsed.unknown))))
        if parsed.empty:
            notes.append(trf('Ignored empty answers: {}', len(parsed.empty)))
        if parsed.duplicate:
            notes.append(trf('Ignored duplicate lines: {}', len(parsed.duplicate)))
        question = trf('{} of {} captions will change. Timing and caption count stay untouched.',
                       len(changed), total)
        if notes:
            question += '\n\n' + '\n'.join(notes)
        if not changed:
            QMessageBox.information(w, tr('Paste AI result'), question)
            return
        if QMessageBox.question(w, tr('Paste AI result'), question + '\n\n' + tr('Apply?')) != QMessageBox.Yes:
            return
        ids = ai_bridge.apply_changes(w.model, line_to_clip, parsed, changed)
        self._ai_ids = set(ids)
        w.timeline.view.flagged |= self._ai_ids
        w.timeline.view.review -= self._ai_ids
        w.timeline.view.update()
        self._ai_undo_len = len(w.model._undo)
        w.captions_panel.ai_revert_btn.setEnabled(bool(ids))
        self.say(trf('{} captions updated from the AI. They are marked green on the timeline; Ctrl+Z undoes.',
                     len(ids)), 12000)
        if glossary:
            self._add_ai_glossary(parsed.glossary)

    def revert_ai(self):
        m = self.win.model
        if self._ai_undo_len != len(m._undo):
            self.say(tr('Other edits were made after the AI result. Use Undo (Ctrl+Z) on the timeline.'))
            return
        m.undo()
        self.win.timeline.view.flagged -= getattr(self, '_ai_ids', set())
        self.win.captions_panel.ai_revert_btn.setEnabled(False)
        self._ai_undo_len = -1
        self.say(tr('AI changes undone'))

    def _add_ai_glossary(self, terms):
        name = pg.get_active()
        if not terms or not name:
            return
        if QMessageBox.question(
                self.win, tr('Project glossary'),
                trf('The AI suggested {} glossary terms. Add the new ones to project "{}"?', len(terms), name)
        ) != QMessageBox.Yes:
            return
        added = pg.merge_terms(name, terms, '')
        QMessageBox.information(self.win, tr('Project glossary'), trf('{} new terms added to "{}"', added, name))

    # ------------------------------------------------------------- separate steps
    STEP_TITLES = {
        'recognize': 'Recognizing speech...',
        'ocr': 'Checking against the on-screen captions...',
        'translate': 'Translating the captions...',
        'voice': 'Generating the voice-over...',
        'separate': 'Separating the vocals and the music...',
        'export': 'Exporting...',
    }

    def _busy(self) -> bool:
        if self.stage_job is not None or (getattr(self, '_redub_job', None) and self._redub_job.isRunning()):
            self.say(tr('A step is still running. Wait for it or stop it first.'))
            return True
        if self.gate or app_cfg.current_status == 'ing':
            self.say(tr('The old all-in-one pipeline is still running.'))
            return True
        if not self.active:
            self.say(tr('Open a video first'))
            return True
        return False

    def _input_file(self):
        from videotrans.util.help_ffmpeg import format_video
        base = self.base_dir() or (Path(self.active).parent / '_video_out').as_posix()
        return format_video(self.active, base)

    def _step_cfg(self) -> dict:
        wa = self.wa
        if wa is None:
            raise RuntimeError('The window actions are not ready')
        cfg = wa.collect_cfg()
        # sound is handled by the timeline now (extract / separate buttons, one volume per track): no step may
        # separate, mix or re-level anything behind the user's back
        cfg.update(is_separate=False, embed_bgm=False, keep_original_audio=False, background_music='',
                   original_audio_volume=1.0, backaudio_volume=1.0)
        return cfg

    def _voice_hint(self) -> str:
        m = self.win.model
        text = tr('The voice-over is on the timeline. It was levelled to match film dialogue; drag its volume if you want it louder or quieter.')
        if any(x['kind'] in ('video', 'orig', 'vocal') for x in m.layers()):
            text += ' ' + tr('The original sound keeps playing at its own volume.')
        return text

    def _persist(self, cfg: dict):
        """Keep the settings the way the old Start button did (never the clean-up switches)."""
        keep = {k: v for k, v in cfg.items() if k not in ('clear_cache', 'only_out_mp4')}
        params.getset_params(keep)
        params.save()

    def _confirm_overwrite(self, kind: str) -> bool:
        key = 'source_sub' if kind == 'recognize' else 'target_sub'
        path = self.files.get(key, '')
        if not path or not Path(path).is_file() or Path(path).stat().st_size == 0:
            return True
        text = (tr('The original captions already exist. Recognise again? The current file is kept as a backup.')
                if kind == 'recognize' else
                tr('The translated captions already exist. Translate again? The current file is kept as a backup.'))
        return QMessageBox.question(self.win, tr(self.STEP_TITLES[kind]).rstrip('.'), text) == QMessageBox.Yes

    def _check_step(self, kind: str, cfg: dict) -> bool:
        from videotrans import translator
        wa = self.wa
        if kind == 'recognize':
            return wa.check_reccogn() is True
        if kind == 'translate':
            rs = translator.is_allow_translate(translate_type=cfg['translate_type'],
                                               show_target=cfg['target_language_code'])
            if rs is not True:
                self.say(str(rs), 12000)
                return False
        if kind == 'voice':
            return wa.check_tts() is True
        return True

    def run_step(self, kind: str, opts: Optional[dict] = None) -> bool:
        """Run one module on its own; the result is shown on the timeline when it ends."""
        if self._busy():
            return False
        w = self.win
        if w.model.dirty and not self.save_captions():
            return False
        if kind in ('recognize', 'translate') and not self._confirm_overwrite(kind):
            return False
        cfg = self._step_cfg()
        if not self._check_step(kind, cfg):
            return False
        self._persist(cfg)
        return self._start_step(kind, cfg, opts or {})

    def _start_step(self, kind: str, cfg: dict, opts: dict) -> bool:
        from videotrans.task.stage_job import StageJob
        w = self.win
        if kind == 'recognize':
            opts = {**opts, 'inline_ocr': bool(params.get('ocr_hardsub_check', False)), 'redo': True}
        if kind == 'voice':
            # TTS volume is baked into the file; the mixer applies voice_volume again on export.
            # Generate at unity here so dragging the Voice-over slider only counts once.
            # Loudness vs the original sound is handled by level_voice() after dubbing.
            cfg = dict(cfg)
            cfg['volume'] = '+0%'
        job = StageJob(kind, cfg, self._input_file(), opts, parent=w)
        job.finishedStep.connect(self._step_done)
        self.stage_job = job
        self._last_log = ''
        self._set_busy(True)
        w.stage_bar.begin(tr(self.STEP_TITLES[kind]))
        job.start()
        return True

    def _set_busy(self, on: bool):
        w = self.win
        cp, ap = w.captions_panel, w.audio_panel
        for b in (cp.run_recognize_btn, cp.run_ocr_btn, cp.run_translate_btn, ap.run_voice_btn, w.startbtn,
                  ap.extract_btn, ap.separate_btn, ap.merge_btn):
            b.setEnabled(not on)
        # the step writes the SRT files and reloads the tracks: no edits meanwhile
        w.timeline.setEnabled(not on)
        w.inspector.setEnabled(not on)

    def stop_step(self):
        job = self.stage_job
        redub = getattr(self, '_redub_job', None)
        if job is None and not (redub and redub.isRunning()):
            return
        if job is not None:
            job.stop()
        if redub and redub.isRunning():
            self._redub_stop = True
        self.win.stage_bar.stop_btn.setEnabled(False)
        self.win.stage_bar.log(tr('Stopping...'))

    def _on_hub(self, uuid, msg):
        job = self.stage_job
        if job is None or uuid != job.uuid:
            return
        try:
            kind, text = msg['type'], msg['text']
        except (KeyError, TypeError, AttributeError):
            return
        bar = self.win.stage_bar
        if kind == 'logs' and text:
            line = str(text).strip().splitlines()[0][:160] if str(text).strip() else ''
            if line:
                self._last_log = line
                bar.log(line)
        elif kind == 'set_precent':
            try:
                bar.percent(float(str(text).split('???')[1]))
            except (IndexError, ValueError):
                pass

    def _step_done(self, kind: str, ok: bool, message: str, output: str):
        job, self.stage_job = self.stage_job, None
        if job is not None:
            job.wait(2000)
        w = self.win
        w.stage_bar.hide()
        self._set_busy(False)
        self.files = self.files_for(self.active) if self.active else {}
        if not ok:
            if message and message != tr('Stopped'):
                self._notify(tr(self.STEP_TITLES[kind]).rstrip('.'), message, error=True)
            else:
                self.say(tr('Stopped'))
            self._after_step(kind)
            return
        self._after_step(kind)
        if kind == 'recognize':
            self.select_tool('captions')
            self.say(tr('Original captions are on the timeline. Check them, then continue with the next step.'), 12000)
        elif kind == 'ocr':
            summary = self._load_fusion(self.files.get('source_sub', ''))
            self.say(summary or self._last_log or tr('The on-screen caption check made no change.'), 12000)
        elif kind == 'translate':
            self.say(tr('Translated captions are on the timeline.'), 12000)
        elif kind == 'voice':
            self.say(self._voice_hint(), 12000)
        elif kind == 'separate':
            self._finish_separation()
        elif kind == 'export':
            self._export_finished(output)
        self.refresh_pool()
        self.refresh_home()

    def _after_step(self, kind: str):
        """Show what the step left on disk."""
        if kind in ('recognize', 'ocr', 'translate', 'voice'):
            self.reload_captions()
        if kind in ('voice', 'export'):
            self.load_dub()
        if kind == 'separate':
            self.refresh_audio_ui()
        if kind == 'voice':
            self.select_tool('audio')

    def _notify(self, title: str, text: str, error: bool = False, folder: str = ''):
        box = QMessageBox(self.win)
        box.setIcon(QMessageBox.Critical if error else QMessageBox.Information)
        box.setWindowTitle(title)
        box.setText(text)
        show = box.addButton(tr('Show in folder'), QMessageBox.AcceptRole) if folder else None
        box.addButton(tr('Close'), QMessageBox.RejectRole)
        box.exec()
        if show is not None and box.clickedButton() is show:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    # ------------------------------------------------------------------- export
    def _voice_ready(self) -> bool:
        path = self.files.get('dub_audio', '')
        return bool(path) and Path(path).is_file()

    def _export_summary(self) -> str:
        m = self.win.model
        ready = self._voice_ready()
        lines = []
        heard = {x['kind']: x['volume'] for x in m.layers(ready)}
        for kind in ('video', 'orig', 'vocal', 'music', 'bgm', 'voice'):
            exists = {'video': m.audio_state == 'video' and self._has_audio, 'orig': m.audio_state == 'extracted',
                      'vocal': m.audio_state == 'separated', 'music': m.audio_state == 'separated',
                      'bgm': bool(m.tracks['bgm'].clips), 'voice': ready}[kind]
            if not exists:
                continue
            name = tr(SOUND_NAMES[kind])
            lines.append(trf('{}: {}%', name, round(heard[kind] * 100)) if kind in heard else f'{name}: ' + tr('muted'))
        if not ready:
            lines.append(tr('Voice-over: not generated yet'))
        if not heard:
            lines.append(tr('The video will have no sound.'))
        lines.append(trf('Text overlays: {}', len(m.tracks['text'].clips)))
        lines.append(trf('Captions: {} original, {} translated', len(m.tracks['cap_src'].clips),
                         len(m.tracks['cap_tgt'].clips)))
        return '\n'.join(lines)

    def open_export(self):
        """The Export button: choose what to produce, then everything on the timeline is rendered."""
        if self._busy():
            return
        w = self.win
        d = w.export_dialog
        d.prepare(Path(self.active).stem, self._export_summary())
        if d.exec():
            self.run_export(d.options())

    def run_export(self, options: dict) -> bool:
        w = self.win
        m = w.model
        if m.dirty:
            if not self.save_captions():
                return False
        else:
            self.save_sidecar()
        if options.get('subtitle_type') is not None:
            w.subtitle_type.setCurrentIndex(int(options['subtitle_type']))
        cfg = self._step_cfg()
        if options.get('audio_format') and not options.get('export_video', True) and not self._voice_ready() \
                and m.tracks['voice'].muted:
            self.say(tr('Nothing to export'))
            return False
        opts = dict(options)
        opts['layers'] = m.layers(self._voice_ready())          # every sound of the timeline, at its own volume
        opts['voice'] = any(x['kind'] == 'voice' for x in opts['layers'])
        opts['voice_volume'] = m.tracks['voice'].volume
        opts['bgm_path'] = w.back_audio.text().strip()
        opts['bgm_loop'] = self._music_loop
        opts['overlays'] = m.text_overlays() if options.get('burn_text', True) else []
        opts['out_dir'] = self.files.get('target_dir', '')
        self._persist(cfg)
        return self._start_step('export', cfg, opts)

    def _export_finished(self, output: str):
        if not output:
            self.say(tr('Export finished'), 12000)
            return
        self.say(trf('Exported: {}', output), 12000)
        self._notify(tr('Export'), trf('Exported: {}', output), folder=str(Path(output).parent))

    # --------------------------------------------------------------- burn texts
    def _burn_texts(self):
        w = self.win
        if not w.export_dialog.burn_text.isChecked():
            return
        overlays = []
        for d in w.model.text_overlays():
            try:
                overlays.append(overlay_from_dict(d))
            except TypeError:
                continue
        final = self.files.get('final_mp4', '')
        if not overlays or not final or not Path(final).is_file():
            return
        info = media_probe.probe(final) or {}
        from videotrans.configure.config import TEMP_DIR
        self.say(tr('Adding the text overlays to the final video...'), 0)
        _BurnJob(final, overlays, int(info.get('width') or 1920), int(info.get('height') or 1080),
                 Path(final).parent.as_posix(), TEMP_DIR,
                 lambda out, err: self.burnFinished.emit(out, err)).start()

    def _burn_done(self, out: str, err: str):
        if err:
            self.say(trf('Could not add the text: {}', err), 12000)
        else:
            self.say(trf('Video with text saved: {}', out), 12000)

    # ----------------------------------------------------------------- projects
    def refresh_home(self):
        self.win.home.refresh(pg.get_active())

    def on_projects_changed(self):
        self.refresh_home()
        project = pg.get_active()
        if project and self.active:
            store.add_episode(project, self.active)

    def _manage_projects(self):
        from videotrans.component.project_dialog import open_project_dialog
        open_project_dialog(self.win)

    def _project_chosen(self, name: str):
        pg.set_active(name)
        from videotrans.component.project_dialog import refresh_project_button
        refresh_project_button(self.win)
        if name and self.active:
            store.add_episode(name, self.active)

    def apply_template(self, name: str):
        snap = store.load_template(name)
        if not snap:
            self.say(tr('Template not found'))
            return
        skipped = store.apply_settings(self.win, snap)
        self.say(trf('Template "{}" applied', name) + (f' ({len(skipped)} skipped)' if skipped else ''))

    def save_template(self):
        name, ok = QInputDialog.getText(self.win, tr('Save as template'), tr('Template name'))
        if ok and name.strip():
            store.save_template(name.strip(), store.snapshot_settings(self.win))
            self.win.home.refresh_templates()
            self.say(trf('Template "{}" saved', name.strip()))

    def _delete_template(self, name: str):
        store.delete_template(name)
        self.win.home.refresh_templates()

    def save_project_settings(self):
        project = pg.get_active()
        if not project:
            return
        store.save_project_settings(project, store.snapshot_settings(self.win))
        self.win.home.refresh(project)
        self.say(trf('Settings saved for "{}"', project))

    def apply_project_settings(self):
        project = pg.get_active()
        snap = store.load_project_settings(project) if project else {}
        if snap:
            store.apply_settings(self.win, snap)
            self.say(trf('Settings of "{}" applied', project))

    # ------------------------------------------------------------------ closing
    def confirm_close(self) -> bool:
        if not self._confirm_leave():
            return False
        self.shutdown()
        return True

    def shutdown(self):
        try:
            self.save_sidecar()
            self.win.player.release()
            for job in list(self._workers):
                job.wait(3000)
        except Exception as e:  # noqa
            logger.warning(f'editor shutdown: {e}')


class EditorWindowMixin:
    """Drag & drop of media files onto the window. Must come before ``QMainWindow`` in the MRO."""

    def _init_editor_window(self):
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if urls and getattr(self, 'editor', None) is not None:
            event.acceptProposedAction()
            self.editor.handle_drop(urls)
        else:
            super().dropEvent(event)
