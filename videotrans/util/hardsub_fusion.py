"""Decide, line by line, whether speech recognition or the burned-in caption is right.

``fuse`` lines the OCR segments of ``hardsub_ocr`` up with the recognised cues by time (done in
code, never by the model), asks an LLM to arbitrate every line with the story context and the
known names of the series, and validates the answer in code before it is used:

* a corrected line may only use characters that appear in the speech text, the on-screen text or
  the known names - the model arbitrates, it never invents;
* the number and order of the cues never change, except for caption lines that exist only on
  screen (speech recognition missed them), which are inserted where the OCR saw them;
* times only move when the OCR clearly shows the caption starts much later / ends much earlier.
"""
import json
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from videotrans.util.hardsub_ocr import OcrSegment, containment, normalize, similarity

ROW_LIMIT = 40
CONTEXT_ROWS = 3
MIN_OVERLAP_MS = 100
WINDOW_SLACK_MS = 400          # a caption may appear a little before / after the speech
LATE_START_MS = 1200
EARLY_END_MS = 1500
NEW_CHAR_SHARE = 0.2
MIN_MS_PER_CHAR = 100          # a cue shorter than this per character is a timing glitch, not speech
DUP_GAP_MS = 1500

PROMPT = """You proofread the SOURCE-language subtitles of a video before they are translated.

Every row carries two noisy witnesses of the same spoken line:
- "asr": what speech recognition heard. Its errors: homophones, wrong names, dropped or hallucinated words, cut-off sentences.
- "ocr": the burned-in caption read from the picture. Its errors: look-alike glyphs, a long caption shown in several pieces, missing characters. "ocr_alt" lists other spellings the OCR produced for the same caption. An empty "ocr" means no on-screen text was found for the row.

Decide the correct text of every row:
1. A caption that a human burned into the video is normally the more reliable witness. Speech recognition often swaps a word for a sound-alike one that still makes a plausible sentence (e.g. 嘲讽/朝奉, 只需/秩序, 鄂州/恶州, 若姬/弱鸡, 公主/共主) - a plausible wrong word is still wrong. OCR slips look different: one look-alike glyph swapped (己/已, 末/未, 干/千, 杌/机), stray symbols, letters or digits, or characters missing at the edge. "ocr_frames" gives, for each OCR piece, how many video frames showed exactly that spelling; a spelling read identically in two or more frames is not a random OCR slip.
2. So where ASR and a fluent, coherent OCR text differ, take the OCR text, even if the ASR version also sounds fine. Keep the ASR wording only where the OCR is clearly broken or missing, or where ASR has extra spoken words the caption does not show. A long line may be displayed in several pieces: ASR holds the whole line, OCR may hold only some pieces.
3. You may combine them: ASR wording with OCR's corrected words and names, or the full OCR text when ASR dropped or cut words. Use the same spelling for the same name everywhere (the OCR spelling, or the known names below).
4. Never add words that appear in neither witness (a proper name from the known list is the only exception). If both witnesses are garbage or contradict each other and the context cannot decide, keep "asr" and answer "uncertain".
5. Keep the punctuation style of "asr". If you answer with OCR text, add natural punctuation. Do not translate, do not merge or split rows, do not rewrite style.
6. Rows whose id starts with "n" exist only on screen (speech recognition missed them). Return their text, or an empty text when it is a logo, interface text, noise, or a fragment of a neighbouring row rather than dialogue.
7. Rows marked "ctx" are already final and only give context; do not answer them.

Known names and terms of this series (use exactly these spellings): {terms}

Reply with exactly one JSON array inside <TRANSLATE_TEXT></TRANSLATE_TEXT>, one object per row (not ctx rows), same ids, nothing else:
<TRANSLATE_TEXT>[{"id": 1, "text": "<final text>", "source": "asr|ocr|merge|uncertain", "note": "<at most 12 words: why>"}]</TRANSLATE_TEXT>

<INPUT>
{batch_input}
</INPUT>"""


@dataclass
class Row:
    id: str                       # "7" for a recognised cue (1-based), "n1" for an on-screen only line
    start: int
    end: int
    asr: str
    segments: List[OcrSegment] = field(default_factory=list)
    cue_index: Optional[int] = None      # index in the original cue list, None for on-screen only lines
    final: str = ''
    status: str = 'same'          # same | changed | retimed | inserted | uncertain | dropped
    note: str = ''
    source: str = 'asr'
    new_start: Optional[int] = None
    new_end: Optional[int] = None
    line: int = 0                 # 1-based line in the output SRT
    retimed: bool = False
    suggest: str = ''             # second opinion text when it was not confident enough to apply
    judged: str = ''              # confidence of the second opinion

    def _pieces(self) -> List[OcrSegment]:
        """Caption pieces in time order; a piece the OCR lost for a frame and re-read is not repeated."""
        out: List[OcrSegment] = []
        for seg in sorted(self.segments, key=lambda s: s.start_ms):
            if out and similarity(out[-1].text, seg.text) >= 0.7:
                continue
            out.append(seg)
        return out

    def ocr_texts(self) -> List[str]:
        return [seg.text for seg in self._pieces()]

    def ocr_frames(self) -> List[int]:
        """How many frames showed each piece of ``ocr_texts`` exactly as written."""
        return [dict(seg.variants).get(seg.text, 1) for seg in self._pieces()]

    def ocr_alt(self) -> List[str]:
        alts: List[str] = []
        for seg in self.segments:
            for a in seg.alternatives:
                if a not in alts and a not in [s.text for s in self.segments]:
                    alts.append(a)
        return alts[:3]


@dataclass
class FusionResult:
    cues: List[Dict]                      # [{'start': ms, 'end': ms, 'text': str}] ready to write
    rows: List[Row]
    stats: Dict[str, int]


def _stamp(ms: int) -> str:
    s = max(0, ms) / 1000
    return f'{int(s // 60)}:{s % 60:04.1f}'


# --------------------------------------------------------------------------- alignment
def align(cues: Sequence[Dict], segments: Sequence[OcrSegment]) -> List[Row]:
    """One Row per cue (with the OCR segments that overlap it most) + one per on-screen only line."""
    rows = [Row(id=str(i + 1), start=int(c['start_time']), end=int(c['end_time']),
                asr=str(c.get('text', '')).strip(), cue_index=i) for i, c in enumerate(cues)]
    loose: List[OcrSegment] = []
    for seg in segments:
        best, best_score = None, 0.0
        for r in rows:
            overlap = min(seg.end_ms, r.end + WINDOW_SLACK_MS) - max(seg.start_ms, r.start - WINDOW_SLACK_MS)
            if overlap < MIN_OVERLAP_MS:
                continue
            # time decides, but a caption that reads like this cue wins a close call between neighbours
            score = overlap / 1000 + 2.0 * containment(seg.text, r.asr)
            if score > best_score:
                best, best_score = r, score
        if best is not None:
            best.segments.append(seg)
        elif len(normalize(seg.text)) >= 2:
            loose.append(seg)

    extra = 0
    for seg in sorted(loose, key=lambda s: s.start_ms):
        near = [r for r in rows if r.cue_index is not None and abs(r.start - seg.start_ms) < 4000]
        if any(similarity(seg.text, r.asr) >= 0.7 or similarity(seg.text, ''.join(r.ocr_texts())) >= 0.7
               for r in near):
            continue          # the same caption seen at a slightly different time, not a missed line
        extra += 1
        rows.append(Row(id=f'n{extra}', start=seg.start_ms, end=seg.end_ms, asr='', segments=[seg]))
    rows.sort(key=lambda r: (r.start, r.cue_index is None))
    return rows


# --------------------------------------------------------------------------- LLM exchange
def _payload_row(r: Row, final: Optional[str] = None) -> Dict:
    if final is not None:
        return {'id': r.id, 'ctx': True, 'text': final}
    d = {'id': r.id if not r.id.isdigit() else int(r.id),
         'time': f'{_stamp(r.start)}-{_stamp(r.end)}', 'asr': r.asr, 'ocr': r.ocr_texts()}
    if d['ocr']:
        d['ocr_frames'] = r.ocr_frames()
    alt = r.ocr_alt()
    if alt:
        d['ocr_alt'] = alt
    return d


def parse_reply(raw: str) -> Dict[str, Dict]:
    """Tolerant reader of the model's JSON array -> {id: {text, source, note}}."""
    raw = re.sub(r'<think>.*?</think>', '', raw or '', flags=re.S | re.I)
    m = re.search(r'<TRANSLATE_TEXT>(.*?)</TRANSLATE_TEXT>', raw, flags=re.S | re.I)
    if m:
        raw = m.group(1)
    items = None
    start, end = raw.find('['), raw.rfind(']')
    if 0 <= start < end:
        try:
            items = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            items = None
    if not isinstance(items, list):
        items = []
        for mm in re.finditer(r'\{[^{}]*\}', raw):
            try:
                items.append(json.loads(mm.group(0)))
            except json.JSONDecodeError:
                continue
    out: Dict[str, Dict] = {}
    for it in items:
        if isinstance(it, dict) and 'id' in it and isinstance(it.get('text', ''), str):
            out[str(it['id']).strip()] = it
    return out


# --------------------------------------------------------------------------- validation
def _chars(text: str) -> set:
    return set(normalize(text))


def acceptable(final: str, row: Row, known_chars: set) -> bool:
    """The model may choose and combine, not invent."""
    final = (final or '').strip()
    if not final:
        return False
    allowed = _chars(row.asr) | known_chars
    for t in row.ocr_texts() + row.ocr_alt():
        allowed |= _chars(t)
    body = normalize(final)
    if not body:
        return False
    foreign = [c for c in body if c not in allowed]
    if len(foreign) > max(1, int(len(body) * NEW_CHAR_SHARE)):
        return False
    longest = max([len(normalize(row.asr))] + [len(normalize(t)) for t in row.ocr_texts()] + [4])
    return len(body) <= longest * 2.5 + 10


def _coverage(row: Row) -> float:
    final = normalize(row.final)
    if not final:
        return 0.0
    return min(1.0, len(normalize(''.join(row.ocr_texts()))) / len(final))


# --------------------------------------------------------------------------- second opinion
JUDGE_BATCH = 10
JUDGE_BEFORE = 4
JUDGE_AFTER = 2

JUDGE_PROMPT = """You are the final judge of SOURCE-language subtitle lines for a video that will be translated and dubbed. A cheaper first pass could not settle the lines marked "doubt": speech recognition (ASR) and the burned-in caption read by OCR disagree. You see rows in story order; rows marked "ctx" are settled and only give context.

How the two witnesses fail (use this, it is the key to the task):
- ASR hears sounds. When it is wrong it substitutes a sound-alike word, name or number that still forms a fluent sentence (e.g. 嘲讽/朝奉, 只需/秩序, 鄂州/恶州, 若姬/弱鸡, 公主/共主, 天雄/天凶). It also cuts sentences short, drops words and sometimes invents fragments. A fluent ASR sentence is therefore NOT evidence that ASR is right.
- OCR reads shapes. When it is wrong it swaps one look-alike glyph (己/已, 末/未, 干/千, 杌/机, 阁/间), adds stray symbols, letters or digits, or loses characters at an edge or when a long caption is shown in pieces. An OCR slip changes a character into one that looks alike but usually breaks the word or name; it does not turn one fluent word into a different fluent word with a different sound.
- "ocr_frames": number of video frames that showed exactly that spelling. A spelling read identically in several frames is not a random slip; "ocr_alt" are the other spellings seen. Several spellings of the same caption across frames, with one clearly a known name or a real word, show which glyph is the OCR slip.

Work through each doubt row:
1. Align the two texts and list the exact spans where they differ.
2. For each span decide: ASR sound-alike error, OCR look-alike glyph error, or an edge/cut effect. Ask whether the two spans sound alike (then ASR is the suspect) or look alike (then OCR is the suspect).
3. Check the choice against the neighbouring rows, the known names and what the line means in the scene: who speaks, to whom, what makes sense.
4. Build the final line from the correct parts. Keep the punctuation style of "asr" and never add words that are in neither witness (a name from the known list is the only exception). If the first opinion was right, keep it.
5. State your confidence: "high" when the evidence is clear (sound-alike vs look-alike, repeated frames, known name, context), "medium" when you lean one way, "low" when you cannot tell. Be honest: a wrong "high" costs the user more than a "low".

Known names and terms of this series (use exactly these spellings): {terms}

Reply with exactly one JSON array inside <TRANSLATE_TEXT></TRANSLATE_TEXT>, one object per doubt row (not ctx rows), same ids, nothing else:
<TRANSLATE_TEXT>[{"id": 5, "text": "<final text>", "confidence": "high|medium|low", "why": "<at most 25 words naming the differing span and the evidence>"}]</TRANSLATE_TEXT>

<INPUT>
{batch_input}
</INPUT>"""


def judge(result: 'FusionResult', ask: Callable[[str], Optional[str]], *, terms: Sequence[str] = (),
          should_stop: Optional[Callable[[], bool]] = None,
          progress: Optional[Callable[[int, int], None]] = None) -> int:
    """Give the lines the first pass could not settle to a stronger model.

    A "high" confidence answer is applied (and re-validated like any other); anything less is kept
    as a suggestion next to the line so the user decides. Leftover fragments of a neighbouring
    line are checked too (``judge_fragments``). Returns the number of lines settled.
    """
    settled = _judge_doubts(result, ask, terms=terms, should_stop=should_stop, progress=progress)
    return settled + judge_fragments(result, ask, should_stop=should_stop)


def _judge_doubts(result: 'FusionResult', ask: Callable[[str], Optional[str]], *, terms: Sequence[str] = (),
                  should_stop: Optional[Callable[[], bool]] = None,
                  progress: Optional[Callable[[int, int], None]] = None) -> int:
    ordered = sorted(result.rows, key=lambda r: r.line)
    doubts = [r for r in ordered if r.status == 'uncertain' and r.segments]
    if not doubts:
        return 0
    known_chars = _chars(''.join(terms))
    terms_text = '; '.join(terms) if terms else '(none)'
    position = {r.line: i for i, r in enumerate(ordered)}
    settled = 0
    for off in range(0, len(doubts), JUDGE_BATCH):
        if should_stop and should_stop():
            break
        batch = doubts[off:off + JUDGE_BATCH]
        wanted = set()
        for r in batch:
            i = position[r.line]
            wanted.update(range(max(0, i - JUDGE_BEFORE), min(len(ordered), i + JUDGE_AFTER + 1)))
        ids = {r.line for r in batch}
        lines = []
        for i in sorted(wanted):
            r = ordered[i]
            if r.line in ids:
                d = _payload_row(r)
                d.update({'id': r.line, 'doubt': True, 'first_opinion': r.final})
            else:
                d = {'id': r.line, 'ctx': True, 'text': r.final or r.asr}
            lines.append(json.dumps(d, ensure_ascii=False))
        reply = ask(JUDGE_PROMPT.replace('{terms}', terms_text).replace('{batch_input}', '\n'.join(lines)))
        answers = parse_reply(reply or '')
        for r in batch:
            a = answers.get(str(r.line))
            if not a:
                continue
            text = re.sub(r'\s+', ' ', str(a.get('text', ''))).strip()
            conf = str(a.get('confidence', '')).lower()
            why = str(a.get('why', ''))[:200]
            if not text or not acceptable(text, r, known_chars):
                continue
            r.judged = conf
            if conf == 'high':
                r.final = text
                r.status = 'changed' if normalize(text) != normalize(r.asr) else 'same'
                r.note = f'second opinion (high): {why}'
                r.suggest = ''
                if r.line <= len(result.cues):
                    result.cues[r.line - 1]['text'] = text
                settled += 1
            else:
                r.suggest = text if normalize(text) != normalize(r.final) else ''
                r.note = f'second opinion ({conf or "?"}): {why}'
        if progress:
            progress(min(off + JUDGE_BATCH, len(doubts)), len(doubts))
    recount(result)
    return settled


# --------------------------------------------------------------------------- leftover fragments
FRAGMENT_MAX_CHARS = 2
FRAGMENT_REACH_MS = 4000

FRAGMENT_PROMPT = """You clean up SOURCE-language subtitles of a video that will be translated and dubbed.
Speech recognition sometimes cuts a word in two and leaves a tiny leftover cue ("fragment", a row with
"fragment": true) next to the line it was cut from. A leftover has no on-screen text, lasts a fraction of
a second, and its characters are already written in a neighbouring row. Rows marked "ctx" are settled and
only give context.

For every fragment row decide:
- "drop": it only repeats or continues the characters of the neighbouring row, so it is a leftover; a
  translation of it would be a stray word that is dubbed twice;
- "keep": it is a real spoken word or sentence (an answer, an interjection, a name) that the neighbours do
  not already contain, even if it is very short. A word that echoes the previous line on purpose (someone
  repeating "regret?" back to the speaker, a stammer in the story) is real dialogue: keep it.
Confidence: "high" when the neighbour clearly contains the same characters at the same moment, "medium" when
you lean one way, "low" when you cannot tell. A wrong "high" costs the user a lost line.

Reply with exactly one JSON array inside <TRANSLATE_TEXT></TRANSLATE_TEXT>, one object per fragment row, same ids, nothing else:
<TRANSLATE_TEXT>[{"id": 5, "action": "drop|keep", "confidence": "high|medium|low", "why": "<at most 20 words>"}]</TRANSLATE_TEXT>

<INPUT>
{batch_input}
</INPUT>"""


def fragment_candidates(result: 'FusionResult') -> List[Row]:
    """Tiny cues with no on-screen text whose characters are already in a neighbouring cue.

    Code decides who may be asked about (a real one-word answer is never a candidate); the model only
    confirms.
    """
    ordered = sorted(result.rows, key=lambda r: r.line)
    out: List[Row] = []
    for i, r in enumerate(ordered):
        if r.cue_index is None or r.segments or r.status not in ('uncertain', 'same'):
            continue
        body = normalize(r.final or r.asr)
        if not body or len(body) > FRAGMENT_MAX_CHARS:
            continue
        near = [ordered[j] for j in (i - 1, i + 1) if 0 <= j < len(ordered)
                and min(abs(ordered[j].start - r.end), abs(r.start - ordered[j].end)) < FRAGMENT_REACH_MS]
        if any(set(body) <= _chars(n.final or n.asr) for n in near):
            out.append(r)
    return out


def remove_lines(result: 'FusionResult', lines: set) -> None:
    """Delete output lines and renumber the rest (cues and rows stay in step)."""
    ordered = sorted(result.rows, key=lambda r: r.line)
    result.cues = [c for n, c in enumerate(result.cues, 1) if n not in lines]
    kept = []
    for r in ordered:
        if r.line in lines:
            r.status, r.line = 'dropped', 0
        else:
            kept.append(r)
    for n, r in enumerate(kept, 1):
        r.line = n
    result.rows = kept
    recount(result)


def judge_fragments(result: 'FusionResult', ask: Callable[[str], Optional[str]], *,
                    should_stop: Optional[Callable[[], bool]] = None) -> int:
    """Ask the stronger model whether the candidate fragments are leftovers; delete the confirmed ones."""
    candidates = fragment_candidates(result)
    if not candidates or (should_stop and should_stop()):
        return 0
    ordered = sorted(result.rows, key=lambda r: r.line)
    position = {r.line: i for i, r in enumerate(ordered)}
    ids = {r.line for r in candidates}
    wanted = set()
    for r in candidates:
        i = position[r.line]
        wanted.update(range(max(0, i - 2), min(len(ordered), i + 3)))
    lines = []
    for i in sorted(wanted):
        r = ordered[i]
        d = {'id': r.line, 'time': f'{_stamp(r.start)}-{_stamp(r.end)}', 'text': r.final or r.asr}
        if r.line in ids:
            d['fragment'] = True
        else:
            d['ctx'] = True
        lines.append(json.dumps(d, ensure_ascii=False))
    answers = parse_reply(ask(FRAGMENT_PROMPT.replace('{batch_input}', '\n'.join(lines))) or '')
    drop = set()
    for r in candidates:
        a = answers.get(str(r.line))
        if not a or str(a.get('action', '')).lower() != 'drop':
            continue
        conf = str(a.get('confidence', '')).lower()
        why = str(a.get('why', ''))[:160]
        r.judged = conf
        if conf == 'high':
            drop.add(r.line)
        else:
            r.status = 'uncertain'
            r.note = f'second opinion ({conf or "?"}): looks like a leftover fragment: {why}'
    if drop:
        remove_lines(result, drop)
    return len(drop)


def recount(result: 'FusionResult') -> None:
    stats = {'changed': 0, 'inserted': 0, 'retimed': 0, 'uncertain': 0, 'same': 0}
    for r in result.rows:
        stats['retimed'] += 1 if r.retimed else 0
        key = r.status if r.status in ('changed', 'inserted', 'uncertain') else 'same'
        stats[key] += 1
    result.stats = stats


# --------------------------------------------------------------------------- main entry
def fuse(cues: Sequence[Dict], segments: Sequence[OcrSegment], ask: Callable[[str], Optional[str]], *,
         terms: Sequence[str] = (), progress: Optional[Callable[[int, int], None]] = None,
         should_stop: Optional[Callable[[], bool]] = None) -> FusionResult:
    """``cues``: items with ``start_time``/``end_time``/``text``. ``ask(prompt_input) -> reply`` calls the LLM."""
    rows = align(cues, segments)
    known_chars = _chars(''.join(terms))
    terms_text = '; '.join(terms) if terms else '(none)'
    pending = [r for r in rows]
    done: List[Row] = []

    for off in range(0, len(pending), ROW_LIMIT):
        if should_stop and should_stop():
            break
        batch = pending[off:off + ROW_LIMIT]
        context = [_payload_row(r, r.final or r.asr) for r in done[-CONTEXT_ROWS:]]
        payload = '\n'.join(json.dumps(d, ensure_ascii=False) for d in context + [_payload_row(r) for r in batch])
        reply = ask(PROMPT.replace('{terms}', terms_text).replace('{batch_input}', payload))
        decided = parse_reply(reply or '')
        for r in batch:
            _decide(r, decided.get(r.id), known_chars)
            done.append(r)
        if progress:
            progress(min(off + ROW_LIMIT, len(pending)), len(pending))
    for r in pending[len(done):]:        # stopped early
        r.final = r.asr
    return _assemble(rows)


def _decide(r: Row, answer: Optional[Dict], known_chars: set) -> None:
    on_screen_only = r.cue_index is None
    r.final = r.asr
    if answer is None:
        r.status = 'dropped' if on_screen_only else 'uncertain' if r.segments else 'same'
        r.note = 'no answer for this row'
        return
    text = re.sub(r'\s+', ' ', str(answer.get('text', ''))).strip()
    r.source = str(answer.get('source', '')).lower()
    r.note = str(answer.get('note', ''))[:120]
    if on_screen_only:
        if text and acceptable(text, r, known_chars) and r.source != 'uncertain':
            r.final, r.status = text, 'inserted'
        else:
            r.status = 'dropped'
        return
    if r.source == 'uncertain' or not acceptable(text, r, known_chars):
        r.status = 'uncertain' if r.segments or r.source == 'uncertain' else 'same'
        if not acceptable(text, r, known_chars) and text:
            r.note = (r.note + ' (rejected: not supported by ASR/OCR)').strip()
        return
    r.final = text
    r.status = 'changed' if normalize(text) != normalize(r.asr) else 'same'
    if r.status == 'same' and not r.segments and len(normalize(r.final)) <= 1:
        r.status = 'uncertain'
        r.note = (r.note + ' (a single character with no on-screen text: probably a recognition fragment)').strip()
    elif r.status == 'same' and _disagrees(r):
        # the model kept the speech text although the screen reads differently: let the user look
        r.status = 'uncertain'
        r.note = (r.note + ' (kept ASR; the on-screen text differs)').strip()


def _disagrees(r: Row) -> bool:
    ocr = normalize(''.join(r.ocr_texts()))
    asr = normalize(r.asr)
    return bool(ocr and asr and ocr not in asr and asr not in ocr and similarity(ocr, asr) < 0.97
                and containment(ocr, asr) < 0.97)


def _drop_duplicate_inserts(rows: List[Row]) -> None:
    """An on-screen only line that repeats a neighbouring cue is a fragment of it, not a missed line."""
    cues = [r for r in rows if r.cue_index is not None]
    for r in rows:
        if r.cue_index is not None or r.status != 'inserted':
            continue
        for c in cues:
            if abs(c.start - r.start) < 4000 and containment(r.final, c.final or c.asr) >= 0.6:
                r.status = 'dropped'
                break


def _merge_leading_duplicates(rows: List[Row]) -> None:
    """Speech recognition cut a line in two; the caption on screen holds the whole line and was matched
    to the second half, so the first half is now written twice ("小东西，" / "小东西，我们可不是什么好人").
    The leftover first half goes, and the line starts where the leftover started."""
    ordered = sorted((r for r in rows if r.status != 'dropped'), key=lambda r: (r.start, r.cue_index is None))
    for prev, cur in zip(ordered, ordered[1:]):
        if prev.status == 'dropped' or prev.cue_index is None or cur.cue_index is None or prev.segments:
            continue
        head = normalize(prev.final or prev.asr)
        body = normalize(cur.final)
        if len(head) < 2 or not body.startswith(head) or len(body) <= len(head):
            continue
        if cur.start - prev.end > DUP_GAP_MS:
            continue
        cur.start = min(cur.start, prev.start)
        prev.status = 'dropped'
        prev.note = 'leftover first half of the next line'


def _assemble(rows: List[Row]) -> FusionResult:
    _drop_duplicate_inserts(rows)
    _merge_leading_duplicates(rows)
    keep = [r for r in rows if r.status != 'dropped']
    keep.sort(key=lambda r: (r.start, r.cue_index is None))
    cues: List[Dict] = []
    stats = {'changed': 0, 'inserted': 0, 'retimed': 0, 'uncertain': 0, 'same': 0}
    for i, r in enumerate(keep):
        start, end = r.start, r.end
        segs = r.segments
        if r.cue_index is None:
            seg = segs[0]
            start, end = max(0, seg.start_ms - 100), seg.end_ms + 250
        elif segs and r.source != 'uncertain' and _coverage(r) >= 0.6:
            first = min(s.start_ms for s in segs)
            last = max(s.end_ms for s in segs)
            if first - start > LATE_START_MS:
                start = first - 150
            if end - last > EARLY_END_MS:
                end = last + 300
            chars = len(normalize(r.final))
            if chars >= 3 and end - start < chars * MIN_MS_PER_CHAR and last - first > end - start:
                # recognition timed the line as a blink (a laugh or a cut word was heard there); the caption
                # shows when it is really said. Follow it, but never run into the neighbours.
                lo = keep[i - 1].end if i else 0
                hi = keep[i + 1].start if i + 1 < len(keep) else last + 300
                start = max(lo, min(start, first - 100))
                end = min(hi, max(end, last + 200))
        prev_end = cues[-1]['end'] if cues else 0
        if start < prev_end and (r.cue_index is None or start != r.start):
            start = prev_end
        nxt = next((x for x in keep[i + 1:]), None)
        if r.cue_index is None and nxt is not None and end > nxt.start:
            end = nxt.start
        if r.cue_index is None and end - start < 300:
            r.status = 'dropped'
            continue
        if r.cue_index is not None and (start, end) != (r.start, r.end):
            r.new_start, r.new_end = start, end
            r.retimed = True
            if r.status == 'same':
                r.status = 'retimed'
        elif r.cue_index is None:
            r.new_start, r.new_end = start, end
        cues.append({'start': start, 'end': end, 'text': r.final})
        r.line = len(cues)
    for r in keep:
        if r.line:
            stats['retimed'] += 1 if getattr(r, 'retimed', False) else 0
            key = r.status if r.status in ('changed', 'inserted', 'uncertain') else 'same'
            stats[key] += 1
    return FusionResult(cues=cues, rows=[r for r in keep if r.line], stats=stats)


def report(result: FusionResult) -> List[Dict]:
    """Per output line details for the editor to flag (line numbers are 1-based, as in the new SRT)."""
    out = []
    for r in sorted(result.rows, key=lambda x: x.line):
        out.append({'line': r.line, 'status': r.status, 'retimed': r.retimed, 'asr': r.asr, 'ocr': r.ocr_texts(),
                    'final': r.final, 'source': r.source, 'note': r.note, 'suggest': r.suggest, 'judged': r.judged})
    return out
