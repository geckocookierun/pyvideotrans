"""Project / episode files for the editor.

Layout (all JSON, human readable)::

    projects/<name>/project.json   glossary (already owned by util.project_glossary)
    projects/<name>/editor.json    episodes of the project (path, state, last opened)
    projects/_recent.json          videos opened outside any project
    projects/_templates/<n>.json   named snapshots of the processing settings
    <output>/<video>-<ext>/editor.json   per-video: text overlays and track volumes
"""
import json
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Optional

from videotrans.util import project_glossary as pg

RECENT_LIMIT = 30
EPISODE_STATES = ('new', 'captions', 'translated', 'dubbed', 'done')


# ----------------------------------------------------------------------------- io
def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(path: Path, data) -> None:
    pg._write_json(path, data)


def _editor_file(project: str) -> Path:
    return pg.PROJECT_ROOT / pg._safe_dirname(project) / 'editor.json'


RECENT_FILE = pg.PROJECT_ROOT / '_recent.json'
TEMPLATE_DIR = pg.PROJECT_ROOT / '_templates'


def now_str() -> str:
    return time.strftime('%Y-%m-%d %H:%M')


# ------------------------------------------------------------------- episode paths
def episode_dirs(video: str, base_dir: Optional[str] = None) -> Dict[str, str]:
    """Where the pipeline writes the results of ``video`` (mirrors ``format_video``)."""
    p = Path(video)
    base = Path(base_dir) if base_dir else p.parent / '_video_out'
    target = (base / f'{p.stem}-{p.suffix.lower()[1:]}').as_posix()
    return {'target_dir': target, 'final_mp4': f'{target}/{p.stem}.mp4', 'sidecar': f'{target}/editor.json'}


def episode_files(video: str, base_dir: Optional[str], src_code: Optional[str], tgt_code: Optional[str]) -> Dict[str, str]:
    d = episode_dirs(video, base_dir)
    t = d['target_dir']
    d['source_sub'] = f'{t}/{src_code}.srt' if src_code else ''
    d['target_sub'] = f'{t}/{tgt_code}.srt' if tgt_code else ''
    dub = f'{t}/{tgt_code}.m4a' if tgt_code else ''
    if tgt_code and src_code == tgt_code:
        dub = f'{t}/{tgt_code}-dubbing.m4a'
    d['dub_audio'] = dub
    d['source_audio'] = f'{t}/{src_code}.m4a' if src_code else ''
    return d


def episode_state(files: Dict[str, str]) -> str:
    """Most advanced stage that has output on disk."""
    def ok(p):
        return bool(p) and Path(p).is_file() and Path(p).stat().st_size > 0
    if ok(files.get('final_mp4')):
        return 'done'
    if ok(files.get('dub_audio')):
        return 'dubbed'
    if ok(files.get('target_sub')):
        return 'translated'
    if ok(files.get('source_sub')):
        return 'captions'
    return 'new'


# -------------------------------------------------------------------------- sidecar
def load_sidecar(video: str, base_dir: Optional[str] = None) -> dict:
    return _read(Path(episode_dirs(video, base_dir)['sidecar']), {})


def save_sidecar(video: str, base_dir: Optional[str], data: dict) -> None:
    path = Path(episode_dirs(video, base_dir)['sidecar'])
    _write(path, data)


# ------------------------------------------------------------------------- recent
def recent() -> List[dict]:
    items = _read(RECENT_FILE, [])
    return [i for i in items if isinstance(i, dict) and i.get('path')]


def add_recent(video: str) -> None:
    items = [i for i in recent() if i['path'] != video]
    items.insert(0, {'path': video, 'opened': now_str()})
    _write(RECENT_FILE, items[:RECENT_LIMIT])


def forget_recent(video: str) -> None:
    _write(RECENT_FILE, [i for i in recent() if i['path'] != video])


# ----------------------------------------------------------------------- projects
def project_episodes(project: str) -> List[dict]:
    data = _read(_editor_file(project), {})
    return [e for e in data.get('episodes', []) if isinstance(e, dict) and e.get('path')]


def add_episode(project: str, video: str) -> None:
    if not project or not pg.project_exists(project):
        return
    data = _read(_editor_file(project), {})
    eps = [e for e in data.get('episodes', []) if e.get('path') != video]
    eps.append({'path': video, 'added': now_str()})
    data['episodes'] = eps
    _write(_editor_file(project), data)


def remove_episode(project: str, video: str) -> None:
    data = _read(_editor_file(project), {})
    data['episodes'] = [e for e in data.get('episodes', []) if e.get('path') != video]
    _write(_editor_file(project), data)


# ---------------------------------------------------------------------- settings
# (key, widget attribute, kind). Combos store their *text* so a changed list order cannot mis-assign.
SETTING_FIELDS = [
    ('recogn_type', 'recogn_type', 'index'),
    ('model_name', 'model_name', 'text'),
    ('rephrase', 'rephrase', 'bool'),
    ('recogn2pass', 'recogn2pass', 'bool'),
    ('remove_noise', 'remove_noise', 'bool'),
    ('fix_punc', 'fix_punc', 'index'),
    ('enable_diariz', 'enable_diariz', 'bool'),
    ('nums_diariz', 'nums_diariz', 'index'),
    ('translate_type', 'translate_type', 'index'),
    ('source_language', 'source_language', 'text'),
    ('target_language', 'target_language', 'text'),
    ('aisendsrt', 'aisendsrt', 'bool'),
    ('narration_mode', 'narration_mode', 'data'),
    ('tts_type', 'tts_type', 'index'),
    ('voice_role', 'voice_role', 'text'),
    ('voice_rate', 'voice_rate', 'value'),
    ('volume_rate', 'volume_rate', 'value'),
    ('pitch_rate', 'pitch_rate', 'value'),
    ('voice_autorate', 'voice_autorate', 'bool'),
    ('video_autorate', 'video_autorate', 'bool'),
    ('remove_silent_mid', 'remove_silent_mid', 'bool'),
    ('align_sub_audio', 'align_sub_audio', 'bool'),
    ('subtitle_type', 'subtitle_type', 'index'),
    ('output_srt', 'output_srt', 'index'),
    ('cover_source_hardsub', 'cover_source_hardsub', 'bool'),
    ('embed_logo', 'embed_logo', 'bool'),
    ('logo_path', 'logo_path', 'line'),
    ('logo_pos', 'logo_pos', 'index'),
    ('logo_size', 'logo_size', 'line'),
    ('logo_margin', 'logo_margin', 'line'),
    ('floating_channel', 'floating_channel', 'bool'),
    ('channel_name', 'channel_name', 'text'),
    ('only_out_mp4', 'only_out_mp4', 'bool'),
    ('clear_cache', 'clear_cache', 'bool'),
]


def snapshot_settings(win) -> dict:
    snap = {}
    for key, attr, kind in SETTING_FIELDS:
        w = getattr(win, attr, None)
        if w is None:
            continue
        try:
            if kind == 'bool':
                snap[key] = bool(w.isChecked())
            elif kind == 'index':
                snap[key] = int(w.currentIndex())
            elif kind == 'text':
                snap[key] = str(w.currentText())
            elif kind == 'data':
                snap[key] = w.currentData()
            elif kind == 'value':
                snap[key] = int(w.value())
            elif kind == 'line':
                snap[key] = str(w.text())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            continue
    for k in ('cover_hardsub_x', 'cover_hardsub_y', 'cover_hardsub_w'):
        if hasattr(win, k):
            snap[k] = float(getattr(win, k))
    if hasattr(win, 'cover_hardsub_pct'):
        snap['cover_hardsub_pct'] = str(win.cover_hardsub_pct.text())
    return snap


# applied in this order: channel -> language -> voice list depends on the previous ones
_APPLY_FIRST = ['recogn_type', 'translate_type', 'tts_type', 'target_language', 'source_language']


def apply_settings(win, snap: dict) -> List[str]:
    """Put a snapshot back into the widgets. Returns the keys that could not be applied."""
    failed = []
    keys = [k for k in _APPLY_FIRST if k in snap] + [k for k in snap if k not in _APPLY_FIRST]
    fields = {k: (a, kind) for k, a, kind in SETTING_FIELDS}
    for key in keys:
        if key not in fields:
            continue
        attr, kind = fields[key]
        w = getattr(win, attr, None)
        if w is None:
            continue
        v = snap[key]
        try:
            if kind == 'bool':
                w.setChecked(bool(v))
            elif kind == 'index':
                if 0 <= int(v) < w.count():
                    w.setCurrentIndex(int(v))
                else:
                    failed.append(key)
            elif kind == 'text':
                i = w.findText(str(v))
                if i >= 0:
                    w.setCurrentIndex(i)
                else:
                    failed.append(key)
            elif kind == 'data':
                i = w.findData(v)
                if i >= 0:
                    w.setCurrentIndex(i)
                else:
                    failed.append(key)
            elif kind == 'value':
                w.setValue(int(v))
            elif kind == 'line':
                w.setText(str(v))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            failed.append(key)
    if any(k in snap for k in ('cover_hardsub_x', 'cover_hardsub_y', 'cover_hardsub_w')):
        try:
            from videotrans.component.cover_hardsub_pos import apply_cover_box
            from videotrans.task._stage_assemble import cover_hardsub_geometry
            x, y, w_, h = cover_hardsub_geometry(snap.get('cover_hardsub_pct', 0.14), snap.get('cover_hardsub_x', 0),
                                                 snap.get('cover_hardsub_y', -1), snap.get('cover_hardsub_w', 1))
            apply_cover_box(win, x, y, w_, h)
        except Exception:  # noqa
            failed.append('cover_box')
    return failed


# --------------------------------------------------------------------- templates
def _safe_template(name: str) -> str:
    return pg._safe_dirname(name)


def list_templates() -> List[str]:
    if not TEMPLATE_DIR.is_dir():
        return []
    return sorted(p.stem for p in TEMPLATE_DIR.glob('*.json'))


def save_template(name: str, snap: dict) -> str:
    safe = _safe_template(name)
    if not safe:
        raise ValueError('empty template name')
    _write(TEMPLATE_DIR / f'{safe}.json', {'name': safe, 'saved': now_str(), 'settings': snap})
    return safe


def load_template(name: str) -> dict:
    return _read(TEMPLATE_DIR / f'{_safe_template(name)}.json', {}).get('settings', {})


def delete_template(name: str) -> None:
    try:
        (TEMPLATE_DIR / f'{_safe_template(name)}.json').unlink()
    except OSError:
        pass


# ------------------------------------------------------------ per-project settings
def save_project_settings(project: str, snap: dict) -> None:
    if not project or not pg.project_exists(project):
        return
    data = _read(_editor_file(project), {})
    data['settings'] = snap
    data['settings_saved'] = now_str()
    _write(_editor_file(project), data)


def load_project_settings(project: str) -> dict:
    if not project or not pg.project_exists(project):
        return {}
    return _read(_editor_file(project), {}).get('settings', {})
