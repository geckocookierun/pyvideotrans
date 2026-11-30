"""Re-dub one line: splice a new take into the existing voice-over file."""
import os
import subprocess
from pathlib import Path

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from videotrans.editor.redub import fit_audio, splice_into_dub  # noqa: E402


def _sine(path: Path, seconds: float, hz: int = 440):
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', f'sine=frequency={hz}:duration={seconds}',
                    path.as_posix()], capture_output=True, check=True)


def test_fit_audio_pads_and_cuts(tmp_path):
    from pydub import AudioSegment
    wav = tmp_path / 'a.wav'
    _sine(wav, 0.5)
    seg = AudioSegment.from_file(wav.as_posix())
    assert len(fit_audio(seg, 1000)) == 1000
    assert len(fit_audio(seg, 200)) == 200


def test_splice_replaces_only_the_selected_range(tmp_path):
    from pydub import AudioSegment
    dub = tmp_path / 'dub.wav'
    piece = tmp_path / 'line.wav'
    _sine(dub, 3.0, 220)
    _sine(piece, 0.4, 880)
    out = tmp_path / 'out.wav'
    splice_into_dub(dub.as_posix(), 1000, 2000, piece.as_posix(), out.as_posix())
    full = AudioSegment.from_file(out.as_posix())
    assert abs(len(full) - 3000) < 50
    before = full[200:800]
    middle = full[1000:2000]
    assert middle.max_possible_amplitude > 0
    assert middle.rms > before.rms * 0.5


def test_splice_m4a_stays_decodable(tmp_path):
    """Regression: pydub ipod export used to corrupt the whole voice-over .m4a."""
    dub = tmp_path / 'vi.m4a'
    piece = tmp_path / 'line.wav'
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=220:duration=3',
                    '-c:a', 'aac', '-b:a', '128k', dub.as_posix()], capture_output=True, check=True)
    _sine(piece, 0.5, 880)
    splice_into_dub(dub.as_posix(), 1000, 2000, piece.as_posix(), dub.as_posix())
    probe = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                            '-of', 'csv=p=0', dub.as_posix()], capture_output=True, text=True, check=True)
    assert float(probe.stdout.strip()) > 2.5
    # ffmpeg must be able to decode the whole file without the AAC corruption spam
    check = subprocess.run(['ffmpeg', '-v', 'error', '-i', dub.as_posix(), '-f', 'null', '-'],
                           capture_output=True, text=True)
    assert 'channel element' not in check.stderr
    assert check.returncode == 0
