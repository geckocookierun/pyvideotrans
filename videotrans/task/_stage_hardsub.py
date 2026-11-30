import json
from pathlib import Path

from videotrans.configure.config import params, settings, tr, logger
from videotrans.editor.strings import trf

VIDEO_SUFFIXES = {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.flv', '.m4v', '.ts', '.wmv', '.mpg', '.mpeg', '.3gp'}
FUSION_FILE = 'ocr_fusion.json'
DEFAULT_JUDGE_MODEL = '~anthropic/claude-opus-latest'


def fusion_file_for(source_sub: str) -> Path:
    return Path(source_sub).with_name(FUSION_FILE)


class HardsubMixin:
    """Cross-check the recognised text with the video's burned-in captions before translating.

    Speech recognition mishears names and sound-alike words; the hard subtitles of the video
    (when it has any) are usually written by a person. The OCR text and the speech text are
    arbitrated line by line by the same LLM channel that translates (see ``util.hardsub_fusion``).
    Any failure here is reported and skipped: the plain recognition result is then used as before.
    """

    def _fusion_channel(self):
        from videotrans.translator._constants import AI_TRANS_CHANNELS
        if int(self.cfg.translate_type) in AI_TRANS_CHANNELS:
            return int(self.cfg.translate_type)
        try:
            from videotrans.translator import LLM_CONCERT_DICT
            return int(LLM_CONCERT_DICT[settings.get('llm_ai_type', 1)]['id'])
        except Exception:
            return None

    def hardsub_check(self, force: bool = False) -> None:
        """``force``: the user ran the check as its own step, so the inline switches do not apply."""
        if self._exit():
            return
        if not force and (not params.get('ocr_hardsub_check', False) or not getattr(self, 'inline_hardsub', True)):
            return
        video = str(self.cfg.name or '')
        if getattr(self, 'is_audio_trans', False) or Path(video).suffix.lower() not in VIDEO_SUFFIXES \
                or not Path(video).is_file() or not self.source_srt_list:
            return
        from videotrans.util import hardsub_fusion as fusion, hardsub_ocr as ocr
        if not ocr.available():
            self.signal(text=tr('On-screen caption check skipped: it needs macOS with the Swift tools installed'))
            return
        channel = self._fusion_channel()
        if channel is None:
            self.signal(text=tr('On-screen caption check skipped: it needs an AI translation channel'))
            return
        try:
            self.signal(text=tr('Reading the burned-in captions of the video...'))
            language = self.cfg.detect_language if self.cfg.detect_language != 'auto' else ''
            segments = ocr.read_hardsub(
                video, language_code=language, cfg=self.cfg, should_stop=self._exit, refine=self._vision_refiner(language),
                progress=lambda done, total: self.signal(
                    text=f'{tr("Reading the burned-in captions of the video...")} {done}/{total}'),
                on_region=lambda region, how: self.signal(text=trf(
                    'Caption line ({}): {}% to {}% from the top of the picture',
                    tr(how), round(region[0] * 100), round((region[0] + region[1]) * 100))))
            if self._exit():
                return
            duration = max(int(c['end_time']) for c in self.source_srt_list)
            if not ocr.has_hardsub(segments, duration):
                self.signal(text=tr('No burned-in captions found; using the speech recognition text'))
                return
            result = self._fuse_with_llm(channel, segments, fusion)
            if result is None or self._exit():
                return
            self._apply_fusion(result, fusion)
        except Exception as e:
            logger.exception(f'on-screen caption check failed: {e}', exc_info=True)
            self.signal(text=f'{tr("On-screen caption check failed, using the speech recognition text")}: {e}')

    def _vision_refiner(self, language: str):
        """A vision model re-reads every caption from a picture (optional, OpenRouter)."""
        if not params.get('ocr_vision_ai', False):
            return None
        if not params.get('openrouter_key'):
            self.signal(text=tr('Vision AI reading skipped: it needs an OpenRouter API key'))
            return None
        from videotrans.util import hardsub_vlm as vlm
        from videotrans.util import project_glossary as pg
        model_name = (params.get('ocr_vision_ai_model') or vlm.DEFAULT_MODEL).strip()
        name = pg.get_active()
        terms = [t['source'] for t in pg.load_project(name)['terms'] if t.get('source')] if name else []

        def refine(segments, files, step):
            try:
                crops = vlm.crop_files(segments, files, step)
                self.signal(text=trf('Asking {} to read {} captions from the pictures...', model_name, len(crops)))
                readings = vlm.read_crops(
                    crops, vlm.openrouter_chat(model_name, params.get('openrouter_key')),
                    language=language, terms=terms, should_stop=self._exit,
                    progress=lambda done, total: self.signal(
                        text=trf('Vision AI read {}/{} captions', done, total)))
                changed = vlm.apply_readings(segments, readings)
                self.signal(text=trf('Vision AI corrected the text of {} captions', changed))
            except Exception as e:      # never fatal: the OCR reading stays
                logger.exception(f'vision AI reading failed: {e}', exc_info=True)
                self.signal(text=f'{tr("Vision AI reading failed, using the OCR text")}: {e}')
        return refine

    def _fuse_with_llm(self, channel, segments, fusion):
        from videotrans.translator._runner import get_model_transobj
        from videotrans.util import project_glossary as pg
        model = get_model_transobj(translate_type=channel, uuid=self.uuid)
        model.temperature = 0.0
        if getattr(model, 'ainame', '') == 'openrouter':
            model.extra_body = {"reasoning": {"enabled": False}}
        terms = []
        name = pg.get_active()
        if name:
            terms = [t['source'] for t in pg.load_project(name)['terms'] if t.get('source')]

        def ask(prompt):
            model.prompt = '{batch_input}'      # the fusion prompt is complete; _item_task only sends it
            return model._item_task(prompt)

        self.signal(text=tr('Comparing speech recognition with the on-screen captions...'))
        result = fusion.fuse(
            self.source_srt_list, segments, ask, terms=terms, should_stop=self._exit,
            progress=lambda done, total: self.signal(
                text=f'{tr("Comparing speech recognition with the on-screen captions...")} {done}/{total}'))
        self._second_opinion(result, fusion, terms)
        return result

    def _second_opinion(self, result, fusion, terms) -> None:
        """Lines the cheap model could not settle go to a stronger model (OpenRouter). Never fatal."""
        doubtful = (sum(1 for r in result.rows if r.status == 'uncertain' and r.segments)
                    + len(fusion.fragment_candidates(result)))
        if not doubtful or self._exit() or not params.get('ocr_judge', False):
            return
        if not params.get('openrouter_key'):
            self.signal(text=tr('Second opinion skipped: it needs an OpenRouter API key'))
            return
        model_name = (params.get('ocr_judge_model') or DEFAULT_JUDGE_MODEL).strip()
        try:
            from videotrans.configure.excepts import StopTask
            from videotrans.translator._constants import OPENROUTER_INDEX
            from videotrans.translator._runner import get_model_transobj
            model = get_model_transobj(translate_type=OPENROUTER_INDEX, uuid=self.uuid)
            model.model_name = model_name
            model.temperature = 0.0

            def ask(prompt):
                last = None
                # ask for step-by-step reasoning first; a model that rejects it is asked again without
                for effort in ('medium', None):
                    model.reasoning_effort = effort
                    model.extra_body = {}
                    model.prompt = '{batch_input}'
                    try:
                        return model._item_task(prompt)
                    except StopTask as e:
                        last = e
                raise last

            self.signal(text=trf('Asking {} for a second opinion on {} doubtful lines...', model_name, doubtful))
            settled = fusion.judge(
                result, ask, terms=terms, should_stop=self._exit,
                progress=lambda done, total: self.signal(
                    text=trf('Second opinion: {}/{} doubtful lines', done, total)))
            self.signal(text=trf('Second opinion settled {} of {} doubtful lines', settled, doubtful))
        except Exception as e:
            logger.exception(f'second opinion failed: {e}', exc_info=True)
            self.signal(text=f'{tr("Second opinion failed; the doubtful lines stay marked for you")}: {e}')

    def _apply_fusion(self, result, fusion) -> None:
        from videotrans.util._srt_parse import srt_str_to_listdict
        from videotrans.util._srt_parse import ms_to_time_string
        blocks = [f"{n}\n{ms_to_time_string(ms=c['start'])} --> {ms_to_time_string(ms=c['end'])}\n{c['text']}"
                  for n, c in enumerate(result.cues, 1)]
        merged = srt_str_to_listdict('\n\n'.join(blocks))
        if len(merged) != len(result.cues):
            raise RuntimeError('the fused captions could not be written back')
        self.source_srt_list = merged
        self._save_srt_target(merged, self.cfg.source_sub)
        fusion_file_for(self.cfg.source_sub).write_text(
            json.dumps({'stats': result.stats, 'rows': fusion.report(result)}, ensure_ascii=False, indent=1),
            encoding='utf-8')
        s = result.stats
        self.signal(text=trf('On-screen caption check done: {} corrected, {} added, {} retimed, {} to review',
                             s['changed'], s['inserted'], s['retimed'], s['uncertain']))
