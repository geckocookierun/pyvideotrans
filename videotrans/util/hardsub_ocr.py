"""Read the burned-in (hard) subtitles of a video.

Frames of the caption area are sampled a few times per second, recognised on the device with
Apple's Vision framework (macOS, no network, free) and folded into ``OcrSegment`` objects:
one per caption that stayed on screen, with the start/end time and every spelling the OCR
produced while it was displayed. The text is later compared with the speech recognition
(``hardsub_fusion``): OCR slips on look-alike glyphs, speech recognition slips on homophones,
so each catches the other's mistakes.
"""
import difflib
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from videotrans.configure.config import ROOT_DIR, TEMP_ROOT, logger

SWIFT_SOURCE = Path(ROOT_DIR) / 'videotrans' / 'process' / 'vision_ocr.swift'
SAMPLE_FPS = 2.0
MIN_CONFIDENCE = 0.3
# a caption that is on screen in more than this share of the frames is a watermark / channel name
STATIC_SHARE = 0.35
# Vision language tags for the languages it can read
_VISION_LANG = {
    'zh': 'zh-Hans,zh-Hant', 'zh-cn': 'zh-Hans,zh-Hant', 'zh-tw': 'zh-Hant,zh-Hans', 'yue': 'yue-Hans,yue-Hant',
    'en': 'en-US', 'ja': 'ja-JP', 'ko': 'ko-KR', 'fr': 'fr-FR', 'de': 'de-DE', 'es': 'es-ES', 'it': 'it-IT',
    'pt': 'pt-BR', 'ru': 'ru-RU', 'uk': 'uk-UA', 'th': 'th-TH', 'vi': 'vi-VT', 'ar': 'ar-SA',
}


@dataclass
class OcrSegment:
    start_ms: int
    end_ms: int
    text: str                                              # most plausible spelling
    variants: List[Tuple[str, int]] = field(default_factory=list)   # (spelling, number of frames)

    @property
    def alternatives(self) -> List[str]:
        return [t for t, _n in self.variants if t != self.text]


def normalize(text: str) -> str:
    """Compare-friendly form: no whitespace or punctuation."""
    return re.sub(r'[\W_]+', '', text or '', flags=re.UNICODE)


def similarity(a: str, b: str) -> float:
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def containment(a: str, b: str) -> float:
    """Share of the shorter text that also appears (in order) in the longer one."""
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return 0.0
    blocks = difflib.SequenceMatcher(None, a, b).get_matching_blocks()
    return sum(m.size for m in blocks) / min(len(a), len(b))


def vision_language(code: Optional[str]) -> str:
    code = (code or '').lower().replace('_', '-')
    if code in _VISION_LANG:
        return _VISION_LANG[code]
    return _VISION_LANG.get(code.split('-')[0], '-')


def available() -> bool:
    """True when this machine can run the on-device OCR."""
    return sys.platform == 'darwin' and SWIFT_SOURCE.is_file() and (
        _binary_path().is_file() or shutil.which('swiftc') is not None)


def _binary_path() -> Path:
    return Path(TEMP_ROOT) / 'vision_ocr'


def _ensure_binary() -> Path:
    binary = _binary_path()
    if binary.is_file() and binary.stat().st_mtime >= SWIFT_SOURCE.stat().st_mtime:
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(['swiftc', '-O', str(SWIFT_SOURCE), '-o', str(binary)],
                            capture_output=True, text=True)
    if result.returncode != 0 or not binary.is_file():
        raise RuntimeError(f'Could not build the OCR helper: {result.stderr.strip()[:500]}')
    return binary


def caption_region(cfg=None) -> Tuple[float, float]:
    """(top, height) of the caption area as fractions of the frame when it cannot be detected.

    The "Cover source hardsub" box, when the user turned it on, marks exactly where the
    burned-in text sits; otherwise the bottom third is scanned.
    """
    return _user_region(cfg) or (0.62, 0.38)


def _user_region(cfg=None) -> Optional[Tuple[float, float]]:
    """The caption box the user drew ("Cover source hardsub"), if any."""
    try:
        if cfg is not None and getattr(cfg, 'cover_source_hardsub', False):
            y = float(getattr(cfg, 'cover_hardsub_y', -1))
            h = float(getattr(cfg, 'cover_source_hardsub_pct', 0.14))
            if 0 <= y < 1 and h > 0:
                top = max(0.0, y - 0.06)
                return top, min(1.0 - top, h + 0.12)
    except (TypeError, ValueError):
        pass
    return None


DETECT_FRAMES = 48
DETECT_REGION = (0.5, 0.5)          # where the caption line is looked for: the lower half
LINE_GAP = 0.035                    # centres closer than this belong to one text line
MIN_DISTINCT_TEXTS = 4              # a caption line shows many different texts; a logo shows one
BAND_PAD = 0.02
MIN_BAND = 0.08


def find_caption_band(observations: Sequence[Tuple[str, float, float, float]],
                      frames: int) -> Optional[Tuple[float, float]]:
    """(top, height) of the line where captions appear, from ``(text, confidence, top, bottom)`` of
    every piece of text seen in sample frames (fractions of the whole frame).

    Burned-in captions sit on one fixed line and change all the time; scene text, interface and
    logos either move or never change. So the line with the most *different* texts wins.
    """
    items = [(normalize(t), top, bottom) for t, conf, top, bottom in observations
             if conf >= MIN_CONFIDENCE and len(normalize(t)) >= 2]
    if not items:
        return None
    counts = Counter(t for t, _a, _b in items)
    items = [it for it in items if counts[it[0]] / max(1, frames) <= STATIC_SHARE]       # logos, channel names
    if not items:
        return None
    items.sort(key=lambda it: (it[1] + it[2]) / 2)
    lines: List[List[Tuple[str, float, float]]] = []
    for it in items:
        centre = (it[1] + it[2]) / 2
        if lines and centre - sum((x[1] + x[2]) / 2 for x in lines[-1]) / len(lines[-1]) <= LINE_GAP:
            lines[-1].append(it)
        else:
            lines.append([it])
    scored = [(len({x[0] for x in ln}), ln) for ln in lines]
    best_n, best = max(scored, key=lambda sc: sc[0])
    if best_n < MIN_DISTINCT_TEXTS:
        return None
    members = list(best)
    # a caption of two lines: neighbouring lines that change nearly as much belong to it
    centre = lambda ln: sum((x[1] + x[2]) / 2 for x in ln) / len(ln)
    for n, ln in scored:
        if ln is not best and n >= max(MIN_DISTINCT_TEXTS, best_n * 0.5) and abs(centre(ln) - centre(best)) < 0.09:
            members += ln
    tops = sorted(x[1] for x in members)
    bottoms = sorted(x[2] for x in members)
    top = max(0.0, tops[int(len(tops) * 0.05)] - BAND_PAD)
    bottom = min(1.0, bottoms[min(len(bottoms) - 1, int(len(bottoms) * 0.95))] + BAND_PAD)
    if bottom - top < MIN_BAND:
        mid = (top + bottom) / 2
        top, bottom = max(0.0, mid - MIN_BAND / 2), min(1.0, mid + MIN_BAND / 2)
    return top, bottom - top


def video_duration(video: str) -> float:
    try:
        result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', video],
                                capture_output=True, text=True, timeout=30)
        return float(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def recognise_boxes(files: Sequence[Path], language: str = '-') -> Dict[str, List[Tuple[str, float, float, float]]]:
    """Vision over ``files`` -> {path: [(text, confidence, top, bottom), ...]} with positions in the image."""
    binary = _ensure_binary()
    out: Dict[str, List[Tuple[str, float, float, float]]] = {}
    for i in range(0, len(files), 60):
        result = subprocess.run([str(binary), language, '--boxes'] + [str(f) for f in files[i:i + 60]],
                                capture_output=True, text=True)
        for line in result.stdout.splitlines():
            parts = line.split('\t')
            if len(parts) >= 5:
                try:
                    out.setdefault(parts[0], []).append((parts[2].strip(), float(parts[1]), float(parts[3]), float(parts[4])))
                except ValueError:
                    continue
    return out


def detect_caption_region(video: str, language: str = '-',
                          should_stop: Optional[Callable[[], bool]] = None) -> Optional[Tuple[float, float]]:
    """Find the caption line of ``video`` by looking at a few dozen frames spread over its length."""
    duration = video_duration(video)
    if duration < 5:
        return None
    work = Path(tempfile.mkdtemp(prefix='hardsub_band_', dir=_tmp_dir()))
    try:
        files = sample_frames(video, work, region=DETECT_REGION, fps=DETECT_FRAMES / duration)
        if not files or (should_stop and should_stop()):
            return None
        top0, height0 = DETECT_REGION
        seen = recognise_boxes(files, language)
        observations = [(t, conf, top0 + a * height0, top0 + b * height0)
                        for obs in seen.values() for t, conf, a, b in obs]
        return find_caption_band(observations, len(files))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def sample_frames(video: str, out_dir: Path, *, region: Tuple[float, float], fps: float = SAMPLE_FPS,
                  max_seconds: Optional[float] = None) -> List[Path]:
    top, height = region
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'error', '-y']
    if max_seconds:
        cmd += ['-t', f'{max_seconds:.1f}']
    cmd += ['-i', video, '-an', '-vf', f'fps={fps},crop=iw:ih*{height:.4f}:0:ih*{top:.4f}',
            str(out_dir / 'f%06d.png')]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f'ffmpeg could not read the video frames: {result.stderr.strip()[:500]}')
    return sorted(out_dir.glob('f*.png'))


def recognise(files: Sequence[Path], language: str = '-',
              should_stop: Optional[Callable[[], bool]] = None,
              progress: Optional[Callable[[int, int], None]] = None,
              batch: int = 60) -> Dict[str, Tuple[float, str]]:
    """Run Vision over ``files`` -> {path: (confidence, text)}."""
    binary = _ensure_binary()
    out: Dict[str, Tuple[float, str]] = {}
    for i in range(0, len(files), batch):
        if should_stop and should_stop():
            break
        chunk = [str(f) for f in files[i:i + batch]]
        result = subprocess.run([str(binary), language] + chunk, capture_output=True, text=True)
        for line in result.stdout.splitlines():
            parts = line.split('\t', 2)
            if len(parts) == 3:
                try:
                    out[parts[0]] = (float(parts[1]), parts[2].strip())
                except ValueError:
                    continue
        if progress:
            progress(min(i + batch, len(files)), len(files))
    return out


def build_segments(frames: Sequence[Tuple[int, str, float]], step_ms: int) -> List[OcrSegment]:
    """Fold per-frame OCR results ``(time_ms, text, confidence)`` into caption segments.

    Consecutive frames whose text is alike belong to one caption; a frame without text ends it.
    Text that sits on screen almost all the time (watermark, channel name) is dropped.
    """
    cleaned: List[Tuple[int, str]] = []
    for t, text, conf in frames:
        text = re.sub(r'\s+', ' ', text or '').strip()
        cleaned.append((t, text if conf >= MIN_CONFIDENCE and len(normalize(text)) >= 1 else ''))

    total = len(cleaned)
    if total >= 20:
        counts = Counter(normalize(tx) for _t, tx in cleaned if tx)
        static = {k for k, n in counts.items() if n / total > STATIC_SHARE}
        cleaned = [(t, '' if normalize(tx) in static else tx) for t, tx in cleaned]

    segments: List[OcrSegment] = []
    current: Optional[List] = None      # [start, last_t, Counter, reference text]

    def close():
        nonlocal current
        if current is None:
            return
        start, last, counter, _ref = current
        ranked = sorted(counter.items(), key=lambda kv: (-kv[1], -len(normalize(kv[0]))))
        segments.append(OcrSegment(start, last + step_ms, ranked[0][0], ranked))
        current = None

    prev_t = None
    for t, text in cleaned:
        gap = prev_t is not None and t - prev_t > step_ms * 1.5
        prev_t = t
        if not text or gap:
            close()
            if not text:
                continue
        if current is not None and similarity(current[3], text) >= 0.6:
            current[1] = t
            current[2][text] += 1
            # the reference follows the longest spelling so a partly read frame does not split the caption
            if len(normalize(text)) > len(normalize(current[3])):
                current[3] = text
        else:
            close()
            current = [t, t, Counter({text: 1}), text]
    close()
    return segments


def read_hardsub(video: str, *, language_code: str = '', cfg=None, fps: float = SAMPLE_FPS,
                 should_stop: Optional[Callable[[], bool]] = None,
                 progress: Optional[Callable[[int, int], None]] = None,
                 max_seconds: Optional[float] = None,
                 on_region: Optional[Callable[[Tuple[float, float], str], None]] = None,
                 refine: Optional[Callable[[List[OcrSegment], Sequence[Path], int], None]] = None) -> List[OcrSegment]:
    """OCR the caption line of ``video``. Raises RuntimeError when OCR is unavailable.

    The line is the box the user drew, else found automatically from the video itself, else the
    bottom of the picture. ``on_region((top, height), how)`` reports which one was used.
    ``refine(segments, frame_files, step_ms)`` may improve the segments in place before the frames are deleted.
    """
    if not available():
        raise RuntimeError('On-device OCR needs macOS with the Swift toolchain (xcode-select --install).')
    region, how = _user_region(cfg), 'drawn'
    if region is None:
        try:
            region, how = detect_caption_region(video, vision_language(language_code), should_stop), 'detected'
        except Exception as e:          # the scan is an optimisation; never fatal
            logger.warning(f'caption line detection failed: {e}')
    if region is None:
        region, how = caption_region(cfg), 'default'
    if on_region:
        on_region(region, how)
    work = Path(tempfile.mkdtemp(prefix='hardsub_', dir=_tmp_dir()))
    try:
        files = sample_frames(video, work, region=region, fps=fps, max_seconds=max_seconds)
        if not files:
            return []
        results = recognise(files, vision_language(language_code), should_stop, progress)
        step = int(round(1000 / fps))
        frames = []
        for idx, f in enumerate(files):
            conf, text = results.get(str(f), (0.0, ''))
            frames.append((idx * step, text, conf))
        segments = build_segments(frames, step)
        if refine and segments and not (should_stop and should_stop()):
            refine(segments, files, step)       # e.g. a vision model re-reads each caption (frames still on disk)
        return segments
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _tmp_dir() -> str:
    Path(TEMP_ROOT).mkdir(parents=True, exist_ok=True)
    return TEMP_ROOT


def has_hardsub(segments: Sequence[OcrSegment], duration_ms: int, min_share: float = 0.08) -> bool:
    """A video "has" burned-in captions when text covers a reasonable share of its duration."""
    if not segments or duration_ms <= 0:
        return False
    covered = sum(max(0, s.end_ms - s.start_ms) for s in segments if len(normalize(s.text)) >= 2)
    return covered / duration_ms >= min_share
