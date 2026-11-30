"""Read / write the burned-in subtitle style (``videotrans/ass.json``), focusing on the background box.

A box behind the subtitle (ASS ``BorderStyle`` 3, drawn with the *outline* colour) hides the
source-language hard subtitles underneath. The same file is edited by the full "Subtitle style"
dialog, so both stay in sync.
"""
import json
from pathlib import Path
from typing import Dict, Optional

from videotrans.configure.config import ROOT_DIR, logger

STYLE_FILE = f'{ROOT_DIR}/videotrans/ass.json'
PLAY_RES_X = 384.0              # libass script size used when ffmpeg converts the srt
PLAY_RES_Y = 288.0

DEFAULT_STYLE = {
    "Name": "Default", "Fontname": "Arial", "Bottom_Fontname": "Arial", "Fontsize": 13, "Bottom_Fontsize": 13,
    "PrimaryColour": "&H00FFFFFF&", "Bottom_PrimaryColour": "&H00FFFFFF&", "SecondaryColour": "&H00FFFFFF&",
    "OutlineColour": "&H00000000&", "BackColour": "&H00000000&", "Bold": 1, "Italic": 0,
    "Bottom_SecondaryColour": "&H00FFFFFF&", "Bottom_OutlineColour": "&H00000000&",
    "Bottom_BackColour": "&H00000000&", "Bottom_Bold": 1, "Bottom_Italic": 0, "Underline": 0, "StrikeOut": 0,
    "ScaleX": 100, "ScaleY": 100, "Spacing": 0, "Angle": 0, "BorderStyle": 1, "Outline": 0.5, "Shadow": 0.5,
    "Alignment": 2, "MarginL": 10, "MarginR": 10, "MarginV": 10, "Encoding": 1,
}

DEFAULT_BOX = {'enabled': False, 'color': '#000000', 'opacity': 0.8, 'padding': 5}


def load(path: Optional[str] = None) -> Dict:
    path = path or STYLE_FILE
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return dict(DEFAULT_STYLE)


def save(style: Dict, path: Optional[str] = None) -> None:
    path = path or STYLE_FILE
    Path(path).write_text(json.dumps(style, indent=4, ensure_ascii=False), encoding='utf-8')


def to_ass_color(hex_color: str, opacity: float = 1.0) -> str:
    """'#RRGGBB' + opacity (1 = solid) -> '&HAABBGGRR&' (ASS alpha is inverted)."""
    h = hex_color.lstrip('#')
    if len(h) != 6:
        h = '000000'
    r, g, b = h[0:2], h[2:4], h[4:6]
    alpha = max(0, min(255, int(round((1.0 - max(0.0, min(1.0, opacity))) * 255))))
    return f'&H{alpha:02X}{b}{g}{r}&'.upper()


def from_ass_color(value: str):
    """'&HAABBGGRR&' -> ('#RRGGBB', opacity)."""
    h = str(value).strip().strip('&').upper().lstrip('H')
    h = h.rjust(8, '0')[-8:]
    try:
        alpha, b, g, r = int(h[0:2], 16), h[2:4], h[4:6], h[6:8]
    except ValueError:
        return '#000000', 1.0
    return f'#{r}{g}{b}', round(1.0 - alpha / 255.0, 3)


def read_box(style: Optional[Dict] = None) -> Dict:
    style = style if style is not None else load()
    if style.get('BorderStyle', 1) != 3:
        box = dict(DEFAULT_BOX)
        color, opacity = from_ass_color(style.get('OutlineColour', '&H00000000&'))
        box['color'] = color if color != '#FFFFFF' else box['color']
        return box
    color, opacity = from_ass_color(style.get('OutlineColour', '&H00000000&'))
    return {'enabled': True, 'color': color, 'opacity': opacity,
            'padding': max(1, int(round(float(style.get('Outline', 5)))))}


def apply_box(style: Dict, enabled: bool, color: str, opacity: float, padding: int) -> Dict:
    """Return a copy of ``style`` with the background box switched on or off."""
    out = dict(style)
    if enabled:
        if out.get('BorderStyle', 1) != 3:
            out['EditorOutlineBefore'] = out.get('Outline', 0.5)
            out['EditorShadowBefore'] = out.get('Shadow', 0.5)
            out['EditorOutlineColourBefore'] = out.get('OutlineColour', '&H00000000&')
            out['EditorBottomOutlineColourBefore'] = out.get('Bottom_OutlineColour', '&H00000000&')
        col = to_ass_color(color, opacity)
        out.update(BorderStyle=3, Outline=float(padding), Shadow=0, OutlineColour=col, Bottom_OutlineColour=col)
    else:
        if out.get('BorderStyle', 1) == 3:
            out.update(
                BorderStyle=1,
                Outline=out.pop('EditorOutlineBefore', 0.5),
                Shadow=out.pop('EditorShadowBefore', 0.5),
                OutlineColour=out.pop('EditorOutlineColourBefore', '&H00000000&'),
                Bottom_OutlineColour=out.pop('EditorBottomOutlineColourBefore', '&H00000000&'),
            )
    return out


def save_box(enabled: bool, color: str, opacity: float, padding: int, path: Optional[str] = None) -> Dict:
    path = path or STYLE_FILE
    style = apply_box(load(path), enabled, color, opacity, padding)
    try:
        save(style, path)
    except OSError as e:
        logger.warning(f'cannot write subtitle style: {e}')
    return style


def position_from_style(style: Dict):
    """(x offset as fraction of width, gap above the bottom edge as fraction of height)."""
    left, right = float(style.get('MarginL', 10)), float(style.get('MarginR', 10))
    return (left - right) / 2.0 / PLAY_RES_X, float(style.get('MarginV', 10)) / PLAY_RES_Y


def apply_position(style: Dict, xoff: float, bottom: float) -> Dict:
    """Move every subtitle: bottom-centre alignment, shifted by margins (libass script size 384x288)."""
    out = dict(style)
    shift = abs(xoff) * 2 * PLAY_RES_X
    out['Alignment'] = 2
    out['MarginL'] = int(round(10 + (shift if xoff > 0 else 0)))
    out['MarginR'] = int(round(10 + (shift if xoff < 0 else 0)))
    out['MarginV'] = int(round(max(0.0, bottom) * PLAY_RES_Y))
    return out


def save_position(xoff: float, bottom: float, path: Optional[str] = None) -> Dict:
    path = path or STYLE_FILE
    style = apply_position(load(path), xoff, bottom)
    try:
        save(style, path)
    except OSError as e:
        logger.warning(f'cannot write subtitle style: {e}')
    return style


def preview_params(style: Optional[Dict] = None) -> Dict:
    """What the player canvas needs to imitate the burned-in subtitle."""
    style = style if style is not None else load()
    box = read_box(style)
    size = float(style.get('Fontsize', 13)) / PLAY_RES_Y
    return {
        'size': max(0.02, min(0.15, size)),
        'bold': bool(style.get('Bold', 1)),
        'box': box if box['enabled'] else None,
        'xoff': position_from_style(style)[0],
        'bottom': position_from_style(style)[1],
    }
