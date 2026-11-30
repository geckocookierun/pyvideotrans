"""Re-dub one caption into the existing voice-over file without regenerating everything.

Splicing is always done in PCM wav, then re-encoded with ffmpeg. Writing AAC through
pydub used to corrupt the whole ``.m4a`` (decoder errors, silent/missing voice-over).
"""
import shutil
from pathlib import Path

from videotrans.configure.config import logger


def fit_audio(segment, slot_ms: int):
    """Pad with silence or cut so ``segment`` lasts exactly ``slot_ms`` milliseconds."""
    from pydub import AudioSegment
    slot_ms = max(50, int(slot_ms))
    cur = len(segment)
    if cur == slot_ms:
        return segment
    if cur > slot_ms:
        return segment[:slot_ms]
    return segment + AudioSegment.silent(duration=slot_ms - cur)


def _to_wav(src: str, dst: str) -> str:
    from videotrans.util.help_ffmpeg import runffmpeg
    from videotrans.util.help_misc import vail_file
    runffmpeg(['-y', '-i', src, '-ar', '48000', '-ac', '2', '-c:a', 'pcm_s16le', dst], force_cpu=True)
    if not vail_file(dst):
        raise RuntimeError(f'could not decode {src}')
    return dst


def _encode_out(wav: str, out: str) -> None:
    """Write ``wav`` to ``out`` in the format the voice-over file is supposed to have."""
    from videotrans.util.help_ffmpeg import runffmpeg
    from videotrans.util.help_misc import vail_file
    suffix = Path(out).suffix.lower()
    if suffix in ('.m4a', '.mp4', '.aac'):
        runffmpeg(['-y', '-i', wav, '-b:a', '128k', '-c:a', 'aac', '-movflags', '+faststart', out],
                  force_cpu=True)
    elif suffix == '.mp3':
        runffmpeg(['-y', '-i', wav, '-b:a', '192k', '-c:a', 'libmp3lame', out], force_cpu=True)
    else:
        shutil.copy2(wav, out)
    if not vail_file(out):
        raise RuntimeError(f'could not encode {out}')


def splice_into_dub(dub_path: str, start_ms: int, end_ms: int, piece_path: str, out_path: str = '') -> str:
    """Replace ``[start_ms, end_ms)`` of the voice-over with ``piece_path``. Returns the written path.

    The original file is only replaced after a successful temp write, so a failed splice
    cannot wipe the whole voice-over.
    """
    from pydub import AudioSegment
    from videotrans.util.help_misc import vail_file

    dub = Path(dub_path)
    piece = Path(piece_path)
    if not dub.is_file():
        raise FileNotFoundError(dub_path)
    if not piece.is_file():
        raise FileNotFoundError(piece_path)
    start_ms = max(0, int(start_ms))
    end_ms = max(start_ms + 50, int(end_ms))
    out = Path(out_path or dub.as_posix())
    out.parent.mkdir(parents=True, exist_ok=True)

    work = out.parent / f'.redub-{out.stem}'
    work.mkdir(parents=True, exist_ok=True)
    full_wav = (work / 'full.wav').as_posix()
    piece_wav = (work / 'piece.wav').as_posix()
    mixed_wav = (work / 'mixed.wav').as_posix()
    tmp_out = (work / f'out{out.suffix}').as_posix()

    try:
        _to_wav(dub.as_posix(), full_wav)
        if piece.suffix.lower() == '.wav':
            shutil.copy2(piece, piece_wav)
        else:
            _to_wav(piece.as_posix(), piece_wav)

        full = AudioSegment.from_wav(full_wav)
        new = AudioSegment.from_wav(piece_wav)
        if full.channels != new.channels:
            new = new.set_channels(full.channels)
        if full.frame_rate != new.frame_rate:
            new = new.set_frame_rate(full.frame_rate)
        fitted = fit_audio(new, end_ms - start_ms)
        if len(full) < end_ms:
            full = full + AudioSegment.silent(duration=end_ms - len(full), frame_rate=full.frame_rate)
        mixed = full[:start_ms] + fitted + full[end_ms:]
        mixed.export(mixed_wav, format='wav')
        if not vail_file(mixed_wav):
            raise RuntimeError('splice produced an empty wav')

        _encode_out(mixed_wav, tmp_out)
        # atomic-ish replace: never truncate the live file before the new one is ready
        if out.resolve() == dub.resolve() or out.exists():
            bak = out.with_suffix(out.suffix + '.redub-prev')
            try:
                shutil.copy2(out, bak)
            except OSError:
                pass
        shutil.move(tmp_out, out.as_posix())
        logger.debug(f'redub spliced {start_ms}-{end_ms}ms into {out}')
        return out.as_posix()
    finally:
        shutil.rmtree(work, ignore_errors=True)
