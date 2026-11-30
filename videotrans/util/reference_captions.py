"""Put the right *words* from a reference transcript onto the *timing* of speech recognition.

Speech recognition knows when things are said but mishears names; a vision-capable AI that watches
the video (Gemini) reads the burned-in captions correctly but cannot be trusted with times (it rounds
to whole seconds). So the AI is asked for text only, and this module lines that text up with the
recognised speech character by character: every reference line gets the start and end of the speech
characters it matches.

    parse_reference(text)       -> clean list of caption lines from whatever the AI pasted
    align(lines, cues)          -> AlignResult (cues ready for the timeline + a report)
    build_prompt(...)           -> the prompt to give the AI together with the video
"""
import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from videotrans.util.hardsub_ocr import normalize

MIN_MATCH_SHARE = 0.4            # a line is timed from speech when this share of its characters matched
SENTENCE_END = '。！？!?….；;'
MAX_JOIN_GAP_MS = 500
MAX_JOIN_CHARS = 22
MAX_JOIN_MS = 4500
MIN_MS_PER_CHAR = 100
PAD_MS = 40
GUESS_MIN_MS = 800
GUESS_MS_PER_CHAR = 250
# speech that has no caption: laughter, screams, interjections
SOUND_ONLY = re.compile(r'^[哈呵嘿嘻啊呀哇哦噢喔嗯呃唉哎诶哼呜嘘啧\s,，。！!？?…~～]+$')

_TIMESTAMP = re.compile(r'\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?')
_SCENE_NOTE = re.compile(r'\s*[（(][^）)]*[）)]\s*$')


@dataclass
class RefLine:
    text: str
    start: int = 0
    end: int = 0
    timed: bool = True            # False: no speech matched, the time is a guess between neighbours
    sound_only: bool = False
    hint: Optional[int] = None    # rough start the AI wrote, only for lines the speech did not contain


@dataclass
class AlignResult:
    cues: List[Dict] = field(default_factory=list)          # {'start','end','text','timed'}
    unheard: List[str] = field(default_factory=list)        # reference lines with no matching speech
    unwritten: List[str] = field(default_factory=list)      # speech the reference does not contain
    stats: Dict[str, int] = field(default_factory=dict)


# --------------------------------------------------------------------------- reading what was pasted
def parse_reference(text: str) -> List[str]:
    """Caption lines from an AI answer: drops numbering, timestamps, code fences and any translation."""
    return [t for t, _h in parse_reference_hints(text)]


def parse_reference_hints(text: str):
    """Like ``parse_reference`` but also returns the rough ``[mm:ss]`` the AI wrote before a line, if any.
    That time is never trusted for placing a line the speech matched; it only guides lines it did not hear."""
    out = []
    for raw in (text or '').replace('\ufeff', '').splitlines():
        line = raw.strip()
        if not line or line.startswith('```') or '-->' in line or re.fullmatch(r'\d+', line):
            continue
        line = re.sub(r'^\s*(?:[-*•]\s+|\d+\s*[.)、]\s+)', '', line)           # bullets, "1." "2)"
        stamp = re.match(r'^\s*[\[(（]?(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.,]\d{1,3})?[\])）]?\s*[-–—:：]?\s*', line)
        hint = None
        if stamp:
            a, b, c = stamp.group(1), stamp.group(2), stamp.group(3)
            hint = ((int(a) * 3600 + int(b) * 60 + int(c)) if c else (int(a) * 60 + int(b))) * 1000
            line = line[stamp.end():]
        line = re.split(r'\s+[—–]\s+|\s+-\s+(?=[A-Za-zÀ-ỹ])', line)[0]          # "中文 — Tiếng Việt"
        line = _SCENE_NOTE.sub('', line)
        line = line.strip()
        if normalize(line):
            out.append((line, hint))
    return out


# --------------------------------------------------------------------------- alignment
def _timeline(cues: Sequence[Dict]):
    """Normalised speech text with, for every character, where it starts and ends in time."""
    chars: List[str] = []
    left: List[float] = []
    right: List[float] = []
    cue_of: List[int] = []
    for k, c in enumerate(cues):
        body = normalize(str(c.get('text', '')))
        s, e = int(c['start_time']), int(c['end_time'])
        for i, ch in enumerate(body):
            chars.append(ch)
            left.append(s + (e - s) * i / len(body))
            right.append(s + (e - s) * (i + 1) / len(body))
            cue_of.append(k)
    return ''.join(chars), left, right, cue_of


def _cue_start(cues: Sequence[Dict], k: int) -> int:
    return int(cues[k]['start_time'])


def _cue_end(cues: Sequence[Dict], k: int) -> int:
    return int(cues[k]['end_time'])


def align(lines: Sequence[str], cues: Sequence[Dict], hints: Optional[Sequence[Optional[int]]] = None) -> AlignResult:
    """``cues``: items with ``start_time``/``end_time``/``text`` (ms), the recognised speech.
    ``hints``: optional rough start (ms) per line, used only for lines the speech does not contain."""
    result = AlignResult()
    # one stray character is the AI picking up a bit of the picture, not a caption (laughter excepted)
    pairs = [(ln, (hints[i] if hints and i < len(hints) else None)) for i, ln in enumerate(lines)
             if len(normalize(ln)) >= 2 or (normalize(ln) and SOUND_ONLY.match(ln))]
    lines = [p[0] for p in pairs]
    rough = [p[1] for p in pairs]
    if not lines:
        return result
    speech, left, right, cue_of = _timeline(cues)
    ref = ''.join(normalize(ln) for ln in lines)
    owner: List[int] = []
    for k, ln in enumerate(lines):
        owner += [k] * len(normalize(ln))

    mapping: Dict[int, int] = {}
    if speech:
        sm = difflib.SequenceMatcher(None, ref, speech, autojunk=False)
        for a, b, size in sm.get_matching_blocks():
            for i in range(size):
                mapping[a + i] = b + i

    timed: List[RefLine] = []
    cursor = 0
    for k, ln in enumerate(lines):
        n = len(normalize(ln))
        idx = [i - cursor for i in range(cursor, cursor + n) if (i) in mapping]
        hits = [mapping[cursor + i] for i in idx]
        cursor += n
        row = RefLine(ln, sound_only=bool(SOUND_ONLY.match(ln)))
        row.hint = rough[k]
        if hits and len(hits) >= max(1, MIN_MATCH_SHARE * n):
            first, last = min(hits), max(hits)
            # words the speech heard differently still take time: give them their share, inside the same cue
            per_char = max(right[first] - left[first], right[last] - left[last])
            lead, tail = idx[hits.index(first)], n - 1 - idx[hits.index(last)]
            row.start = int(max(left[first] - lead * per_char, _cue_start(cues, cue_of[first]))) - PAD_MS
            row.end = int(min(right[last] + tail * per_char, _cue_end(cues, cue_of[last]))) + PAD_MS
        else:
            row.timed = False
            result.unheard.append(ln)
        timed.append(row)

    _guess_untimed(timed)
    _keep_order(timed)
    _unwritten(result, cues, speech, cue_of, set(mapping.values()))
    merged = _merge_chunks(timed)
    _breathing_room(merged)
    result.cues = [{'start': r.start, 'end': r.end, 'text': r.text, 'timed': r.timed} for r in merged]
    _add_sound_only(result, cues)
    result.stats = {'lines': len(lines), 'cues': len(result.cues), 'guessed': sum(1 for r in merged if not r.timed),
                    'unwritten': len(result.unwritten)}
    return result


def _guess_untimed(rows: List[RefLine]) -> None:
    """A line speech recognition did not hear gets the gap between its timed neighbours, shared by length."""
    i = 0
    while i < len(rows):
        if rows[i].timed:
            i += 1
            continue
        j = i
        while j < len(rows) and not rows[j].timed:
            j += 1
        lo = rows[i - 1].end if i > 0 else 0
        hi = rows[j].start if j < len(rows) else lo + 1000 * (j - i)
        hi = max(hi, lo + 300 * (j - i))
        group = rows[i:j]
        # laid out one after the other from the end of the previous line, each as long as it takes to say
        wanted = [max(GUESS_MIN_MS, len(normalize(r.text)) * GUESS_MS_PER_CHAR) for r in group]
        room = max(hi - lo, 300 * len(group))
        scale = min(1.0, room / sum(wanted))
        at = lo
        for r, w in zip(group, wanted):
            r.start = int(at)
            at += w * scale
            r.end = int(at)
        # the AI's own rough times place the lines better than an even spread, when they fall in the gap
        open_end = j == len(rows)           # nothing timed follows, so the gap has no known end
        if all(r.hint is not None and r.hint >= lo - 1500 and (open_end or r.hint <= hi + 1500) for r in group):
            for n, r in enumerate(group):
                r.start = max(lo, r.hint if open_end else min(r.hint, hi))
                if n + 1 < len(group):
                    r.end = group[n + 1].hint - 50
                else:
                    r.end = r.start + max(600, len(normalize(r.text)) * 200)
                    r.end = r.end if open_end else min(hi, r.end)
                r.end = max(r.end, r.start + 300)
        i = j


def _keep_order(rows: List[RefLine]) -> None:
    """The reference is in story order: times never run backwards or overlap."""
    for prev, cur in zip(rows, rows[1:]):
        if cur.start < prev.end:
            prev.end = max(prev.start + 100, cur.start)
            cur.start = max(cur.start, prev.end)
        if cur.end <= cur.start:
            cur.end = cur.start + 300


def _unwritten(result: AlignResult, cues, speech: str, cue_of: List[int], used: set) -> None:
    """Whole recognised cues the reference has no words for."""
    for k, c in enumerate(cues):
        idx = [i for i, o in enumerate(cue_of) if o == k]
        text = str(c.get('text', '')).strip()
        if idx and normalize(text) and sum(1 for i in idx if i in used) < 0.3 * len(idx):
            result.unwritten.append(text)


def _merge_chunks(rows: List[RefLine]) -> List[RefLine]:
    """Caption pieces ("我觉得混乱" / "很好") become sentences: join while the sentence is not finished
    and the speech continues without a pause."""
    out: List[RefLine] = []
    for r in rows:
        if out:
            p = out[-1]
            finished = p.text.rstrip()[-1:] in SENTENCE_END
            fits = len(normalize(p.text)) + len(normalize(r.text)) <= MAX_JOIN_CHARS \
                and r.end - p.start <= MAX_JOIN_MS
            if not finished and fits and r.start - p.end <= MAX_JOIN_GAP_MS and not p.sound_only \
                    and not r.sound_only and p.timed == r.timed:
                tail = '' if p.text.rstrip()[-1:] in '，,、：:' else '，'
                out[-1] = RefLine(p.text.rstrip() + tail + r.text.lstrip(), p.start, r.end, p.timed)
                continue
        out.append(RefLine(r.text, r.start, r.end, r.timed, r.sound_only))
    return out


def _breathing_room(rows: List[RefLine]) -> None:
    """A caption shown for a blink is stretched into the silence after it (never into the next caption)."""
    for i, r in enumerate(rows):
        need = len(normalize(r.text)) * MIN_MS_PER_CHAR
        if r.end - r.start < need:
            limit = rows[i + 1].start if i + 1 < len(rows) else r.start + need
            r.end = max(r.end, min(limit, r.start + need))


def _add_sound_only(result: AlignResult, cues: Sequence[Dict]) -> None:
    """Laughter or screams in the speech that no caption shows are kept, so they can still be dubbed."""
    kept = []
    for c in cues:
        text = str(c.get('text', '')).strip()
        if text in result.unwritten and SOUND_ONLY.match(text):
            kept.append({'start': int(c['start_time']), 'end': int(c['end_time']), 'text': text, 'timed': True})
    if not kept:
        return
    result.unwritten = [t for t in result.unwritten if not any(t == k['text'] for k in kept)]
    result.cues = sorted(result.cues + kept, key=lambda c: (c['start'], c['end']))
    for prev, cur in zip(result.cues, result.cues[1:]):
        if prev['end'] > cur['start']:
            prev['end'] = max(prev['start'] + 100, cur['start'])


# --------------------------------------------------------------------------- the prompt for the AI
PROMPT = """Watch the attached video from start to finish and write down its burned-in subtitles (the captions drawn onto the picture).

Output TEXT ONLY, so that I can match it with the audio myself:
- one caption per line, in the order they appear, exactly as written on screen (same characters, same wording);
- NO timestamps, NO numbering, NO translation, NO explanations, NO headings, NO code block;
- if a caption is shown in several pieces one after another, write each piece on its own line;
- do not correct, rephrase, complete or "improve" anything; keep the punctuation exactly as shown (if none is shown, add none);
- skip anything that is not a subtitle: scene titles, logos, watermarks, app or game interface, sound effects;
- do not invent lines for speech that has no caption on screen (laughter, shouts): leave it out;
- do not skip lines and do not repeat a line unless it really appears twice.
{language}{terms}
Start now. Reply with the caption lines only."""


def build_prompt(language: str = '', terms: Sequence[str] = ()) -> str:
    note_lang = f'\nThe captions are in {language}.' if language else ''
    note_terms = ('\nNames and terms of this series; when the picture shows one of them use exactly this spelling: '
                  + '; '.join(terms)) if terms else ''
    return PROMPT.format(language=note_lang, terms=note_terms)
