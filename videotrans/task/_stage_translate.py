import copy
import shutil
import time
from pathlib import Path

from videotrans.configure.config import tr, logger
from videotrans.translator import run as run_trans
from videotrans.util.help_misc import vail_file
from videotrans.util.help_srt import get_subtitle_from_srt, delete_punc


class TranslateMixin:

    def _update_project_glossary(self, rawsrt) -> None:
        """Learn this episode's names/terms into the active project before translating.

        Failure here must never block the translation itself.
        """
        try:
            from videotrans.util import project_glossary as pg
            name = pg.get_active()
            if not name:
                return
            self.signal(text=tr('Project glossary: collecting terms from this episode...'))
            added = pg.extract_for_episode(
                name=name,
                episode=self.cfg.noextname,
                text_list=rawsrt,
                translate_type=self.cfg.translate_type,
                target_language=self.cfg.target_language or self.cfg.target_language_code,
                uuid=self.uuid,
            )
            if added:
                self.signal(text=tr('Project glossary: {} new terms added to "{}"', added, name))
        except Exception as e:
            logger.exception(f'project glossary extraction failed: {e}', exc_info=True)
            self.signal(text=f'{tr("Project glossary extraction failed, translating without new terms")}: {e}')

    def trans(self) -> None:
        _st=time.time()
        if self._exit() or not self.should_trans: return

        self.precent += 3
        self.signal(text=tr('starttrans'))

        requested_mode = getattr(self.cfg, 'narration_mode', None)
        reuse_target = vail_file(self.cfg.target_sub)
        if reuse_target:
            from videotrans.translator._language_guard import incomplete_lines, translation_failure
            existing = get_subtitle_from_srt(self.cfg.target_sub, is_file=True)
            texts = [item['text'] for item in existing]
            if incomplete_lines(texts, self.cfg.source_language_code, self.cfg.target_language_code):
                if requested_mode == 'third':
                    logger.warning('Rebuilding invalid narration subtitles using scene cache')
                    reuse_target = False
                else:
                    raise translation_failure(
                        texts, self.cfg.source_language_code, self.cfg.target_language_code)
        if reuse_target:
            self.signal(
                text=Path(self.cfg.target_sub).read_text(encoding="utf-8", errors="ignore"),
                type='replace_subtitle'
            )
            return

        rawsrt = get_subtitle_from_srt(self.cfg.source_sub, is_file=True)
        self._update_project_glossary(rawsrt)
        self.signal(text=tr('kaishitiquhefanyi'))

        use_scene_narration = requested_mode == 'third'
        if use_scene_narration:
            from videotrans.translator._narration import run_third_person_narration
            self.signal(text=tr('Third-person narration rewriting...'))
            target_srt = run_third_person_narration(
                text_list=copy.deepcopy(rawsrt),
                translate_type=self.cfg.translate_type,
                source_code=self.cfg.source_language_code,
                target_code=self.cfg.target_language_code,
                voice_role=getattr(self.cfg, 'voice_role', '') or '',
                voice_rate=getattr(self.cfg, 'voice_rate', '+0%') or '+0%',
                cache_folder=getattr(self.cfg, 'cache_folder', '') or '',
                uuid=self.uuid,
            )
        else:
            target_srt = run_trans(
                translate_type=self.cfg.translate_type,
                text_list=copy.deepcopy(rawsrt),
                uuid=self.uuid,
                source_code=self.cfg.source_language_code,
                target_code=self.cfg.target_language_code,
                is_cuda=self.cfg.is_cuda
            )
        if self._exit():  return

        # Narration rebuilds timestamps; basic translation keeps source cue timing.
        if not use_scene_narration:
            target_srt = self.check_target_sub(rawsrt, target_srt)
        from videotrans.translator._language_guard import translation_failure
        failure = translation_failure(
            [item.get('text', '') for item in target_srt],
            self.cfg.source_language_code, self.cfg.target_language_code)
        if failure:
            raise failure
        # 删除原字幕标点
        if self.cfg.fix_punc==2:
            for it in rawsrt:
                it['text']=delete_punc(it['text'])
            self._save_srt_target(rawsrt, self.cfg.source_sub)
        # 无需配音或提取模式，在此移除标点
        if self.cfg.app_mode=='tiqu' or not self.should_dubbing:
            for it in target_srt:
                it['text']=it['text'].strip('...').strip('…').strip()
                if self.cfg.fix_punc==2:
                    it['text']=delete_punc(it['text'])


        if self.cfg.app_mode=='tiqu':
            shutil.copy2(self.cfg.source_sub, f"{self.cfg.target_dir}/{self.cfg.noextname}-{self.cfg.source_language_code}.srt")
            # Bilingual merge assumes 1:1 lines; skip when scene narration changed cue count.
            if (not use_scene_narration) and self.cfg.output_srt > 0 and self.cfg.source_language_code != self.cfg.target_language_code:
                _source_srt_len = len(rawsrt)
                for i, it in enumerate(target_srt):
                    if i < _source_srt_len and self.cfg.output_srt == 1:
                        it['text'] = ("\n".join([rawsrt[i]['text'].strip(), it['text'].strip()])).strip()
                    elif i < _source_srt_len and self.cfg.output_srt == 2:
                        it['text'] = ("\n".join([it['text'].strip(), rawsrt[i]['text'].strip()])).strip()

        self._save_srt_target(target_srt, self.cfg.target_sub)

        if self.cfg.app_mode == 'tiqu':
            _output_file = f"{self.cfg.target_dir}/{self.cfg.noextname}.srt"
            if self.cfg.copysrt_rawvideo:
                p = Path(self.cfg.name)
                _output_file = f'{p.parent.as_posix()}/{p.stem}.srt'
            if not Path(_output_file).exists():
                shutil.copy2(self.cfg.target_sub, _output_file)

        self.signal(text=tr('endtrans'))
        logger.debug(f'[字幕翻译阶段结束耗时]:{time.time()-_st}s')
