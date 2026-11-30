"""Translation projects: a per-series glossary shared by every episode.

A project lives in ``{ROOT_DIR}/projects/<name>/project.json``::

    {
      "name": "My Series",
      "episodes": {"ep01": {"terms": 12, "added": "2026-11-20 10:00"}},
      "terms": [
        {"source": "柳白",
         "targets": ["Liễu Bạch", "Bạch"],        # level 1 = best ... last = shortest
         "locked": false,                          # true once a human edited it
         "episodes": ["ep01"]}
      ]
    }

Level 1 is the best rendering. Later levels are progressively shorter stand-ins
the translator may use only when a line would otherwise be too long for its cue.
"""
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from videotrans.configure.config import ROOT_DIR, logger

PROJECT_ROOT = Path(ROOT_DIR) / 'projects'
STATE_FILE = PROJECT_ROOT / '_state.json'
MIN_LEVELS = 3
MAX_LEVELS = 4

_lock = threading.RLock()


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------
def _safe_dirname(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', (name or '').strip()).strip('. ')
    return name[:80]


def _project_file(name: str) -> Path:
    return PROJECT_ROOT / _safe_dirname(name) / 'project.json'


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def list_projects() -> List[str]:
    if not PROJECT_ROOT.is_dir():
        return []
    return sorted(p.parent.name for p in PROJECT_ROOT.glob('*/project.json'))


def project_exists(name: str) -> bool:
    return bool(_safe_dirname(name)) and _project_file(name).is_file()


def create_project(name: str) -> str:
    """Create an empty project and return its (sanitised) name."""
    safe = _safe_dirname(name)
    if not safe:
        raise ValueError('empty project name')
    with _lock:
        if _project_file(safe).exists():
            raise FileExistsError(safe)
        _write_json(_project_file(safe), {'name': safe, 'episodes': {}, 'terms': []})
    return safe


def delete_project(name: str) -> None:
    import shutil
    with _lock:
        if get_active() == name:
            set_active('')
        shutil.rmtree(_project_file(name).parent, ignore_errors=True)


def rename_project(old: str, new: str) -> str:
    safe = _safe_dirname(new)
    if not safe:
        raise ValueError('empty project name')
    with _lock:
        if safe != old and _project_file(safe).exists():
            raise FileExistsError(safe)
        data = load_project(old)
        was_active = get_active() == old
        if safe != old:
            _project_file(old).parent.rename(_project_file(safe).parent)
        data['name'] = safe
        _write_json(_project_file(safe), data)
        if was_active:
            set_active(safe)
    return safe


def load_project(name: str) -> Dict:
    with _lock:
        try:
            data = json.loads(_project_file(name).read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            data = {}
    data.setdefault('name', name)
    if not isinstance(data.get('episodes'), dict):
        data['episodes'] = {}
    terms = data.get('terms')
    data['terms'] = [_clean_term(t) for t in terms if isinstance(t, dict)] if isinstance(terms, list) else []
    data['terms'] = [t for t in data['terms'] if t['source']]
    return data


def save_project(name: str, data: Dict) -> None:
    with _lock:
        data = dict(data)
        data['name'] = name
        _write_json(_project_file(name), data)


def get_active() -> str:
    """Name of the project used for translation, or '' for none."""
    try:
        name = json.loads(STATE_FILE.read_text(encoding='utf-8')).get('active', '')
    except (OSError, json.JSONDecodeError, AttributeError):
        return ''
    return name if name and project_exists(name) else ''


def set_active(name: str) -> None:
    with _lock:
        _write_json(STATE_FILE, {'active': name or ''})


# --------------------------------------------------------------------------
# term helpers
# --------------------------------------------------------------------------
def is_fragment(text: str) -> bool:
    """A single short syllable such as "Tam", "Ngac" or "Cac": means nothing on its own.

    Only applies to alphabetic scripts (Vietnamese, English...). CJK is judged by the model.
    """
    text = text.strip()
    words = text.split()
    if len(words) != 1 or len(text) > 5:
        return False
    return all(c.isalpha() and ord(c) < 0x2E80 for c in text)


def _clean_term(t: Dict) -> Dict:
    locked = bool(t.get('locked', False))
    targets = []
    for i, x in enumerate(t.get('targets') or []):
        x = str(x).strip()
        # stand-ins must carry meaning; terms the user edited by hand are left alone
        if i > 0 and not locked and is_fragment(x):
            continue
        if x and x not in targets:
            targets.append(x)
    eps = [str(e) for e in (t.get('episodes') or [])]
    return {
        'source': str(t.get('source', '')).strip(),
        'targets': targets[:MAX_LEVELS],
        'locked': locked,
        'episodes': eps,
    }


def _size(s: str):
    return len(s.split()), len(s)


def rank_targets(targets: List[str]) -> List[str]:
    """Normalise model output: level 1 stays, the rest go from long to short.

    A fallback that is not shorter than level 1 is useless for shortening a
    line, so it is dropped.
    """
    out: List[str] = []
    for x in targets:
        x = str(x).strip()
        if x and x not in out:
            out.append(x)
    if len(out) < 2:
        return out
    best, rest = out[0], out[1:]
    rest = [x for x in rest if _size(x) < _size(best) and not is_fragment(x)]
    rest.sort(key=_size, reverse=True)
    return ([best] + rest)[:MAX_LEVELS]


def _key(source: str) -> str:
    return source.strip().casefold()


def merge_terms(name: str, new_terms: List[Dict], episode: str = '') -> int:
    """Add terms extracted from an episode. Existing terms are never rewritten,
    so a human edit always wins; only the episode list grows. Returns #added."""
    added = 0
    with _lock:
        data = load_project(name)
        index = {_key(t['source']): t for t in data['terms']}
        for nt in new_terms:
            term = _clean_term(nt)
            if not term['source'] or not term['targets']:
                continue
            old = index.get(_key(term['source']))
            if old is None:
                term['targets'] = rank_targets(term['targets'])
                term['episodes'] = [episode] if episode else []
                data['terms'].append(term)
                index[_key(term['source'])] = term
                added += 1
            elif episode and episode not in old['episodes']:
                old['episodes'].append(episode)
        if episode:
            data['episodes'][episode] = {
                'terms': sum(1 for t in data['terms'] if episode in t['episodes']),
                'added': time.strftime('%Y-%m-%d %H:%M'),
            }
        save_project(name, data)
    return added


# --------------------------------------------------------------------------
# prompt block for the translating LLM
# --------------------------------------------------------------------------
def _terms_in_text(terms: List[Dict], text: Optional[str]) -> List[Dict]:
    if not text:
        return terms
    folded = text.casefold()
    return [t for t in terms if t['source'].casefold() in folded]


def build_prompt_block(name: str = '', source_text: Optional[str] = None) -> str:
    """Markdown glossary for the active project, or '' when there is none.

    ``source_text`` (the episode's source subtitles) trims the table to terms
    that actually occur, which keeps the prompt small for long series.
    """
    name = name or get_active()
    if not name or not project_exists(name):
        return ''
    terms = [t for t in load_project(name)['terms'] if t['targets']]
    terms = _terms_in_text(terms, source_text)
    if not terms:
        return ''
    width = max(MIN_LEVELS, max(len(t['targets']) for t in terms))
    heads = ['Source term', 'Level 1 (best, default)'] + [
        f'Level {i} ({"shortest" if i == width else "shorter"})' for i in range(2, width + 1)]
    rows = ['| ' + ' | '.join(heads) + ' |', '|' + '---|' * len(heads)]
    for t in terms:
        cells = [t['source']] + [t['targets'][i] if i < len(t['targets']) else '-' for i in range(width)]
        rows.append('| ' + ' | '.join(c.replace('|', '/') for c in cells) + ' |')
    table = "\n".join(rows)
    return (
        f"\n\n# Project glossary (series: {name})\n"
        "These are fixed translations for names and terms of this series, shared by all episodes. "
        "Whenever a source term appears, translate it with one of ITS listed renderings. "
        "Never invent a different rendering and never leave it untranslated.\n"
        "Each term lists renderings from the BEST (Level 1) down to the SHORTEST:\n"
        "- Use Level 1 by default.\n"
        "- Only when a line would be too long for its cue/time window, replace the term with the next "
        "shorter level (Level 2, then Level 3...) - use the shallowest level that makes the line fit.\n"
        "- Use a single rendering of a term inside one cue, and keep Level 1 wherever the cue has room.\n\n"
        f"{table}\n\n"
    )


def level1_pairs(name: str = '') -> List[Dict]:
    """[{'source','target'}] using level 1 only, for engines with a plain term list."""
    name = name or get_active()
    if not name or not project_exists(name):
        return []
    return [{'source': t['source'], 'target': t['targets'][0]}
            for t in load_project(name)['terms'] if t['targets']]


# --------------------------------------------------------------------------
# automatic extraction (LLM)
# --------------------------------------------------------------------------
_EXTRACT_PROMPT = """You build a translation glossary for a TV series / film that is being subtitled and dubbed.

Read the source subtitle lines inside <INPUT> and list the recurring proper nouns and fixed terms that MUST be translated the same way in every episode: character names, nicknames, titles/ranks, places, organisations, sects, techniques/skills, items, special concepts. Do NOT list ordinary words, pronouns or one-off phrases.

For every term give the rendering in {lang} as a RANKED list:
1. Level 1 = the best, most natural rendering (full form).
2. Next levels = progressively SHORTER stand-ins that still point to the same thing (e.g. given name only, short title, common abbreviation). Each level must be shorter than the previous one, AND every level must still be a real, meaningful name that a viewer would understand on its own (e.g. "Sơn Hải Công Chúa" -> "Công Chúa"). NEVER cut a name down to a bare syllable or a meaningless fragment (e.g. "Trái Tim Sơn Hải" must not become "Tâm"). Give 1 to 3 levels; if there is no meaningful shorter form, give only Level 1 (or Levels 1-2). Fewer levels is always better than a meaningless one.

Terms already in the glossary (do NOT repeat them):
{existing}

Output ONLY a JSON array wrapped in <TRANSLATE_TEXT></TRANSLATE_TEXT>, no commentary. Format:
<TRANSLATE_TEXT>
[{"source": "<term exactly as written in the source>", "targets": ["<level 1>", "<level 2>", "<level 3>"]}]
</TRANSLATE_TEXT>
If there is nothing to add, output <TRANSLATE_TEXT>[]</TRANSLATE_TEXT>.

<INPUT>
{batch_input}
</INPUT>"""


def parse_terms(raw: str) -> List[Dict]:
    """Tolerant parser: a JSON array, or any sequence of JSON objects."""
    raw = re.sub(r'<think>.*?</think>', '', raw or '', flags=re.S | re.I)
    start, end = raw.find('['), raw.rfind(']')
    items = None
    if 0 <= start < end:
        try:
            items = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            items = None
    if not isinstance(items, list) or not any(isinstance(i, dict) for i in items):
        items = []
        for m in re.finditer(r'\{[^{}]*\}', raw):
            try:
                items.append(json.loads(m.group(0)))
            except json.JSONDecodeError:
                continue
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        targets = it.get('targets')
        if isinstance(targets, str):
            targets = [targets]
        if it.get('source') and isinstance(targets, list):
            out.append({'source': str(it['source']).strip(), 'targets': targets})
    return out


def _chunks(lines: List[str], max_lines=120, max_chars=5000) -> List[List[str]]:
    batches, cur, size = [], [], 0
    for line in lines:
        if cur and (len(cur) >= max_lines or size + len(line) > max_chars):
            batches.append(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line)
    if cur:
        batches.append(cur)
    return batches


def extract_for_episode(*, name: str, episode: str, text_list: List[Dict], translate_type: int,
                        target_language: str, uuid: Optional[str] = None,
                        progress: Optional[Callable[[str], None]] = None) -> int:
    """Ask the translation LLM for new glossary terms and merge them into the project.

    Runs once per episode name; re-running a failed task does not spend tokens again.
    Returns the number of terms added.
    """
    from videotrans.translator._constants import AI_TRANS_CHANNELS
    from videotrans.translator._runner import get_model_transobj
    if int(translate_type) not in AI_TRANS_CHANNELS:
        return 0
    with _lock:
        if episode in load_project(name)['episodes']:
            return 0
    lines = [str(t.get('text', '')).replace('\n', ' ').strip() for t in text_list]
    lines = [x for x in lines if x]
    if not lines:
        return 0

    model = get_model_transobj(translate_type=translate_type, uuid=uuid)
    model.temperature = 0.2
    if getattr(model, 'ainame', '') == 'openrouter':
        model.extra_body = {"reasoning": {"enabled": False}}

    found: List[Dict] = []
    for i, batch in enumerate(_chunks(lines)):
        if progress:
            progress(f'{i + 1}')
        existing = "\n".join(
            f'- {t["source"]} = {t["targets"][0]}' for t in load_project(name)['terms'] if t['targets']
        ) or '(none)'
        # `_item_task` fills `{batch_input}` into `model.prompt`; the reply is read from <TRANSLATE_TEXT>.
        model.prompt = (_EXTRACT_PROMPT.replace('{lang}', target_language or 'the target language')
                        .replace('{existing}', existing))
        reply = model._item_task("\n".join(batch))
        if reply is None:  # task stopped
            return 0
        found.extend(parse_terms(reply))
    return merge_terms(name, found, episode)
