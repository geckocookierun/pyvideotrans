"""Read the burned-in captions with a vision language model.

The on-device OCR (``hardsub_ocr``) is good at *finding* captions and timing them, but it reads
shapes without understanding them: a stylised, outlined font turns 齐 into 济 in frame after frame,
and no amount of voting between frames fixes a mistake the engine makes every time. A vision model
sees the strip of the picture as a person does and reads the line as a sentence.

One image per caption (the middle frame of the segment, cropped to the caption line) is sent, so the
cost is the number of captions, not the number of frames. The answer only *replaces* the OCR text when
it plainly describes the same caption; the fusion step still checks it against speech recognition.
"""
import base64
import json
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from videotrans.util.hardsub_ocr import OcrSegment, normalize, similarity

DEFAULT_MODEL = '~google/gemini-flash-latest'
BATCH = 10
MIN_AGREEMENT = 0.5            # the model's reading must resemble the OCR reading of the same caption

PROMPT = """You read burned-in subtitles. Each image below is a crop of one video frame showing the caption line;
its id is printed just before it. {language}

For every image copy the caption text EXACTLY as it is drawn:
- the caption is the large, usually outlined text in one or two lines; ignore scenery, logos, watermarks and game or app interface;
- keep the characters, punctuation and spacing as shown; do not translate, correct, complete or add anything;
- a glyph you cannot make out is better skipped than guessed; if the image holds no caption, answer an empty text.
{terms}
Reply with exactly one JSON array and nothing else:
[{{"id": 1, "text": "<caption text>"}}]"""


def _message(crops: Sequence[Tuple[int, bytes]], language: str, terms: Sequence[str]) -> List[Dict]:
    note_lang = f'The caption language is {language}.' if language else ''
    note_terms = ('Names and terms of this series (use these spellings when the picture shows them): '
                  + '; '.join(terms) + '\n') if terms else ''
    content: List[Dict] = [{'type': 'text', 'text': PROMPT.format(language=note_lang, terms=note_terms)}]
    for ident, data in crops:
        content.append({'type': 'text', 'text': f'id {ident}:'})
        content.append({'type': 'image_url',
                        'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(data).decode('ascii')}})
    return [{'role': 'user', 'content': content}]


def parse_answer(raw: str) -> Dict[int, str]:
    raw = re.sub(r'<think>.*?</think>', '', raw or '', flags=re.S | re.I)
    start, end = raw.find('['), raw.rfind(']')
    items = []
    if 0 <= start < end:
        try:
            items = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            items = []
    if not items:
        for m in re.finditer(r'\{[^{}]*\}', raw):
            try:
                items.append(json.loads(m.group(0)))
            except json.JSONDecodeError:
                continue
    out: Dict[int, str] = {}
    for it in items:
        if isinstance(it, dict) and isinstance(it.get('text', ''), str):
            try:
                out[int(it['id'])] = re.sub(r'\s+', ' ', it['text']).strip()
            except (KeyError, TypeError, ValueError):
                continue
    return out


def read_crops(crops: Sequence[Tuple[int, bytes]], chat: Callable[[List[Dict]], str], *,
               language: str = '', terms: Sequence[str] = (), batch: int = BATCH,
               should_stop: Optional[Callable[[], bool]] = None,
               progress: Optional[Callable[[int, int], None]] = None) -> Dict[int, str]:
    """``chat(messages) -> reply text``. Returns {id: text} for the images the model answered."""
    out: Dict[int, str] = {}
    for off in range(0, len(crops), batch):
        if should_stop and should_stop():
            break
        chunk = list(crops[off:off + batch])
        got = parse_answer(chat(_message(chunk, language, terms)))
        out.update({i: t for i, t in got.items() if i in {c[0] for c in chunk}})
        if progress:
            progress(min(off + batch, len(crops)), len(crops))
    return out


def apply_readings(segments: Sequence[OcrSegment], readings: Dict[int, str]) -> int:
    """Put the model's text first among a segment's spellings. Returns how many segments changed text."""
    changed = 0
    for i, seg in enumerate(segments):
        text = readings.get(i, '')
        if not normalize(text):
            continue
        # a model that wandered off to the scenery must not replace a caption the OCR read well
        if normalize(seg.text) and similarity(text, seg.text) < MIN_AGREEMENT:
            continue
        frames = sum(n for _t, n in seg.variants) or 1
        if normalize(text) != normalize(seg.text):
            changed += 1
        seg.variants = [(text, frames + 1)] + [v for v in seg.variants if v[0] != text]
        seg.text = text
    return changed


def openrouter_chat(model: str, api_key: str, *, base_url: str = 'https://openrouter.ai/api/v1',
                    timeout: float = 180.0) -> Callable[[List[Dict]], str]:
    """A ``chat`` function for ``read_crops`` that talks to OpenRouter (or any OpenAI compatible endpoint)."""
    def chat(messages: List[Dict]) -> str:
        from openai import OpenAI
        client = OpenAI(api_key=api_key, base_url=base_url, max_retries=2, timeout=timeout)
        reply = client.chat.completions.create(model=model, messages=messages, temperature=0, max_tokens=4096)
        return (reply.choices[0].message.content or '') if reply.choices else ''
    return chat


def crop_files(segments: Sequence[OcrSegment], frame_files: Sequence[Path], step_ms: int) -> List[Tuple[int, bytes]]:
    """The middle frame of every segment, as png bytes."""
    out: List[Tuple[int, bytes]] = []
    for i, seg in enumerate(segments):
        index = int(((seg.start_ms + seg.end_ms) / 2 - step_ms / 2) // step_ms)
        index = max(0, min(len(frame_files) - 1, index))
        try:
            out.append((i, Path(frame_files[index]).read_bytes()))
        except OSError:
            continue
    return out
