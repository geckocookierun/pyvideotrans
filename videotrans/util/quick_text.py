"""Quick text overlays: burn short timed texts (horizontal or vertical) into a video.

Rendering goes through libass (the same ``ass`` filter the hard-subtitle feature
uses), so position, timing and font size are exact. Coordinates are fractions of
the frame so they survive any video resolution:

* ``x``/``y``  - top-left corner of the text box (0-1 of width / height)
* ``size``     - font size as a fraction of the video height
"""
import re
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Callable, List, Optional

MIN_SIZE = 0.015
MAX_SIZE = 0.5


@dataclass
class TextOverlay:
    text: str = ''
    vertical: bool = False
    start: float = 0.0
    end: float = 3.0
    x: float = 0.1
    y: float = 0.1
    size: float = 0.07
    color: str = '#FFFFFF'
    font: str = 'Arial'
    bold: bool = True
    outline: bool = True

    def to_dict(self):
        return asdict(self)


def text_lines(o: TextOverlay) -> List[str]:
    """Visual lines of an overlay. Vertical text stacks one character per line."""
    raw = (o.text or '').replace('\r', '')
    if o.vertical:
        return [c for c in raw if c != '\n']
    lines = raw.split('\n')
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def ass_color(hex_color: str) -> str:
    """'#RRGGBB' -> ASS '&HBBGGRR&'."""
    h = (hex_color or '#FFFFFF').lstrip('#')
    if not re.fullmatch(r'[0-9a-fA-F]{6}', h):
        h = 'FFFFFF'
    return f'&H{h[4:6]}{h[2:4]}{h[0:2]}&'.upper()


def ass_time(seconds: float) -> str:
    cs = int(round(max(0.0, seconds) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


def _ass_line(line: str) -> str:
    if not line.strip():
        return r'\h'
    return line.replace('\\', '/').replace('{', r'\{').replace('}', r'\}')


def ass_text(o: TextOverlay) -> str:
    return r'\N'.join(_ass_line(x) for x in text_lines(o))


def build_ass(overlays: List[TextOverlay], width: int, height: int) -> str:
    """ASS document whose play resolution equals the video, so sizes are in pixels."""
    head = (
        '[Script Info]\nScriptType: v4.00+\n'
        f'PlayResX: {int(width)}\nPlayResY: {int(height)}\n'
        'WrapStyle: 2\nScaledBorderAndShadow: yes\n\n'
        '[V4+ Styles]\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, '
        'Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, '
        'Alignment, MarginL, MarginR, MarginV, Encoding\n'
        'Style: Default,Arial,40,&H00FFFFFF&,&H00FFFFFF&,&H00000000&,&H00000000&,'
        '1,0,0,0,100,100,0,0,1,2,0,7,0,0,0,1\n\n'
        '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    )
    events = []
    for o in overlays:
        body = ass_text(o)
        if not body.strip() or o.end <= o.start:
            continue
        fs = max(4, int(round(min(MAX_SIZE, max(MIN_SIZE, o.size)) * height)))
        bord = max(1, round(fs * 0.06)) if o.outline else 0
        tags = (
            f'\\an7\\pos({int(round(o.x * width))},{int(round(o.y * height))})'
            f'\\fn{o.font or "Arial"}\\fs{fs}\\b{1 if o.bold else 0}'
            f'\\1c{ass_color(o.color)}\\3c&H000000&\\bord{bord}\\shad0'
        )
        events.append(
            f'Dialogue: 0,{ass_time(o.start)},{ass_time(o.end)},Default,,0,0,0,,{{{tags}}}{body}')
    return head + '\n'.join(events) + '\n'


def valid_overlays(overlays: List[TextOverlay]) -> List[TextOverlay]:
    return [o for o in overlays if text_lines(o) and any(x.strip() for x in text_lines(o)) and o.end > o.start]


def unique_output(directory: str, stem: str) -> str:
    out = Path(directory) / f'{stem}-text.mp4'
    n = 2
    while out.exists():
        out = Path(directory) / f'{stem}-text-{n}.mp4'
        n += 1
    return out.as_posix()


def render_video(video: str, overlays: List[TextOverlay], width: int, height: int,
                 out_dir: str, temp_dir: str) -> str:
    """Burn the overlays into ``video``; returns the output path."""
    from videotrans.configure.config import settings
    from videotrans.util._ffmpeg_runner import runffmpeg

    items = valid_overlays(overlays)
    if not items:
        raise ValueError('no text to add')
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    Path(temp_dir).mkdir(parents=True, exist_ok=True)
    ass_path = Path(temp_dir) / f'quicktext-{int(time.time() * 1000)}.ass'
    ass_path.write_text(build_ass(items, width, height), encoding='utf-8')
    out = unique_output(out_dir, Path(video).stem)
    try:
        # relative filename + cwd avoids ffmpeg filter-path escaping on every OS
        runffmpeg([
            '-y', '-i', str(Path(video)),
            '-vf', f"ass=filename='{ass_path.name}'",
            '-c:v', 'libx264', '-crf', '20', '-preset', str(settings.get('preset', 'fast')),
            '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart',
            out,
        ], force_cpu=False, cmd_dir=str(ass_path.parent))
    finally:
        ass_path.unlink(missing_ok=True)
    return out
