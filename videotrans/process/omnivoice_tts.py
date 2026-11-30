# 语音合成，新进程执行
# 返回元组
# 失败：第一个值为False，则为失败，第二个值存储失败原因
# 成功，第一个值存在需要的返回值，不需要时返回True，第二个值为None
import time
from pathlib import Path
import traceback, json, os
from typing import Tuple, Union
import numpy as np

from videotrans.configure.config import logger, ROOT_DIR, REDUBB_QUEUE_FILE, REDUBB_STATUS_FILE
from videotrans.util.help_misc import wav_has_audio
from ._utils import _write_log, convert_to_wav


def waveform_samples(wav):
    """OmniVoice returns a list of waveforms. Silence trimming can leave none."""
    if not wav:
        return None
    samples = np.asarray(wav[0])
    if samples.size == 0 or samples.shape[-1] == 0:
        return None
    return samples


def _resolve_device(name):
    """Pick a real device. 'auto' on this Mac otherwise stays on CPU."""
    name = (name or 'auto').strip()
    if name != 'auto':
        return name
    try:
        import torch
        if torch.cuda.is_available():
            return 'cuda'
        mps = getattr(torch.backends, 'mps', None)
        if mps is not None and mps.is_available():
            return 'mps'
    except Exception:
        pass
    return 'cpu'


def _voice_prompt(model, cache, wavfile, ref_text):
    """Encode a reference clip once. Later lines with the same clip reuse it."""
    if not wavfile:
        return None
    key = (wavfile, ref_text or '')
    prompt = cache.get(key)
    if prompt is None:
        prompt = model.create_voice_clone_prompt(
            ref_audio=wavfile,
            ref_text=ref_text or None,
        )
        cache[key] = prompt
        logger.debug(f'OmniVoice cached voice prompt for {wavfile}')
    return prompt


def omnivoice_fun(
        queue_tts_file=None,  # 配音数据存在 json文件下，根据文件路径获取
        logs_file=None,
        speed=1.0,
        is_redubb=False,  # 是否处于单视频校对配音流程
        language=None,
        **kw
) -> Tuple[bool, Union[str, None]]:
    from videotrans.util.help_role import get_f5tts_role
    from videotrans.util.help_misc import vail_file
    from omnivoice import OmniVoice
    import soundfile as sf

    device = _resolve_device(kw.get('device_name', 'auto'))
    model = OmniVoice.from_pretrained(
        f'{ROOT_DIR}/models/models--k2-fsa--OmniVoice',
        device_map=device,
        dtype='auto'
    )
    logger.debug(f'OmniVoice-TTS本地内置渠道，running on {model.device}')
    voice_cache = {}
    try:
        if is_redubb:
            queue_tts_file = REDUBB_QUEUE_FILE
        while 1:
            if is_redubb and Path(REDUBB_STATUS_FILE).exists():
                return True, None
            queue_tts = json.loads(Path(queue_tts_file).read_text(encoding='utf-8'))
            _len = len(queue_tts)
            ok, err = 0, 0
            last_error = ''
            roledict = get_f5tts_role()
            for i, it in enumerate(queue_tts):
                if is_redubb and Path(REDUBB_STATUS_FILE).exists():
                    return True, None
                output_filename = it.get('filename', '') + "-24k.wav"
                if wav_has_audio(it.get('filename', '')):
                    ok += 1
                    continue
                text = it.get('text')
                if not text:
                    err += 1
                    last_error = "No text for dubbing"
                    continue
                role = it.get('role')
                _write_log(logs_file, json.dumps({"type": "logs", "text": f'OmniVoice-TTS {i + 1}/{_len} {role}'}))
                wavfile,ref_text=None,None
                if role == 'clone':
                    wavfile = it.get('ref_wav')
                    ref_text = it.get('ref_text')
                elif role !='default':
                    # 使用 f5-tts文件夹内音频
                    wavfile = f'{ROOT_DIR}/f5-tts/{role}'
                    ref_text = roledict.get(role, {}).get('ref_text') if roledict else None

                if wavfile and not Path(wavfile).exists():
                    # 仍然不存在，无参考音频不可用
                    msg = f"No ref_audio: {role=},{wavfile=}"
                    _write_log(logs_file, json.dumps({"type": "logs", "text": msg}))
                    err += 1
                    last_error = msg
                    continue
                if not wavfile:
                    ref_text=None
                prompt = _voice_prompt(model, voice_cache, wavfile, ref_text)
                generate_args = dict(text=it['text'], voice_clone_prompt=prompt, speed=speed, language=language)
                samples = waveform_samples(model.generate(**generate_args))
                if samples is None:
                    # The default post-process drops a clip it decides is all silence.
                    msg = f'OmniVoice empty audio {i + 1}/{_len}, retry without silence trim: {text}'
                    logger.warning(msg)
                    _write_log(logs_file, json.dumps({"type": "logs", "text": msg}))
                    samples = waveform_samples(model.generate(**generate_args, postprocess_output=False))
                if samples is None:
                    msg = f'OmniVoice empty audio at {i + 1}/{_len}: {text}'
                    logger.error(msg)
                    _write_log(logs_file, json.dumps({"type": "logs", "text": msg}))
                    Path(output_filename).unlink(missing_ok=True)
                    return False, msg
                sf.write(output_filename, samples, 24000)
                if not wav_has_audio(output_filename):
                    err += 1
                    continue

                ok += 1
                if is_redubb:
                    convert_to_wav(output_filename, it['filename'])

            # 是重新配音，继续轮询
            if is_redubb:
                time.sleep(1)
                continue
            break
        if ok < 1:
            logger.error(f'配音全部失败：{last_error}')
            return False, "Dubbing failed" + last_error
        logger.debug(f'配音成功{ok}个，失败{err}个')
        _write_log(logs_file, json.dumps({"type": "logs", "text": f'{ok=},{err=} {last_error}'}))
        return True, None
    except BaseException as e:
        msg = traceback.format_exc()
        logger.error(msg)
        return False, f'{e},{msg}'
