from videotrans.winform import get_win


class BindSignalsMixin:

    def _bind_signal(self):
        self.callback('Bind signal...')
        from PySide6.QtCore import QTimer
        from PySide6.QtCore import Qt
        from videotrans.mainwin._actions import WinAction
        from videotrans.configure.signal_hub import SignalHub
        from videotrans.configure.config import settings, params
        from videotrans.util.help_misc import open_url, show_glossary_editor

        self.win_action = WinAction(self)
        self.restart_btn.clicked.connect(self.restart_app)
        self.addbackbtn.clicked.connect(self.win_action.get_background)
        if hasattr(self, 'logobtn'):
            self.logobtn.clicked.connect(self.win_action.get_logo)
        self.voice_autorate.toggled.connect(self.win_action.check_voice_autorate)
        self.video_autorate.toggled.connect(self.win_action.check_video_autorate)
        self.enable_cuda.toggled.connect(self.win_action.check_cuda)
        self.tts_type.currentIndexChanged.connect(self.win_action.tts_type_change)

        self.translate_type.currentIndexChanged.connect(self.win_action.set_translate_type)
        self.subtitle_type.currentIndexChanged.connect(self.win_action.set_subtitle_type)
        self.voice_role.currentTextChanged.connect(self.win_action.show_listen_btn)
        self.target_language.currentTextChanged.connect(self.win_action.set_voice_role)

        self.proxy.textChanged.connect(self.win_action.change_proxy)

        # the editor controller wraps check_start (save captions, queue the open video) when present
        if getattr(self, 'editor', None) is None:
            self.startbtn.clicked.connect(self.win_action.check_start)
        self.retrybtn.clicked.connect(self.win_action.retry)
        self.btn_save_dir.clicked.connect(self.win_action.get_save_dir)
        self.set_adv_status.clicked.connect(self.win_action.toggle_adv)
        if getattr(self, 'editor', None) is None:
            self.btn_get_video.clicked.connect(self.win_action.get_mp4)
        else:
            # the editor runs the same picker and then mirrors the result into its media pool
            self.btn_get_video.clicked.connect(self.editor.import_clicked)
        self.listen_btn.clicked.connect(self.win_action.listen_voice_fun)
        self.recogn_type.currentIndexChanged.connect(self.win_action.recogn_type_change)
        self.model_name.currentIndexChanged.connect(self.win_action.model_type_change)

        self.label.clicked.connect(lambda: open_url(url='https://pyvideotrans.com/proxy'))
        self.glossary.clicked.connect(lambda: show_glossary_editor(self))
        from videotrans.component.project_dialog import open_project_dialog, refresh_project_button
        self.project_btn.clicked.connect(lambda: open_project_dialog(self))
        refresh_project_button(self)
        if getattr(self, 'editor', None) is not None:
            self.editor.bind()
        self.action_biaozhun.triggered.connect(self.win_action.set_biaozhun)
        self.action_tiquzimu.triggered.connect(self.win_action.set_tiquzimu)
        self.set_ass.clicked.connect(lambda: get_win('set_ass'))
        if hasattr(self, 'cover_hardsub_pos_btn'):
            from videotrans.component.cover_hardsub_pos import open_cover_hardsub_dialog
            self.cover_hardsub_pos_btn.clicked.connect(lambda: open_cover_hardsub_dialog(self))
            self.cover_source_hardsub.toggled.connect(
                lambda on: open_cover_hardsub_dialog(self) if on else None
            )
        self.import_subtitle.clicked.connect(lambda: self.win_action.import_srtfile('spoken'))
        self.import_subtitle_target.clicked.connect(lambda: self.win_action.import_srtfile('target'))


        self.aisendsrt.toggled.connect(self.checkbox_state_changed)
        self.rightbottom.clicked.connect(lambda : get_win('info'))
        self.statusLabel.clicked.connect(lambda: open_url('https://pyvideotrans.com'))

        def _setcursor():
            self.callback('set cursor...')
            self.startbtn.setCursor(Qt.PointingHandCursor)
            self.btn_get_video.setCursor(Qt.PointingHandCursor)
            self.btn_save_dir.setCursor(Qt.PointingHandCursor)
            self.listen_btn.setCursor(Qt.PointingHandCursor)
            self.statusLabel.setCursor(Qt.PointingHandCursor)
            self.rightbottom.setCursor(Qt.PointingHandCursor)
            self.restart_btn.setCursor(Qt.PointingHandCursor)

            SignalHub.instance().new_message.connect(self.win_action.update_data)
            # Advanced expanded by default (still toggle-able via More settings)
            self.win_action.set_adv_visible(True)
            settings['show_more_settings'] = True
            settings.save()

            self.win_action.tts_type_change(self.tts_type.currentIndex())
            _role = params.get('voice_role') or 'No'
            if _role in self.current_rolelist:
                self.voice_role.setCurrentText(_role)
            self.callback('end')
        QTimer.singleShot(10,_setcursor)