"""Single editor steps: recognise, check against the burned-in captions, translate, voice-over, export.

The old "Start" ran everything in one go and paused for review. In the editor every module has its
own run button instead: a step reads what the previous steps left on disk (the SRT files next to the
video, the cache folder), does its one job and the result appears on the timeline.

``run_step`` is plain synchronous code (testable); ``StageJob`` runs it on a thread.
"""
import shutil
import time
from pathlib import Path
from typing import Callable, Dict, Optional

from PySide6.QtCore import QThread, Signal

from videotrans.configure.config import app_cfg, logger, tr
from videotrans.configure.excepts import VideoTransError
from videotrans.task.taskcfg import InputFile, TaskCfgVTT
from videotrans.util.help_misc import vail_file

STEPS = ('recognize', 'ocr', 'translate', 'voice', 'separate', 'export')
VOICE_CLEAN = 'voice_clean.wav'      # the voice-over alone, before any music / original sound is mixed in
EXPORT_MIX = 'export_mix.m4a'        # the mixed sound of the last export
MIX_WAV = 'export_layers.wav'        # every track of the timeline added up, before it is encoded
MIX_RATE = '48000'
ALIGNED_PICTURE = 'novoice_aligned.mp4'   # the slowed picture that goes with the voice-over (kept next to the results)

RESOLUTIONS = {'source': 0, '2160p': 2160, '1440p': 1440, '1080p': 1080, '720p': 720, '480p': 480}
QUALITY_CRF = {'recommended': None, 'high': 18, 'small': 28}
FRAME_RATES = (0, 24, 25, 30, 50, 60)


class Cancelled(Exception):
    """The user stopped the step."""


# --------------------------------------------------------------------------- helpers
def build_task(cfg: dict, file, *, skip_novoice: bool = True, inline_hardsub: bool = False):
    """A ``TransCreate`` for one video that never wipes existing files."""
    from videotrans.task.trans_create import TransCreate
    app_cfg.rm_uuid(file['uuid'])
    cfg = dict(cfg)
    cfg['clear_cache'] = False
    cfg['only_out_mp4'] = False
    trk = TransCreate(cfg=TaskCfgVTT(**cfg | file))
    trk.skip_novoice = skip_novoice
    trk.inline_hardsub = inline_hardsub
    trk.do_diarize = True
    return trk


def retire(path: str, tag: str) -> Optional[str]:
    """Keep a copy of a result that is about to be recreated; returns the copy's path."""
    p = Path(path or '')
    if not p.is_file():
        return None
    copy = p.with_name(f'{p.name}.{tag}-{time.strftime("%Y%m%d-%H%M%S")}')
    shutil.copy2(p, copy)
    p.unlink()
    return copy.as_posix()


def ensure_novoice(trk, fresh: bool = False) -> None:
    """The silent video, made here and now (the normal pipeline makes it in the background)."""
    cache = Path(trk.cfg.cache_folder)
    nv = Path(trk.cfg.novoice_mp4)
    if fresh:
        for p in (nv, cache / 'novoice_before_cover.mp4', cache / 'cover_hardsub_meta.json'):
            p.unlink(missing_ok=True)
    if not vail_file(nv.as_posix()):
        trk.signal(text=tr('Preparing the picture track...'))
        if not trk.video_info:
            from videotrans.util.help_ffmpeg import get_video_info
            trk.video_info = get_video_info(trk.cfg.name)
            trk.video_time = trk.video_info['time']
            trk.is_copy_video = trk.video_info.get('video_codec_name') == 'h264' and trk.video_info.get('color') == 'yuv420p'
        trk._split_novoice_byraw()
    if not vail_file(nv.as_posix()):
        raise VideoTransError(tr('The silent video could not be created'))
    app_cfg.queue_novice[trk.uuid] = 'end'


def _check(trk) -> None:
    if trk._exit():
        raise Cancelled()


def voice_file(trk) -> str:
    return Path(trk.cfg.cache_folder, VOICE_CLEAN).as_posix()


def level_voice(src: str, dst: str) -> str:
    """Bring the voice-over up to film-dialogue loudness so it is not drowned by the original sound.

    Two-pass is unnecessary: one ``loudnorm`` pass is enough for TTS. If it fails, a fixed +6 dB
    boost is used instead. The mixer can still raise or lower the result afterwards."""
    from videotrans.util.help_ffmpeg import runffmpeg
    tmp = Path(dst).with_suffix('.lvl.wav').as_posix()
    Path(tmp).unlink(missing_ok=True)
    try:
        runffmpeg(['-y', '-i', src, '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11',
                   '-ar', MIX_RATE, '-ac', '2', '-c:a', 'pcm_s16le', tmp], force_cpu=True)
    except Exception as e:  # noqa
        logger.warning(f'loudnorm failed, using a fixed boost: {e}')
        Path(tmp).unlink(missing_ok=True)
    if not vail_file(tmp):
        runffmpeg(['-y', '-i', src, '-af', 'volume=2.0',
                   '-ar', MIX_RATE, '-ac', '2', '-c:a', 'pcm_s16le', tmp], force_cpu=True)
    if not vail_file(tmp):
        if Path(src).resolve() != Path(dst).resolve():
            shutil.copy2(src, dst)
        return dst
    if Path(tmp).resolve() != Path(dst).resolve():
        Path(dst).unlink(missing_ok=True)
        shutil.move(tmp, dst)
    return dst


def _clear_stems(trk) -> None:
    """Remove cached and delivered stems so a new separation actually runs."""
    for p in (getattr(trk.cfg, 'vocal', None), getattr(trk.cfg, 'instrument', None),
              Path(trk.cfg.target_dir, 'vocal.wav'), Path(trk.cfg.target_dir, 'instrument.wav')):
        if p:
            Path(p).unlink(missing_ok=True)


# --------------------------------------------------------------------------- steps
def _recognize(trk, opts: dict) -> str:
    trk.inline_hardsub = bool(opts.get('inline_ocr'))
    if opts.get('redo', True):
        retire(trk.cfg.source_sub, 'before-rerun')
        from videotrans.task._stage_hardsub import fusion_file_for
        fusion_file_for(trk.cfg.source_sub).unlink(missing_ok=True)
    trk.prepare()
    _check(trk)
    trk.recogn()
    _check(trk)
    trk.diariz()
    return trk.cfg.source_sub


def _ocr(trk, opts: dict) -> str:
    from videotrans.util.help_srt import get_subtitle_from_srt
    if not vail_file(trk.cfg.source_sub):
        raise VideoTransError(tr('Recognise the speech first: there are no original captions yet'))
    trk.source_srt_list = get_subtitle_from_srt(trk.cfg.source_sub, is_file=True)
    trk.hardsub_check(force=True)
    return trk.cfg.source_sub


def _translate(trk, opts: dict) -> str:
    if not trk.should_trans:
        raise VideoTransError(tr('Choose a target language that differs from the original one'))
    if not vail_file(trk.cfg.source_sub):
        raise VideoTransError(tr('Recognise the speech first: there are no original captions yet'))
    retire(trk.cfg.target_sub, 'before-rerun')
    trk.trans()
    return trk.cfg.target_sub


def _voice(trk, opts: dict) -> str:
    if not trk.should_dubbing:
        raise VideoTransError(tr('Choose a target language and a voice first'))
    if not vail_file(trk.cfg.target_sub):
        raise VideoTransError(tr('Translate first: there are no translated captions to speak'))
    trk.prepare()
    _check(trk)
    if trk.cfg.video_autorate:
        ensure_novoice(trk, fresh=True)       # slowing the picture starts from the untouched silent video
    _check(trk)
    trk.dubbing()
    _check(trk)
    trk.align()
    _check(trk)
    if not vail_file(trk.cfg.target_wav):
        raise VideoTransError(tr('The voice-over could not be created'))
    clean = voice_file(trk)
    shutil.copy2(trk.cfg.target_wav, clean)
    # TTS at unity is usually quieter than film dialogue; level it so 100% on the mixer sounds right
    # next to the original sound (the original is not muted — CapCut-style, both keep playing)
    level_voice(clean, clean)
    shutil.copy2(clean, trk.cfg.target_wav)
    if trk.cfg.video_autorate and vail_file(trk.cfg.novoice_mp4):
        # the cache folder does not survive a restart, the slowed picture must
        shutil.copy2(trk.cfg.novoice_mp4, Path(trk.cfg.target_dir, ALIGNED_PICTURE))
    from videotrans.util.help_ffmpeg import runffmpeg
    Path(trk.cfg.target_wav_output).parent.mkdir(parents=True, exist_ok=True)
    runffmpeg(['-y', '-i', clean, '-b:a', '128k', '-c:a', 'aac', trk.cfg.target_wav_output])
    return trk.cfg.target_wav_output


def _separate(trk, opts: dict) -> str:
    """Split the sound of the video into vocals and music (vocal.wav / instrument.wav next to the results)."""
    trk.cfg.is_separate = True
    if opts.get('redo', True):
        _clear_stems(trk)                       # old spleeter stems must not block a cleaner UVR pass
    trk.prepare()
    _check(trk)
    vocal = Path(trk.cfg.target_dir, 'vocal.wav')
    music = Path(trk.cfg.target_dir, 'instrument.wav')
    if not (vail_file(vocal.as_posix()) and vail_file(music.as_posix())):
        raise VideoTransError(tr('The vocals and the music could not be separated'))
    return music.as_posix()


def layer_files(trk, layers: list, opts: dict) -> list:
    """``[{kind, volume}]`` from the timeline -> ``[(wav, volume, loop)]`` ready to be added up.

    The voice-over is not in the list: it is already a file at its own volume (``cfg.target_wav``)."""
    from videotrans.util.help_ffmpeg import runffmpeg
    cache = Path(trk.cfg.cache_folder)
    out = []
    for item in layers:
        kind, volume = item['kind'], float(item.get('volume', 1.0))
        path, loop = '', False
        if kind in ('video', 'orig'):
            if trk.video_info.get('streams_audio', 0) < 1:
                continue
            path = (cache / 'video_sound.wav').as_posix()
            if not vail_file(path):
                runffmpeg(['-y', '-i', trk.cfg.name, '-vn', '-ar', MIX_RATE, '-c:a', 'pcm_s16le', path],
                          force_cpu=True)
        elif kind == 'vocal':
            path = Path(trk.cfg.target_dir, 'vocal.wav').as_posix()
        elif kind == 'music':
            path = Path(trk.cfg.target_dir, 'instrument.wav').as_posix()
        elif kind == 'bgm':
            path = str(opts.get('bgm_path') or '')
            loop = bool(opts.get('bgm_loop'))
        if vail_file(path):
            out.append((path, volume, loop))
        else:
            logger.warning(f'sound layer {kind} skipped, the file is missing: {path}')
    return out


def _channels(path: str) -> int:
    from videotrans.util.help_ffmpeg import _run_ffprobe_internal
    try:
        return int(_run_ffprobe_internal(['-v', 'error', '-select_streams', 'a:0', '-show_entries',
                                          'stream=channels', '-of', 'csv=p=0', path]).split()[0])
    except Exception:  # noqa
        return 2


def mix_layers(files: list, out: str, duration_ms: int) -> str:
    """Add the sounds up, each at its own volume and nothing else: no ducking, no normalising.

    The result is exactly as long as the picture. Only a limiter stands in the way of clipping."""
    from videotrans.util.help_ffmpeg import runffmpeg
    cmd = ['-y', '-f', 'lavfi', '-t', f'{max(duration_ms, 100) / 1000.0:.3f}', '-i',
           f'anullsrc=r={MIX_RATE}:cl=stereo']
    chains = []
    for i, (path, volume, loop) in enumerate(files, start=1):
        if loop:
            cmd += ['-stream_loop', '-1']
        cmd += ['-i', path]
        # a mono sound is copied to both sides: the default up-mix would make it 3 dB quieter than the original
        to_stereo = 'pan=stereo|c0=c0|c1=c0' if _channels(path) == 1 else 'aformat=channel_layouts=stereo'
        chains.append(f'[{i}:a]aresample={MIX_RATE},{to_stereo},aformat=sample_fmts=fltp,volume={volume:.4f}[a{i}]')
    labels = ''.join(f'[a{i}]' for i in range(1, len(files) + 1))
    graph = ';'.join(chains + [f'[0:a]{labels}amix=inputs={len(files) + 1}:duration=first:normalize=0:'
                               f'dropout_transition=0,alimiter=limit=0.95:level=0[aout]']) if files else '[0:a]anull[aout]'
    cmd += ['-filter_complex', graph, '-map', '[aout]', '-ar', MIX_RATE, '-ac', '2', '-c:a', 'pcm_s16le', out]
    runffmpeg(cmd, force_cpu=True)
    if not vail_file(out):
        raise VideoTransError(tr('The sound could not be mixed'))
    return out


def prepare_sound(trk, opts: dict, has_voice: bool) -> None:
    """Make ``trk`` carry the sound of the timeline into the final video.

    No track list (``opts['layers']``) = the old behaviour. Otherwise the original sound is left
    untouched when nothing was changed, so the picture keeps exactly the soundtrack it came with."""
    layers = opts.get('layers')
    if layers is None:
        return
    # the mix below replaces what the pipeline would add on its own
    trk.cfg.keep_original_audio = False
    trk.cfg.embed_bgm = False
    trk.cfg.background_music = ''
    others = [x for x in layers if x['kind'] != 'voice']
    untouched = len(others) == 1 and others[0]['kind'] in ('video', 'orig') and abs(others[0]['volume'] - 1.0) < 0.005
    if not others and has_voice:
        return                                    # the voice-over alone
    if untouched and not has_voice:
        trk.should_dubbing = False                # the soundtrack of the video as it is
        return
    from videotrans.util.help_ffmpeg import get_audio_time
    files = layer_files(trk, others, opts)
    duration = int(trk.video_time)
    if has_voice and vail_file(trk.cfg.target_wav):
        files.insert(0, (trk.cfg.target_wav, 1.0, False))
        duration = max(duration, int(get_audio_time(trk.cfg.target_wav)))     # a slowed picture is longer
    out = Path(trk.cfg.cache_folder, MIX_WAV).as_posix()
    mix_layers(files, out, duration)
    trk.cfg.target_wav = out
    trk.should_dubbing = True


def _transcode(src: str, dst: str, opts: dict, trk) -> str:
    """Resolution / frame rate / quality / container of the finished video (nothing to do = a move)."""
    from videotrans.util.help_ffmpeg import runffmpeg
    height = RESOLUTIONS.get(opts.get('resolution', 'source'), 0)
    fps = int(opts.get('fps') or 0)
    crf = QUALITY_CRF.get(opts.get('quality', 'recommended'))
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    if not (height or fps or crf) and Path(src).suffix.lower() == Path(dst).suffix.lower():
        if Path(src).resolve() != Path(dst).resolve():
            shutil.move(src, dst)
        return dst
    cmd = ['-y', '-i', src, '-map', '0', '-c', 'copy']
    if height or fps or crf:
        cmd += ['-c:v', 'libx264', '-crf', str(crf or 20), '-preset', 'medium', '-pix_fmt', 'yuv420p']
        if height:
            cmd += ['-vf', f'scale=-2:min(ih\\,{height})']
        if fps:
            cmd += ['-r', str(fps)]
    cmd += ['-movflags', '+faststart', dst]
    runffmpeg(cmd, force_cpu=True)
    if not vail_file(dst):
        raise VideoTransError(tr('The final video could not be written'))
    if Path(src).resolve() != Path(dst).resolve():
        Path(src).unlink(missing_ok=True)       # the plain assembly result is not a deliverable
    return dst


def _export(trk, opts: dict) -> str:
    from videotrans.util.help_ffmpeg import runffmpeg
    cache = Path(trk.cfg.cache_folder)

    trk.prepare()
    _check(trk)

    clean = voice_file(trk)
    want_voice = bool(opts.get('voice', True))
    if want_voice and not vail_file(clean) and vail_file(trk.cfg.target_wav_output):
        runffmpeg(['-y', '-i', trk.cfg.target_wav_output, '-ar', '48000', '-ac', '2', '-c:a', 'pcm_s16le', clean])
    if want_voice and vail_file(clean):
        volume = float(opts.get('voice_volume') or 1.0)
        if abs(volume - 1.0) > 0.01:
            runffmpeg(['-y', '-i', clean, '-af', f'volume={volume}', '-ar', '48000', '-ac', '2',
                       '-c:a', 'pcm_s16le', trk.cfg.target_wav], force_cpu=True)
        else:
            shutil.copy2(clean, trk.cfg.target_wav)
        trk.should_dubbing = True
    else:
        if want_voice and trk.should_dubbing:
            raise VideoTransError(tr('There is no voice-over yet: run "Generate voice-over" first, or mute the voice track'))
        trk.should_dubbing = False
    prepare_sound(trk, opts, bool(trk.should_dubbing))
    # the mixed sound goes to its own file, the voice-over file shown on the timeline stays as it is
    trk.cfg.target_wav_output = (cache / EXPORT_MIX).as_posix()

    aligned = Path(trk.cfg.target_dir, ALIGNED_PICTURE)
    if trk.should_dubbing and trk.cfg.video_autorate and aligned.is_file() and not vail_file(trk.cfg.novoice_mp4):
        shutil.copy2(aligned, trk.cfg.novoice_mp4)
    ensure_novoice(trk, fresh=False)
    _check(trk)
    trk.should_hebing = True
    trk.assembling()
    _check(trk)
    video = trk.cfg.targetdir_mp4
    if not video or not Path(video).is_file():
        raise VideoTransError(tr('The final video was not created'))

    overlays = opts.get('overlays') or []
    if overlays:
        from videotrans.configure.config import TEMP_DIR
        from videotrans.editor.player import overlay_from_dict
        from videotrans.editor.media_probe import probe
        from videotrans.util.quick_text import render_video
        trk.signal(text=tr('Adding the text overlays to the final video...'))
        info = probe(video) or {}
        items = [overlay_from_dict(d) for d in overlays]
        burned = render_video(video, items, int(info.get('width') or 1920), int(info.get('height') or 1080),
                              cache.as_posix(), TEMP_DIR)
        shutil.move(burned, video)
        _check(trk)

    out_dir = Path(opts.get('out_dir') or trk.cfg.target_dir)
    name = (opts.get('name') or trk.cfg.noextname).strip() or trk.cfg.noextname
    ext = '.' + (opts.get('format') or 'mp4').lstrip('.')
    result = ''
    if opts.get('export_video', True):
        trk.signal(text=tr('Writing the final video...'))
        result = _transcode(video, (out_dir / f'{name}{ext}').as_posix(), opts, trk)
    audio_fmt = opts.get('audio_format') or ''
    if audio_fmt and vail_file((cache / EXPORT_MIX).as_posix()):
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f'{name}.{audio_fmt}'
        codec = {'m4a': ['-c:a', 'copy'], 'mp3': ['-c:a', 'libmp3lame', '-b:a', '192k'],
                 'wav': ['-c:a', 'pcm_s16le']}.get(audio_fmt, ['-c:a', 'copy'])
        runffmpeg(['-y', '-i', (cache / EXPORT_MIX).as_posix(), '-vn'] + codec + [target.as_posix()], force_cpu=True)
        result = result or target.as_posix()
    for key, code in (('srt_source', trk.cfg.source_sub), ('srt_target', trk.cfg.target_sub)):
        if opts.get(key) and vail_file(code):
            out_dir.mkdir(parents=True, exist_ok=True)
            suffix = trk.cfg.source_language_code if key == 'srt_source' else trk.cfg.target_language_code
            shutil.copy2(code, out_dir / f'{name}.{suffix}.srt')
    return result


_RUNNERS: Dict[str, Callable] = {
    'recognize': _recognize,
    'ocr': _ocr,
    'translate': _translate,
    'voice': _voice,
    'separate': _separate,
    'export': _export,
}


def run_step(kind: str, cfg: dict, file, opts: Optional[dict] = None) -> str:
    """Run one step to completion; returns the main file it produced. Raises on failure."""
    if kind not in _RUNNERS:
        raise ValueError(kind)
    opts = dict(opts or {})
    cfg = dict(cfg)
    if kind == 'export':
        cfg['subtitle_type'] = int(opts.get('subtitle_type', cfg.get('subtitle_type', 0)))
        if opts.get('layers') is not None:
            cfg.update(keep_original_audio=False, embed_bgm=False, is_separate=False, background_music='')
        else:
            cfg['keep_original_audio'] = bool(opts.get('keep_original', cfg.get('keep_original_audio', False)))
            if opts.get('original_volume') is not None:
                cfg['original_audio_volume'] = float(opts['original_volume'])
            if opts.get('bgm_volume') is not None:
                cfg['backaudio_volume'] = float(opts['bgm_volume'])
            if not opts.get('bgm', True):
                cfg['background_music'] = ''
    trk = build_task(cfg, file, skip_novoice=True)
    try:
        return _RUNNERS[kind](trk, opts)
    finally:
        trk.hasend = True            # stops the progress ticker of the task
        app_cfg.rm_uuid(file['uuid'])


class StageJob(QThread):
    """``run_step`` on a thread. ``finishedStep(kind, ok, message, output)``."""
    finishedStep = Signal(str, bool, str, str)

    def __init__(self, kind: str, cfg: dict, file, opts: Optional[dict] = None, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.cfg = cfg
        self.file = file
        self.opts = opts or {}
        self.uuid = file['uuid']

    def stop(self):
        app_cfg.stoped_uuid_set.add(self.uuid)

    def run(self):
        try:
            out = run_step(self.kind, self.cfg, self.file, self.opts)
            self.finishedStep.emit(self.kind, True, '', out or '')
        except Cancelled:
            self.finishedStep.emit(self.kind, False, tr('Stopped'), '')
        except BaseException as e:  # noqa
            from videotrans.configure.excepts import get_msg_from_except
            if self.uuid in app_cfg.stoped_uuid_set:
                self.finishedStep.emit(self.kind, False, tr('Stopped'), '')
                return
            logger.exception(f'step {self.kind} failed: {e}', exc_info=True)
            self.finishedStep.emit(self.kind, False, get_msg_from_except(e), '')
        finally:
            app_cfg.rm_uuid(self.uuid)
