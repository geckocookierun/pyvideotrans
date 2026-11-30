import sys,re

from pathlib import Path

from PySide6.QtCore import QTimer

from videotrans import translator, recognition, tts
from videotrans.configure.config import tr, params, settings, app_cfg,logger
from videotrans.translator import LLM_CONCERT_DICT
from videotrans.util.help_misc import ensure_safe_media_file, is_dir_not_empty, show_error


class WinActionCheckMixin:

    def set_translate_type(self, idx):
        try:
            t = self.main.target_language.currentText()
            rs = translator.is_allow_translate(translate_type=idx, show_target=t,only_key=False if t not in ['-','No'] else True)
            self.main.show_tips.setText(rs if rs is not True else '')
        except Exception as e:
            show_error(str(e))

    def set_subtitle_type(self, idx):
        if idx < 3:
            self.main.output_srt.hide()
        else:
            self.main.output_srt.setCurrentIndex(2)
            self.main.output_srt.show()

    def shound_translate(self):
        if self.main.target_language.currentText() == '-' or self.main.source_language.currentText() == '-':
            return False
        if self.main.target_language.currentText() == self.main.source_language.currentText():
            return False
        return True

    def check_tts(self):
        if tts.is_input_api(tts_type=self.main.tts_type.currentIndex()) is not True:
            return False
        if self.main.target_language.currentText() == '-' and self.main.voice_role.currentText() not in ['No', '', ' ']:
            show_error(tr('wufapeiyin'))
            return False
        return True

    def check_reccogn(self):
        langcode = translator.get_audio_code(show_source=self.main.source_language.currentText())
        recogn_type = self.main.recogn_type.currentIndex()
        model_name = self.main.model_name.currentText()
        res = recognition.is_allow_lang(langcode=langcode, recogn_type=recogn_type, model_name=model_name)
        self.main.show_tips.setText(res if res is not True else '')

        return recognition.is_input_api(recogn_type=recogn_type)

    def check_output(self):
        from PySide6.QtWidgets import QMessageBox
        input_folder = Path(self.queue_mp4[0]).parent
        output_folder = input_folder / '_video_out' if not self.main.target_dir else Path(self.main.target_dir)
        if not output_folder.exists():
            return True

        if self.main.only_out_mp4.isChecked() and input_folder.samefile(output_folder):
            show_error(
                tr("The output directory is not allowed to point to the input directory"))
            return False

        if not self.main.clear_cache.isChecked():
            return True
        for it in self.queue_mp4:
            p = Path(it)
            folder = output_folder / f'{p.stem}-{p.suffix.lower()[1:]}'
            if folder.exists() and is_dir_not_empty(str(folder)):
                reply = QMessageBox.question(
                    self.main,
                    tr("Are you sure the cleanup has been output?"),
                    tr("If you confirm to clean up, all files in the output directory will be deleted. If you manually specify the output directory, please make sure there are no important files in the directory and back it up in advance to avoid data loss.",
                       folder.as_posix()),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )

                if reply != QMessageBox.StandardButton.Yes:
                    return False
                return True
        return True

    def check_name_length(self):
        if sys.platform != 'win32':
            return True
        from PySide6.QtWidgets import QMessageBox
        for it in self.queue_mp4:
            _itlen = len(it)
            _namelen = len(Path(it).name)
            if _itlen > 250:
                reply = QMessageBox.question(
                    self.main,
                    tr("The filename is too long"),
                    tr("Filename length check", _namelen, _itlen) + f"\n\n{it}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )

                if reply != QMessageBox.StandardButton.Yes:
                    return False
                return True
        return True

    def collect_cfg(self) -> dict:
        """Every processing setting of the window as a task config, without validating or touching the UI.

        The editor runs single steps (recognise, translate, voice-over, export) with this; ``check_start``
        keeps its own copy because it validates while it reads.
        """
        m = self.main
        cfg = {}
        cfg['translate_type'] = m.translate_type.currentIndex()
        cfg['source_language'] = m.source_language.currentText()
        cfg['target_language'] = m.target_language.currentText()
        cfg['source_language_code'] = translator.get_code(show_text=cfg['source_language'])
        cfg['target_language_code'] = translator.get_code(show_text=cfg['target_language'])
        cfg['clear_cache'] = False
        cfg['only_out_mp4'] = False
        cfg['fix_punc'] = m.fix_punc.currentIndex()
        cfg['tts_type'] = m.tts_type.currentIndex()
        cfg['voice_role'] = m.voice_role.currentText()

        def signed(value, unit):
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = 0
            return f'+{value}{unit}' if value >= 0 else f'{value}{unit}'

        cfg['volume'] = signed(m.volume_rate.value(), '%')
        cfg['pitch'] = signed(m.pitch_rate.value(), 'Hz')
        cfg['voice_rate'] = signed(m.voice_rate.value(), '%')
        cfg['recogn_type'] = m.recogn_type.currentIndex()
        cfg['model_name'] = m.model_name.currentText()
        cfg['remove_noise'] = m.remove_noise.isChecked()
        cfg['subtitle_type'] = m.subtitle_type.currentIndex()
        cfg['voice_autorate'] = m.voice_autorate.isChecked()
        cfg['video_autorate'] = m.video_autorate.isChecked()
        cfg['keep_original_audio'] = bool(m.keep_original_audio.isChecked())
        try:
            cfg['original_audio_volume'] = float(m.original_volume.text())
        except (TypeError, ValueError):
            cfg['original_audio_volume'] = 0.3
        cfg['cover_source_hardsub'] = bool(m.cover_source_hardsub.isChecked())
        try:
            from videotrans.component.cover_hardsub_pos import cover_box_from_window
            cfg.update(cover_box_from_window(m))
        except (TypeError, ValueError):
            cfg.update({'cover_source_hardsub_pct': 0.14, 'cover_hardsub_x': 0.0, 'cover_hardsub_y': -1.0,
                        'cover_hardsub_w': 1.0})
        cfg['embed_logo'] = bool(m.embed_logo.isChecked())
        cfg['logo_path'] = m.logo_path.text().strip()
        cfg['logo_pos'] = m.logo_pos.currentIndex()
        cfg['logo_size'] = m.logo_size.text().strip() or '80x80'
        try:
            cfg['logo_margin'] = int(m.logo_margin.text().strip())
        except (TypeError, ValueError):
            cfg['logo_margin'] = 10
        cfg['floating_channel'] = bool(m.floating_channel.isChecked())
        cfg['channel_name'] = m.channel_name.currentText().strip() or 'Gamma Arabicsub'
        cfg['is_separate'] = m.is_separate.isChecked()
        cfg['embed_bgm'] = m.embed_bgm.isChecked()
        cfg['background_music'] = m.back_audio.text().strip()
        cfg['enable_diariz'] = m.enable_diariz.isChecked()
        cfg['recogn2pass'] = False
        cfg['nums_diariz'] = m.nums_diariz.currentIndex()
        cfg['rephrase'] = m.rephrase.isChecked()
        narration_mode = (m.narration_mode.currentData() if hasattr(m, 'narration_mode') else 'none') or 'none'
        if narration_mode not in ('none', 'third'):
            narration_mode = 'none'
        cfg['narration_mode'] = narration_mode
        cfg['third_person_narration'] = narration_mode != 'none'
        cfg['narration_style'] = 'third'
        cfg['is_cuda'] = m.enable_cuda.isChecked()
        cfg['remove_silent_mid'] = False
        cfg['align_sub_audio'] = True
        if not cfg['voice_autorate'] and not cfg['video_autorate']:
            cfg['remove_silent_mid'] = m.remove_silent_mid.isChecked()
            cfg['align_sub_audio'] = m.align_sub_audio.isChecked()
        cfg['app_mode'] = m.app_mode
        cfg['output_srt'] = m.output_srt.currentIndex()
        cfg['loop_backaudio'] = m.is_loop_bgm.currentIndex()
        try:
            cfg['backaudio_volume'] = float(m.bgmvolume.text())
        except (TypeError, ValueError):
            cfg['backaudio_volume'] = 0.8
        return cfg

    def check_start(self):
        from videotrans import recognition, translator
        if app_cfg.current_status == 'ing':
            self.update_status('stop')
            return
        self.main.startbtn.setDisabled(True)
        self.cfg = {}
        app_cfg.line_roles = {}
        self.is_render = False
        app_cfg.set_countdown(int(float(settings.get('countdown_sec', 1))))

        if len(self.queue_mp4) < 1:
            show_error(tr("Video file must be selected"))
            self.main.startbtn.setDisabled(False)
            return

        self.cfg['translate_type'] = self.main.translate_type.currentIndex()
        self.cfg['source_language'] = self.main.source_language.currentText()
        self.cfg['target_language'] = self.main.target_language.currentText()
        # 直接返回 LANG_CODE 的键作为标识，真实目标语言名称在  runner 入口获取
        self.cfg['source_language_code'] = translator.get_code(show_text=self.cfg['source_language'])
        self.cfg['target_language_code'] = translator.get_code(show_text=self.cfg['target_language'])


        self.cfg['clear_cache'] = self.main.clear_cache.isChecked()
        self.cfg['only_out_mp4'] = self.main.only_out_mp4.isChecked()
        self.cfg['fix_punc'] = self.main.fix_punc.currentIndex()

        self.cfg['tts_type'] = self.main.tts_type.currentIndex()
        self.cfg['voice_role'] = self.main.voice_role.currentText()
        try:
            volume = int(self.main.volume_rate.value())
            pitch = int(self.main.pitch_rate.value())
        except (ValueError, TypeError):
            volume = 0
            pitch = 0
        self.cfg['volume'] = f'+{volume}%' if volume >= 0 else f'{volume}%'
        self.cfg['pitch'] = f'+{pitch}Hz' if pitch >= 0 else f'{pitch}Hz'

        self.cfg['recogn_type'] = self.main.recogn_type.currentIndex()
        if self.cfg['recogn_type'] == recognition.Faster_Whisper_XXL and not self.show_xxl_select():
            self.main.startbtn.setDisabled(False)
            return
        self.cfg['model_name'] = self.main.model_name.currentText()
        self.cfg['remove_noise'] = self.main.remove_noise.isChecked()

        self.cfg['subtitle_type'] = self.main.subtitle_type.currentIndex()

        self.cfg['voice_rate'] = self.main.voice_rate.value()
        try:
            voice_rate = int(self.main.voice_rate.value())
        except (TypeError, ValueError):
            voice_rate = 0
        self.cfg['voice_rate'] = f"+{voice_rate}%" if voice_rate >= 0 else f"{voice_rate}%"
        self.cfg['voice_autorate'] = self.main.voice_autorate.isChecked()
        self.cfg['video_autorate'] = self.main.video_autorate.isChecked()

        self.cfg['keep_original_audio'] = bool(
            hasattr(self.main, 'keep_original_audio') and self.main.keep_original_audio.isChecked()
        )
        try:
            self.cfg['original_audio_volume'] = float(
                self.main.original_volume.text()
            ) if hasattr(self.main, 'original_volume') else 0.3
        except (TypeError, ValueError):
            self.cfg['original_audio_volume'] = 0.3
        self.cfg['cover_source_hardsub'] = bool(
            hasattr(self.main, 'cover_source_hardsub') and self.main.cover_source_hardsub.isChecked()
        )
        try:
            from videotrans.component.cover_hardsub_pos import cover_box_from_window
            self.cfg.update(cover_box_from_window(self.main))
        except (TypeError, ValueError):
            self.cfg['cover_source_hardsub_pct'] = 0.14
            self.cfg['cover_hardsub_x'] = 0.0
            self.cfg['cover_hardsub_y'] = -1.0
            self.cfg['cover_hardsub_w'] = 1.0
        self.cfg['embed_logo'] = bool(
            hasattr(self.main, 'embed_logo') and self.main.embed_logo.isChecked()
        )
        self.cfg['logo_path'] = (
            self.main.logo_path.text().strip() if hasattr(self.main, 'logo_path') else ''
        )
        self.cfg['logo_pos'] = (
            self.main.logo_pos.currentIndex() if hasattr(self.main, 'logo_pos') else 0
        )
        self.cfg['logo_size'] = (
            self.main.logo_size.text().strip() if hasattr(self.main, 'logo_size') else '80x80'
        ) or '80x80'
        try:
            self.cfg['logo_margin'] = int(
                self.main.logo_margin.text().strip()
            ) if hasattr(self.main, 'logo_margin') else 10
        except (TypeError, ValueError):
            self.cfg['logo_margin'] = 10
        if self.cfg['embed_logo']:
            if not self.cfg['logo_path'] or not Path(self.cfg['logo_path']).is_file():
                show_error(tr("Please select a logo/watermark image"))
                self.main.startbtn.setDisabled(False)
                return
        self.cfg['floating_channel'] = bool(
            hasattr(self.main, 'floating_channel') and self.main.floating_channel.isChecked()
        )
        self.cfg['channel_name'] = (
            self.main.channel_name.currentText().strip()
            if hasattr(self.main, 'channel_name') else 'Gamma Arabicsub'
        ) or 'Gamma Arabicsub'
        self.cfg['is_separate'] = self.main.is_separate.isChecked()
        self.cfg['embed_bgm'] = self.main.embed_bgm.isChecked()
        self.cfg['background_music'] = self.main.back_audio.text().strip()
        self.cfg['enable_diariz'] = self.main.enable_diariz.isChecked()
        self.cfg['recogn2pass'] = self.main.recogn2pass.isChecked()
        self.cfg['nums_diariz'] = self.main.nums_diariz.currentIndex()

        if self.check_reccogn() is not True:
            self.main.startbtn.setDisabled(False)
            return

        if self.shound_translate():
            rs=translator.is_allow_translate(
                translate_type=self.cfg['translate_type'],
                show_target=self.cfg['target_language_code'])

            self.main.show_tips.setText(rs if rs is not True else '')


        if self.check_tts() is not True:
            self.main.tts_type.setCurrentIndex(0)
            self.main.startbtn.setDisabled(False)
            return

        self.cfg['rephrase'] = self.main.rephrase.isChecked()
        narration_mode = 'none'
        if hasattr(self.main, 'narration_mode'):
            narration_mode = self.main.narration_mode.currentData() or 'none'
        elif hasattr(self.main, 'third_person_narration') and hasattr(self.main.third_person_narration, 'isChecked'):
            narration_mode = 'third' if self.main.third_person_narration.isChecked() else 'none'
        _ok_modes = ('none', 'third')
        if narration_mode not in _ok_modes:
            narration_mode = 'none'
        self.cfg['narration_mode'] = narration_mode
        self.cfg['third_person_narration'] = narration_mode != 'none'
        self.cfg['narration_style'] = 'third'
        if self.cfg['third_person_narration'] and self.cfg['translate_type'] not in translator.AI_TRANS_CHANNELS:
            show_error(tr("Third-person narration needs an AI chat channel"))
            self.main.startbtn.setDisabled(False)
            return
        self.cfg['is_cuda'] = self.main.enable_cuda.isChecked()
        self.cfg['remove_silent_mid'] = False
        self.cfg['align_sub_audio'] = True
        if not self.cfg['voice_autorate'] and not self.cfg['video_autorate']:
            self.cfg['remove_silent_mid'] = self.main.remove_silent_mid.isChecked()
            self.cfg['align_sub_audio'] = self.main.align_sub_audio.isChecked()
        if self.cuda_isok() is not True:
            self.main.startbtn.setDisabled(False)
            return

        if self.main.app_mode == 'biaozhun' and not self.cfg.get('target_language_code') and self.cfg['subtitle_type'] > 0:
            self.main.startbtn.setDisabled(False)
            return show_error(
                tr("Target language must be selected to embed subtitles"))

        if self.check_name() is not True:
            self.main.startbtn.setDisabled(False)
            return

        if self.main.rephrase.isChecked():
            try:
                ai_type = settings.get('llm_ai_type', 1)
                ai_dict=LLM_CONCERT_DICT[ai_type]
                api_key=params.get(ai_dict['api_key_name'])

                if not api_key:
                    self.main.startbtn.setDisabled(False)
                    show_error(tr('llmduanju',ai_dict['name']))
                    return
            except Exception as e:
                logger.exception(f'校验LLM纠错设置时出错:{e}',exc_info=True)

        if self.check_name_length() is not True:
            self.main.startbtn.setDisabled(False)
            return
        if self.check_output() is not True:
            self.main.startbtn.setDisabled(False)
            return

        self.set_mode()
        self.cfg['app_mode'] = self.main.app_mode
        self.cfg['output_srt'] = self.main.output_srt.currentIndex()

        self.cfg['loop_backaudio'] = self.main.is_loop_bgm.currentIndex()
        try:
            self.cfg['backaudio_volume'] = float(self.main.bgmvolume.text())
        except (TypeError, ValueError):
            self.cfg['backaudio_volume'] = 0.8

        params.getset_params(self.cfg | {"select_file_type": self.main.select_file_type.isChecked()})
        params.save()

        self.delete_process()
        self.update_status('ing')
        settings['aisendsrt'] = self.main.aisendsrt.isChecked()
        settings.save()

        self._disabled_button(True)
        self.main.startbtn.setDisabled(False)
        self.retry_queue_mp4 = []
        self.uuid_queue_mp4 = {}

        self.main.retrybtn.setVisible(False)
        # 删除每个name文件中的  % *?" 等特殊符号
        self._rename_video()
        QTimer.singleShot(10,self.create_btns)

    # 重命名，移除原始文件名中的 %?*" 等，避免后续报错
    def _rename_video(self):
        _del=r'[%?*"\|<>:]'
        for i,it in enumerate(self.queue_mp4):
            self.queue_mp4[i]=ensure_safe_media_file(it)
