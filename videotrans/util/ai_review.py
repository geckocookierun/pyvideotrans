"""Round-trip a translated subtitle file through an external AI (Gemini, ChatGPT...).

``build_review_prompt`` turns the cues into one self-contained prompt (rules, glossary,
numbered cues with duration and speed). ``parse_reply`` reads the answer back as
``NUMBER|text`` lines. Only the text of cues the app already has is ever replaced:
timestamps, cue count and order always stay those of the app, so a sloppy answer can
not desynchronise the dubbing.
"""
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from videotrans.configure.config import ROOT_DIR

TARGET_CPS = 18
GLOSSARY_MARK = '###GLOSSARY###'


@dataclass
class ReviewRow:
    line: int
    text: str            # current translation
    source: str = ''     # original-language text (may contain ASR errors)
    start_ms: int = 0
    end_ms: int = 0

    @property
    def seconds(self) -> float:
        return max(0.0, (self.end_ms - self.start_ms) / 1000.0)

    @property
    def cps(self) -> float:
        return len(re.sub(r'\s+', '', self.text)) / self.seconds if self.seconds > 0 else 0.0


@dataclass
class ParsedReply:
    texts: Dict[int, str] = field(default_factory=dict)
    missing: List[int] = field(default_factory=list)      # expected but absent
    unknown: List[int] = field(default_factory=list)      # numbers that are not cues
    empty: List[int] = field(default_factory=list)        # blank answer: ignored, never deletes a cue
    duplicate: List[int] = field(default_factory=list)
    glossary: List[Dict] = field(default_factory=list)


def _global_glossary_table() -> str:
    f = Path(ROOT_DIR) / 'videotrans' / 'glossary.txt'
    if not f.exists():
        return ''
    pairs = []
    for ln in f.read_text(encoding='utf-8-sig', errors='ignore').splitlines():
        if '=' in ln:
            a, b = ln.split('=', 1)
            if a.strip() and b.strip():
                pairs.append((a.strip(), b.strip()))
    if not pairs:
        return ''
    body = "\n".join(f'| {a} | {b} |' for a, b in pairs)
    return f'\n# Fixed glossary\n| Source | Translation |\n|---|---|\n{body}\n'


def glossary_text(source_blob: str) -> str:
    """Global glossary plus the active project's ranked glossary, as markdown ('' if none)."""
    out = _global_glossary_table()
    try:
        from videotrans.util.project_glossary import build_prompt_block
        out += build_prompt_block(source_text=source_blob)
    except Exception:
        pass
    return out.strip()


def build_review_prompt(rows: List[ReviewRow], *, target_language: str, source_language: str = '',
                        glossary: str = '', max_cps: int = TARGET_CPS) -> str:
    tgt = target_language or 'the target language'
    src = source_language or 'the original language'
    has_src = any(r.source for r in rows)
    rules = f"""You are a senior subtitle editor and dubbing-script reviewer.

The cues below come from a video that is being dubbed into {tgt}. For each cue you get the {src} original (it was produced by automatic speech recognition, so it may contain homophone mistakes, wrong names and cut-off fragments), the current {tgt} translation, the cue duration and the translation's speed in characters per second.

# Your job
Return an improved {tgt} text for EVERY cue.

# Hard rules (the result is machine-checked)
1. Answer with exactly one line per cue, in the same order: `NUMBER|corrected text`. Keep every number. Never merge, split, reorder, add or delete cues. Never put a line break inside a cue.
2. If a cue is already good, return it unchanged, character for character.
3. Output plain text only: no markdown, no code fences, no table, no explanation before or after.

# Quality rules
4. Use the neighbouring cues to work out what was really said. Fix recognition errors (e.g. a homophone that makes no sense) and translate the intended meaning.
5. Keep names, places, factions and terms identical everywhere in the file. Follow the glossary below exactly. When one original term appears in several spellings because of recognition errors, pick the one that fits the story and use a single translation.
6. Write natural spoken {tgt} for dubbing: no word-by-word translation, no stiff or ungrammatical lines, keep the speaker's register and the setting's tone.
7. A sentence split across several cues: keep each cue's own part, bridge with `...` as the current text does, and do not move meaning from one cue to another.
8. Speed: the dubbing voice speaks about {max_cps} characters per second. A cue marked SLOW is above that: shorten it (drop filler, use a shorter wording or a shorter glossary level) without losing meaning. Never pad a short cue.

# Optional glossary feedback
After the last cue you MAY add a line `{GLOSSARY_MARK}` followed by terms worth remembering for the next episodes, one per line:
`original term = best translation | shorter | shortest`
Include misrecognised spellings you merged (give the same translation as the correct spelling). Leave the section out if there is nothing to add.
"""
    parts = [rules.rstrip()]
    if glossary.strip():
        parts.append('# Glossary (mandatory)\n' + glossary.strip())
    cues = []
    for r in rows:
        flag = '  SLOW' if r.cps > max_cps else ''
        head = f'[{r.line}] {r.seconds:.1f}s, {r.cps:.0f} chars/s{flag}'
        body = f'SRC: {r.source.strip()}\n' if has_src else ''
        cues.append(f'{head}\n{body}CUR: {r.text.strip()}')
    parts.append('# Cues\n(SRC = original, CUR = current translation)\n\n' + "\n\n".join(cues))
    parts.append(f'Now answer with the {len(rows)} lines `NUMBER|corrected text`.')
    return "\n\n".join(parts) + "\n"


@dataclass
class SourceRow:
    """One original-language caption for the "check the doubtful lines" round trip."""
    line: int
    text: str                                   # what the caption says now
    start_ms: int = 0
    end_ms: int = 0
    doubt: bool = False                         # the AI is asked to decide this one
    asr: str = ''                               # what speech recognition heard
    ocr: List[str] = field(default_factory=list)  # the burned-in caption, read from the picture
    suggest: str = ''                           # a stronger model's unsure suggestion, if any

    @property
    def seconds(self) -> float:
        return max(0.0, (self.end_ms - self.start_ms) / 1000.0)


SOURCE_RULES = """You are the final proofreader of the ORIGINAL-language subtitles of a video that will be translated and dubbed afterwards.

Two noisy witnesses exist for every spoken line: speech recognition (ASR, what the ears heard) and the caption burned into the picture, read by OCR (what the eyes saw). A first automatic pass already compared them. The lines marked CHECK are the ones it could not settle. All other lines are only context so you understand the story: do not answer them.

# How the two witnesses fail (this is the key to the task)
- ASR hears sounds. When it is wrong it substitutes a sound-alike word, name or number that still forms a fluent sentence, drops words, cuts a sentence short or invents a fragment. A fluent ASR sentence is therefore NOT evidence that ASR is right.
- OCR reads shapes. When it is wrong it swaps one look-alike glyph, adds stray symbols, letters or digits, or loses characters at an edge or when a long caption is shown in several pieces. An OCR slip turns a character into one that LOOKS alike and usually breaks the word or name; it does not turn one fluent word into a different fluent word with a different SOUND.
- "ON SCREEN" may list several pieces of one caption, in time order.

# Work through each CHECK line
1. Align ASR and ON SCREEN and list the exact spans where they differ.
2. For each span decide: ASR sound-alike error, OCR look-alike glyph error, or an edge / cut effect. Spans that sound alike point at ASR; spans that look alike point at OCR.
3. Check it against the neighbouring lines, the known names below and what makes sense in the scene: who speaks, to whom, about what.
4. Write the final line from the correct parts. Keep ASR's punctuation style. Never add words that are in neither witness (a name from the glossary is the only exception). If NOW is already right, return it unchanged.
5. If a line is on-screen text that is not dialogue (logo, interface, noise), return the line number with an empty text.

# Hard rules (the answer is machine-checked)
- Reply with one line per CHECK line: `NUMBER|final text`. Keep the numbers. Plain text only: no markdown, no table, no explanation, no code fence.
- Never merge, split, reorder, add or delete lines. Never put a line break inside a line.
- Do not translate. Do not rewrite style.
"""


def build_source_check_prompt(rows: List[SourceRow], *, source_language: str = '', glossary: str = '') -> str:
    src = source_language or 'the original language'
    doubts = [r for r in rows if r.doubt]
    parts = [SOURCE_RULES.replace('ORIGINAL-language', f'ORIGINAL-language ({src})').rstrip()]
    if glossary.strip():
        parts.append('# Known names and terms (use exactly these spellings)\n' + glossary.strip())
    context = "\n".join(f'[{r.line}] {r.text.strip()}' for r in rows if r.text.strip())
    parts.append('# Whole script, in story order (context)\n' + context)
    blocks = []
    for r in doubts:
        lines = [f'[{r.line}] CHECK  {r.seconds:.1f}s']
        if r.asr:
            lines.append(f'ASR: {r.asr.strip()}')
        if r.ocr:
            lines.append('ON SCREEN: ' + '  |  '.join(t.strip() for t in r.ocr))
        else:
            lines.append('ON SCREEN: (nothing read)')
        lines.append(f'NOW: {r.text.strip()}')
        if r.suggest:
            lines.append(f'AUTOMATIC SUGGESTION (not trusted): {r.suggest.strip()}')
        blocks.append("\n".join(lines))
    parts.append(f'# Lines to decide ({len(doubts)})\n\n' + "\n\n".join(blocks))
    parts.append(f'Now answer with the {len(doubts)} lines `NUMBER|final text`.')
    return "\n\n".join(parts) + "\n"


_LINE = re.compile(r'^\s*[*_`>#\-\s]*\[?(\d{1,6})\]?\s*[*_`]*\s*[|｜]\s*(.*?)\s*$')


def _clean_cell(text: str) -> str:
    return text.strip().strip('`').strip()


def parse_glossary_line(line: str) -> Optional[Dict]:
    line = line.strip().lstrip('-*• ').strip()
    m = re.match(r'^(.+?)\s*(?:=>|->|=|＝|：|:)\s*(.+)$', line)
    if not m:
        return None
    src = _clean_cell(m.group(1))
    targets = [_clean_cell(x) for x in re.split(r'\s*[|｜]\s*', m.group(2)) if _clean_cell(x)]
    if not src or not targets:
        return None
    return {'source': src, 'targets': targets}


def parse_reply(reply: str, expected: List[int]) -> ParsedReply:
    """Read `NUMBER|text` lines (tolerating code fences, bullets and bold) and an optional glossary."""
    res = ParsedReply()
    text = re.sub(r'```[a-zA-Z]*', '', reply or '').replace('\r', '')
    glossary_part = ''
    if GLOSSARY_MARK in text:
        text, glossary_part = text.split(GLOSSARY_MARK, 1)
    wanted = set(expected)
    for raw in text.split('\n'):
        m = _LINE.match(raw)
        if not m:
            continue
        n, body = int(m.group(1)), m.group(2).strip().strip('*').strip()
        if n not in wanted:
            res.unknown.append(n)
            continue
        if n in res.texts or n in res.empty:
            res.duplicate.append(n)
            continue
        if not body:
            res.empty.append(n)
            continue
        res.texts[n] = body
    res.missing = [n for n in expected if n not in res.texts and n not in res.empty]
    for raw in glossary_part.split('\n'):
        g = parse_glossary_line(raw)
        if g:
            res.glossary.append(g)
    return res


def changed_lines(rows: List[ReviewRow], parsed: ParsedReply) -> List[int]:
    cur = {r.line: r.text.strip() for r in rows}
    return [n for n, t in parsed.texts.items() if t.strip() != cur.get(n, '')]
