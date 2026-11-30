"""Round trip with an external AI (Gemini, ChatGPT...) on the translated captions of the timeline."""
from typing import Dict, List, Tuple

from videotrans.editor.timeline_model import TimelineModel
from videotrans.util.ai_review import ParsedReply, ReviewRow, SourceRow, changed_lines, parse_reply


def _source_for(model: TimelineModel, clip):
    """Original-language clip that belongs to a translated caption (same link, else most overlap)."""
    src = model.tracks['cap_src'].clips
    for s in src:
        if clip.link and s.link == clip.link:
            return s
    best, best_overlap = None, 0
    for s in src:
        overlap = min(s.end, clip.end) - max(s.start, clip.start)
        if overlap > best_overlap:
            best, best_overlap = s, overlap
    return best


def review_rows(model: TimelineModel) -> Tuple[List[ReviewRow], Dict[int, int]]:
    """Rows to send plus ``{line number: clip id}``. Lines are the 1-based position among all captions."""
    rows: List[ReviewRow] = []
    line_to_clip: Dict[int, int] = {}
    for i, c in enumerate(model.tracks['cap_tgt'].clips, start=1):
        text = ' '.join(c.text.split())
        if not text:
            continue                      # an emptied caption stays deleted
        s = _source_for(model, c)
        rows.append(ReviewRow(line=i, text=text, source=' '.join(s.text.split()) if s else '',
                              start_ms=c.start, end_ms=c.end))
        line_to_clip[i] = c.id
    return rows, line_to_clip


def plan_changes(rows: List[ReviewRow], reply: str) -> Tuple[ParsedReply, List[int]]:
    parsed = parse_reply(reply, [r.line for r in rows])
    return parsed, changed_lines(rows, parsed)


def apply_changes(model: TimelineModel, line_to_clip: Dict[int, int], parsed: ParsedReply,
                  changed: List[int]) -> List[int]:
    """Replace only the text of the changed captions (one undo step). Returns the changed clip ids."""
    ids = []
    model.checkpoint()
    for n in changed:
        cid = line_to_clip.get(n)
        if cid and model.set_text(cid, parsed.texts[n]):
            ids.append(cid)
    if not ids:
        model.drop_checkpoint_if_unchanged()
    return ids


def _same(a: str, b: str) -> bool:
    return ' '.join((a or '').split()) == ' '.join((b or '').split())


def source_rows(model: TimelineModel, fusion_rows: List[dict]) -> Tuple[List[SourceRow], Dict[int, int]]:
    """Original-language captions for the "check the doubtful lines" round trip.

    ``fusion_rows`` is what the on-screen caption check stored (``ocr_fusion.json``). A stored row is
    only trusted while the caption at that line still says what it said then, so edits that moved the
    lines around never attach the wrong evidence. Without any evidence every line is up for checking.
    """
    clips = [c for c in model.tracks['cap_src'].clips if ' '.join(c.text.split())]
    by_line = {int(r.get('line', 0)): r for r in fusion_rows or []}
    rows: List[SourceRow] = []
    line_to_clip: Dict[int, int] = {}
    seen_evidence = False
    for i, c in enumerate(model.tracks['cap_src'].clips, start=1):
        text = ' '.join(c.text.split())
        if not text:
            continue
        r = by_line.get(i)
        trusted = bool(r) and _same(r.get('final', ''), text)
        seen_evidence = seen_evidence or trusted
        rows.append(SourceRow(
            line=i, text=text, start_ms=c.start, end_ms=c.end,
            doubt=bool(trusted and (r.get('status') == 'uncertain' or r.get('suggest'))),
            asr=r.get('asr', '') if trusted else '', ocr=list(r.get('ocr', [])) if trusted else [],
            suggest=r.get('suggest', '') if trusted else ''))
        line_to_clip[i] = c.id
    if not seen_evidence:
        for r in rows:
            r.doubt = True
    return rows, line_to_clip


def plan_source_changes(rows: List[SourceRow], reply: str) -> Tuple[ParsedReply, List[int]]:
    doubts = [ReviewRow(line=r.line, text=r.text) for r in rows if r.doubt]
    parsed = parse_reply(reply, [r.line for r in doubts])
    return parsed, changed_lines(doubts, parsed)
