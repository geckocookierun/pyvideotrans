"""Background helpers: probe a video, cut thumbnails, compute waveform peaks."""
import tempfile
import wave
from pathlib import Path
from typing import List, Tuple

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from videotrans.configure.config import logger


def probe(path: str) -> dict:
    """{'time': ms, 'width': w, 'height': h, 'streams_audio': n}; empty dict on failure."""
    try:
        from videotrans.util._ffprobe import get_video_info
        return get_video_info(path)
    except Exception as e:  # noqa
        logger.warning(f'editor probe failed for {path}: {e}')
        return {}


def peaks_from_wav(path: str, buckets: int = 4000) -> List[float]:
    """Normalised 0..1 peak envelope of a 16-bit PCM wav."""
    import numpy as np
    with wave.open(path, 'rb') as wf:
        width, ch, n = wf.getsampwidth(), wf.getnchannels(), wf.getnframes()
        if width != 2 or n == 0:
            return []
        raw = wf.readframes(n)
    data = np.frombuffer(raw, dtype='<i2').astype('float32')
    if ch > 1:
        data = data[: len(data) // ch * ch].reshape(-1, ch).mean(axis=1)
    data = np.abs(data) / 32768.0
    if len(data) == 0:
        return []
    buckets = max(1, min(buckets, len(data)))
    edges = np.linspace(0, len(data), buckets + 1).astype(int)
    out = [float(data[a:b].max()) if b > a else 0.0 for a, b in zip(edges[:-1], edges[1:])]
    top = max(out) or 1.0
    return [min(1.0, (v / top) ** 0.7) for v in out]


class WaveWorker(QThread):
    done = Signal(str, list, int)      # track kind, peaks, duration ms

    def __init__(self, kind: str, path: str, parent=None):
        super().__init__(parent)
        self.kind, self.path = kind, path

    def run(self):
        try:
            from videotrans.util._ffmpeg_runner import runffmpeg
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / 'peaks.wav'
                runffmpeg(['-y', '-i', self.path, '-vn', '-ac', '1', '-ar', '4000',
                           '-c:a', 'pcm_s16le', out.as_posix()])
                if not out.is_file():
                    return
                with wave.open(out.as_posix(), 'rb') as wf:
                    dur = int(wf.getnframes() / max(1, wf.getframerate()) * 1000)
                self.done.emit(self.kind, peaks_from_wav(out.as_posix()), dur)
        except Exception as e:  # noqa
            logger.warning(f'waveform failed for {self.path}: {e}')


class ThumbWorker(QThread):
    done = Signal(list)                # [(ms, QImage)]

    def __init__(self, path: str, duration_ms: int, count: int = 24, parent=None):
        super().__init__(parent)
        self.path, self.duration_ms, self.count = path, duration_ms, count

    def run(self):
        try:
            from videotrans.util._ffmpeg_runner import runffmpeg
            step = max(1.0, self.duration_ms / 1000.0 / self.count)
            with tempfile.TemporaryDirectory() as td:
                runffmpeg(['-y', '-i', self.path, '-an', '-vf', f'fps=1/{step:.3f},scale=-2:92',
                           '-frames:v', str(self.count), (Path(td) / 't%03d.jpg').as_posix()])
                items: List[Tuple[int, QImage]] = []
                for i, f in enumerate(sorted(Path(td).glob('t*.jpg'))):
                    img = QImage(f.as_posix())
                    if not img.isNull():
                        items.append((int(i * step * 1000), img.copy()))
                self.done.emit(items)
        except Exception as e:  # noqa
            logger.warning(f'thumbnails failed for {self.path}: {e}')
