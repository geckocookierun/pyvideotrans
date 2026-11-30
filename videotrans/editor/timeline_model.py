"""Timeline data model: tracks, clips, linked editing and undo/redo.

The model is the in-editor truth for everything that can be edited by hand:

* ``cap_src``  source-language captions   (``{source}.srt``)
* ``cap_tgt``  translated captions        (``{target}.srt``) - this is what gets dubbed
* ``text``     quick text overlays        (stored in the project file)

``voice`` clips are derived from ``cap_tgt`` (one dubbed line per caption) and are
rebuilt after each change. ``video``/``orig``/``vocal``/``music``/``bgm`` hold a single media bar each.

The sound of the video starts *inside* the video, like in CapCut. ``audio_state`` says where it lives:

* ``video``      nothing but the video track; its own sound is the video's volume
* ``extracted``  the sound has its own ``orig`` track and the video itself is silent
* ``separated``  the sound is split into a ``vocal`` and a ``music`` track

Source and target captions that came from the same cue share ``link``, so moving,
resizing, splitting, merging or deleting one does the same to the other.
"""
import copy
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from PySide6.QtCore import QObject, Signal

MIN_CLIP_MS = 100
VOICE_ID_BASE = 1_000_000

# top -> bottom, like CapCut (overlays above the picture, audio below)
TRACK_ORDER = ['text', 'cap_tgt', 'cap_src', 'video', 'voice', 'orig', 'vocal', 'music', 'bgm']
AUDIO_TRACKS = ('voice', 'orig', 'vocal', 'music', 'bgm')
AUDIO_STATES = ('video', 'extracted', 'separated')
EDITABLE = {'text', 'cap_tgt', 'cap_src'}
CAPTION_TRACKS = ('cap_src', 'cap_tgt')
UNDO_LIMIT = 200


@dataclass
class Clip:
    id: int
    track: str
    start: int
    end: int
    text: str = ''
    link: int = 0
    data: dict = field(default_factory=dict)

    @property
    def duration(self) -> int:
        return self.end - self.start


@dataclass
class Track:
    kind: str
    label: str
    clips: List[Clip] = field(default_factory=list)
    volume: float = 1.0
    muted: bool = False

    @property
    def editable(self) -> bool:
        return self.kind in EDITABLE


_CJK = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]')


def join_text(a: str, b: str) -> str:
    a, b = (a or '').strip(), (b or '').strip()
    if not a or not b:
        return a or b
    return a + ('' if _CJK.search(a[-1:]) and _CJK.search(b[:1]) else ' ') + b


_BREAK_MARKS = '，。、；：！？,.;:!?…—'


def split_text(text: str, ratio: float):
    """Cut ``text`` at about ``ratio`` of its length, at the nearest natural break.

    Punctuation is the best break, then a space; only when neither is near is the text cut
    in the middle of a word (CJK has no spaces, so it relies on punctuation).
    """
    text = (text or '').strip()
    if len(text) < 2:
        return text, ''
    cut = min(len(text) - 1, max(1, int(round(len(text) * ratio))))
    window = max(3, len(text) // 3)
    best, best_score = None, None
    for pos in range(1, len(text)):
        dist = abs(pos - cut)
        if dist > window:
            continue
        if text[pos - 1] in _BREAK_MARKS:
            score = dist * 0.5                 # after punctuation: the most natural break
        elif text[pos - 1] == ' ' or text[pos] == ' ':
            score = dist
        else:
            continue
        if best_score is None or score < best_score:
            best, best_score = pos, score
    if best is None:
        best = cut
    return text[:best].strip(), text[best:].strip()


def split_index(text: str, index: int):
    """Cut exactly at a character index chosen by the user (caret position)."""
    return text[:index].strip(), text[index:].strip()


def ms_to_srt(ms: int) -> str:
    ms = max(0, int(ms))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'


class TimelineModel(QObject):
    changed = Signal()                 # any structural / text / timing change
    selectionChanged = Signal(int)     # selected clip id, 0 = none
    undoChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tracks: Dict[str, Track] = {
            'text': Track('text', 'Text'),
            'cap_tgt': Track('cap_tgt', 'Captions'),
            'cap_src': Track('cap_src', 'Source captions'),
            'video': Track('video', 'Video'),
            'voice': Track('voice', 'Voice-over'),
            'orig': Track('orig', 'Original audio'),
            'vocal': Track('vocal', 'Vocals'),
            'music': Track('music', 'Music'),
            'bgm': Track('bgm', 'BGM'),
        }
        self.audio_state = 'video'
        self.voice_ready = False       # the voice-over only exists once it has been generated
        self.video_ms = 0
        self.linked = True
        self._next_id = 1
        self._next_link = 1
        self.selected = 0
        self._undo: List[dict] = []
        self._redo: List[dict] = []
        self.dirty = False

    # ------------------------------------------------------------------ basics
    @property
    def duration(self) -> int:
        end = self.video_ms
        for t in self.tracks.values():
            if t.clips:
                end = max(end, t.clips[-1].end if t.kind != 'voice' else max(c.end for c in t.clips))
        return max(end, 1000)

    def _new_id(self) -> int:
        i = self._next_id
        self._next_id += 1
        return i

    def _new_link(self) -> int:
        i = self._next_link
        self._next_link += 1
        return i

    def clip(self, cid: int) -> Optional[Clip]:
        for t in self.tracks.values():
            for c in t.clips:
                if c.id == cid:
                    return c
        return None

    def selected_clip(self) -> Optional[Clip]:
        return self.clip(self.selected) if self.selected else None

    def neighbours(self, c: Clip):
        clips = self.tracks[c.track].clips
        i = clips.index(c)
        return (clips[i - 1] if i > 0 else None), (clips[i + 1] if i + 1 < len(clips) else None)

    def clip_at(self, track: str, ms: int) -> Optional[Clip]:
        for c in self.tracks[track].clips:
            if c.start <= ms < c.end:
                return c
        return None

    def partners(self, c: Clip) -> List[Clip]:
        """Clips on the other caption track that share ``c``'s link."""
        if not self.linked or not c.link or c.track not in CAPTION_TRACKS:
            return []
        other = 'cap_src' if c.track == 'cap_tgt' else 'cap_tgt'
        return [x for x in self.tracks[other].clips if x.link == c.link]

    def caption_at(self, ms: int, prefer: str = 'cap_tgt') -> str:
        """Caption shown on the video. Once a translation exists, only that language is shown
        (never fall back to the original, which looked like the two languages taking turns)."""
        if self.tracks['cap_tgt'].clips:
            c = self.clip_at('cap_tgt', ms)
            return c.text if c and c.text.strip() else ''
        c = self.clip_at('cap_src', ms)
        return c.text if c and c.text.strip() else ''

    def _sort(self, track: str):
        self.tracks[track].clips.sort(key=lambda c: (c.start, c.end, c.id))

    # ---------------------------------------------------------------- selection
    def select(self, cid: int):
        if cid != self.selected:
            self.selected = cid
            self.selectionChanged.emit(cid)

    # --------------------------------------------------------------------- load
    def set_video(self, duration_ms: int):
        self.video_ms = max(0, int(duration_ms))
        t = self.tracks['video']
        t.clips = [Clip(self._new_id(), 'video', 0, self.video_ms, 'Video')] if self.video_ms else []
        self.changed.emit()

    def set_media_bar(self, kind: str, label: str, duration_ms: int):
        """Single-bar audio track (orig / bgm)."""
        t = self.tracks[kind]
        t.clips = [Clip(self._new_id(), kind, 0, int(duration_ms), label)] if duration_ms else []
        self.changed.emit()

    # ------------------------------------------------------------------- sound
    def source_sound(self) -> List[str]:
        """The tracks that carry the video's own sound in the current state."""
        return {'video': ['video'], 'extracted': ['orig'], 'separated': ['vocal', 'music']}.get(self.audio_state, ['video'])

    def is_silent(self, kind: str) -> bool:
        """True when ``kind`` makes no sound (muted, or the video after its sound was moved to its own track)."""
        t = self.tracks[kind]
        if kind == 'video':
            return self.audio_state != 'video' or t.muted
        return t.muted

    def layers(self, voice_ready: bool = False) -> List[dict]:
        """Everything that is heard, with its volume: ``[{kind, volume}]``.

        Muted and missing tracks are left out; the voice-over only counts once it has been generated."""
        out = []
        for kind in self.source_sound() + ['bgm', 'voice']:
            t = self.tracks[kind]
            if kind == 'voice':
                if not voice_ready:
                    continue
            elif kind != 'video' and not t.clips:
                continue
            if self.is_silent(kind):
                continue
            out.append({'kind': kind, 'volume': float(t.volume)})
        return out

    def clear_all(self):
        for t in self.tracks.values():
            t.clips = []
            t.volume = 1.0
            t.muted = False
        self.audio_state = 'video'
        self.voice_ready = False
        self.video_ms = 0
        self.selected = 0
        self._undo.clear()
        self._redo.clear()
        self.dirty = False
        self.undoChanged.emit()
        self.selectionChanged.emit(0)
        self.changed.emit()

    def load_cues(self, kind: str, cues: List[dict]):
        """Replace a caption track from ``[{start_time,end_time,text}]`` (ms)."""
        assert kind in CAPTION_TRACKS
        t = self.tracks[kind]
        new = [Clip(self._new_id(), kind, int(cue['start_time']), int(cue['end_time']),
                    str(cue.get('text', '')), 0) for cue in cues]
        t.clips = new
        self._sort(kind)
        self._auto_link()
        self._sync_voice()
        self._reset_history()
        self.changed.emit()

    def replace_cues(self, kind: str, cues: List[dict]) -> List[int]:
        """Swap a caption track for ``[{start,end,text}]`` (ms) in one undo step. Returns the new clip ids."""
        assert kind in CAPTION_TRACKS
        self.checkpoint()
        t = self.tracks[kind]
        t.clips = [Clip(self._new_id(), kind, int(c['start']), int(c['end']), str(c.get('text', '')), 0) for c in cues]
        self._sort(kind)
        self._auto_link()
        self.selected = 0
        self.selectionChanged.emit(0)
        self._commit()
        return [c.id for c in t.clips]

    def _auto_link(self):
        """Pair source/target by index when both tracks have the same cue count."""
        s, t = self.tracks['cap_src'].clips, self.tracks['cap_tgt'].clips
        if s and len(s) == len(t):
            for a, b in zip(s, t):
                a.link = b.link = self._new_link()
        else:
            for c in s + t:
                c.link = self._new_link()

    def _reset_history(self):
        self._undo.clear()
        self._redo.clear()
        self.dirty = False
        self.undoChanged.emit()

    def load_texts(self, overlays: List[dict]):
        """``overlays`` use seconds (TextOverlay.to_dict)."""
        t = self.tracks['text']
        t.clips = []
        for o in overlays:
            d = dict(o)
            start, end = int(round(float(d.pop('start', 0)) * 1000)), int(round(float(d.pop('end', 3)) * 1000))
            text = str(d.pop('text', ''))
            t.clips.append(Clip(self._new_id(), 'text', start, max(end, start + MIN_CLIP_MS), text,
                                self._new_link(), d))
        self._sort('text')
        self.changed.emit()

    def text_overlays(self) -> List[dict]:
        out = []
        for c in self.tracks['text'].clips:
            d = dict(c.data)
            d.update(text=c.text, start=c.start / 1000.0, end=c.end / 1000.0)
            out.append(d)
        return out

    # ------------------------------------------------------------------- export
    def to_cues(self, kind: str) -> List[dict]:
        out = []
        for c in self.tracks[kind].clips:
            if not c.text.strip():
                continue
            out.append({'line': len(out) + 1, 'start_time': c.start, 'end_time': c.end,
                        'startraw': ms_to_srt(c.start), 'endraw': ms_to_srt(c.end),
                        'text': c.text.strip()})
        return out

    def to_srt(self, kind: str) -> str:
        parts = []
        for cue in self.to_cues(kind):
            parts.append(f"{cue['line']}\n{cue['startraw']} --> {cue['endraw']}\n{cue['text']}")
        return '\n\n'.join(parts) + ('\n' if parts else '')

    # ------------------------------------------------------------------ history
    def _state(self) -> dict:
        return {
            'tracks': {k: copy.deepcopy(self.tracks[k].clips) for k in EDITABLE},
            'next_id': self._next_id, 'next_link': self._next_link, 'selected': self.selected,
        }

    def _restore(self, st: dict):
        for k, clips in st['tracks'].items():
            self.tracks[k].clips = copy.deepcopy(clips)
        self._next_id, self._next_link = st['next_id'], st['next_link']
        self._sync_voice()
        self.selected = st['selected'] if self.clip(st['selected']) else 0
        self.selectionChanged.emit(self.selected)
        self.changed.emit()

    @staticmethod
    def _same(a: dict, b: dict) -> bool:
        for k in EDITABLE:
            x, y = a['tracks'][k], b['tracks'][k]
            if len(x) != len(y):
                return False
            for p, q in zip(x, y):
                if (p.id, p.start, p.end, p.text, p.link, p.data) != (q.id, q.start, q.end, q.text, q.link, q.data):
                    return False
        return True

    def checkpoint(self):
        """Remember the current state so the next change can be undone."""
        self._undo.append(self._state())
        if len(self._undo) > UNDO_LIMIT:
            self._undo.pop(0)
        self._redo.clear()
        self.undoChanged.emit()

    def drop_checkpoint_if_unchanged(self):
        if self._undo and self._same(self._undo[-1], self._state()):
            self._undo.pop()
            self.undoChanged.emit()
        else:
            self.dirty = True

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self):
        if not self._undo:
            return
        self._redo.append(self._state())
        self._restore(self._undo.pop())
        self.dirty = True
        self.undoChanged.emit()

    def redo(self):
        if not self._redo:
            return
        self._undo.append(self._state())
        self._restore(self._redo.pop())
        self.dirty = True
        self.undoChanged.emit()

    def _commit(self):
        self.dirty = True
        self._sync_voice()
        self.changed.emit()

    # ---------------------------------------------------------------- voice-over
    def _sync_voice(self):
        v = self.tracks['voice']
        v.clips = [Clip(VOICE_ID_BASE + c.id, 'voice', c.start, c.end, c.text, c.link, {'of': c.id})
                   for c in self.tracks['cap_tgt'].clips if c.text.strip()] if self.voice_ready else []

    def set_voice_ready(self, ready: bool):
        """Show the voice-over track only once a dub exists (nothing is shown before it is generated)."""
        ready = bool(ready)
        if ready == self.voice_ready:
            return
        self.voice_ready = ready
        if self.selected and self.selected >= VOICE_ID_BASE and not ready:
            self.selected = 0
            self.selectionChanged.emit(0)
        self._sync_voice()
        self.changed.emit()

    def resolve(self, cid: int) -> Optional[Clip]:
        """Voice clips resolve to the caption they were dubbed from."""
        c = self.clip(cid)
        if c and c.track == 'voice':
            return self.clip(c.data.get('of', 0))
        return c

    # ------------------------------------------------------------------ editing
    def _limits(self, c: Clip):
        """(lo, hi) the clip's start/end may span without crossing its neighbours."""
        if c.track == 'text':
            return 0, max(self.duration, c.end) + 600_000
        prev, nxt = self.neighbours(c)
        lo = prev.end if prev and prev.end <= c.start else 0
        hi = nxt.start if nxt and nxt.start >= c.end else 10 ** 9
        return lo, hi

    def _targets(self, c: Clip) -> List[Clip]:
        return [c] + self.partners(c)

    def set_range(self, cid: int, start: int, end: int) -> bool:
        c = self.clip(cid)
        if not c or c.track not in EDITABLE:
            return False
        lo, hi = self._limits(c)
        start, end = max(lo, int(start)), min(hi, int(end))
        if end - start < MIN_CLIP_MS:
            return False
        ds, de = start - c.start, end - c.end
        if ds == 0 and de == 0:
            return False
        c.start, c.end = start, end
        tracks = {c.track}
        for p in self.partners(c):
            plo, phi = self._limits(p)
            ps, pe = max(plo, p.start + ds), min(phi, p.end + de)
            if pe - ps >= MIN_CLIP_MS:
                p.start, p.end = ps, pe
                tracks.add(p.track)
        for k in tracks:
            self._sort(k)
        self._commit()
        return True

    def move_clip(self, cid: int, new_start: int) -> bool:
        c = self.clip(cid)
        if not c or c.track not in EDITABLE:
            return False
        group = self._targets(c)
        dmin, dmax = -10 ** 9, 10 ** 9
        for x in group:
            lo, hi = self._limits(x)
            dmin, dmax = max(dmin, lo - x.start), min(dmax, hi - x.end)
        delta = max(dmin, min(int(new_start) - c.start, dmax))
        if delta == 0:
            return False
        for x in group:
            x.start += delta
            x.end += delta
        for k in {x.track for x in group}:
            self._sort(k)
        self._commit()
        return True

    def resize_edge(self, cid: int, edge: str, ms: int) -> bool:
        c = self.clip(cid)
        if not c or c.track not in EDITABLE:
            return False
        if edge == 'l':
            return self.set_range(cid, min(int(ms), c.end - MIN_CLIP_MS), c.end)
        return self.set_range(cid, c.start, max(int(ms), c.start + MIN_CLIP_MS))

    def set_text(self, cid: int, text: str) -> bool:
        c = self.resolve(cid)
        if not c or c.text == text:
            return False
        c.text = text
        self._commit()
        return True

    def set_data(self, cid: int, **kw) -> bool:
        c = self.clip(cid)
        if not c:
            return False
        before = dict(c.data)
        c.data.update(kw)
        if c.data == before:
            return False
        self._commit()
        return True

    def split(self, cid: int, at: int, text_at: Optional[int] = None) -> int:
        """Split a clip at ``at`` (ms). Returns the id of the new right half, 0 if impossible.

        ``text_at`` is an exact character index in the clip's own text (the caret); linked captions
        on the other track are cut at the matching proportion.
        """
        c = self.resolve(cid)
        if not c or c.track not in EDITABLE:
            return 0
        if not (c.start + MIN_CLIP_MS <= at <= c.end - MIN_CLIP_MS):
            return 0
        new_link = self._new_link() if c.link else 0
        ratio = (at - c.start) / max(1, c.duration)
        if text_at is not None and 0 < text_at < len(c.text) and c.track != 'text':
            ratio = text_at / len(c.text)
        else:
            text_at = None
        right_id = 0
        for x in self._targets(c):
            if not (x.start + MIN_CLIP_MS <= at <= x.end - MIN_CLIP_MS):
                continue
            if x.track == 'text':
                left, right = x.text, x.text
            elif x is c and text_at is not None:
                left, right = split_index(x.text, text_at)
            else:
                left, right = split_text(x.text, ratio)
            nc = Clip(self._new_id(), x.track, at, x.end, right, new_link if x.track != 'text' else self._new_link(),
                      copy.deepcopy(x.data))
            x.end, x.text = at, left
            self.tracks[x.track].clips.append(nc)
            self._sort(x.track)
            if x is c:
                right_id = nc.id
        self._commit()
        return right_id

    def split_all(self, at: int) -> int:
        """Cut every caption / text clip that spans ``at`` (CapCut: nothing selected = cut all tracks).

        Linked source/target captions are cut together by ``split``. Returns how many clips were cut.
        """
        cut = 0
        for track in ('text', 'cap_tgt', 'cap_src'):
            for c in list(self.tracks[track].clips):
                if c.start + MIN_CLIP_MS <= at <= c.end - MIN_CLIP_MS and self.split(c.id, at):
                    cut += 1
        return cut

    def merge_next(self, cid: int) -> bool:
        c = self.resolve(cid)
        if not c or c.track not in EDITABLE or c.track == 'text':
            return False
        group = self._targets(c)
        pairs = []
        for x in group:
            _p, nxt = self.neighbours(x)
            if nxt is None:
                continue
            pairs.append((x, nxt))
        if not pairs:
            return False
        # linked tracks merge together only when their "next" cues are also paired
        if len(pairs) == 2 and pairs[0][1].link != pairs[1][1].link:
            pairs = [p for p in pairs if p[0] is c]
        for x, nxt in pairs:
            x.text = join_text(x.text, nxt.text)
            x.end = nxt.end
            self.tracks[x.track].clips.remove(nxt)
        self._commit()
        return True

    def delete(self, cid: int) -> bool:
        c = self.resolve(cid)
        if not c or c.track not in EDITABLE:
            return False
        for x in self._targets(c):
            self.tracks[x.track].clips.remove(x)
        self._commit()
        if self.selected and not self.clip(self.selected):
            self.select(0)
        return True

    def add_caption(self, track: str, at: int, duration: int = 2000, text: str = '') -> int:
        if track not in CAPTION_TRACKS:
            return 0
        t = self.tracks[track]
        end = at + duration
        for c in t.clips:                       # fit into the gap that holds ``at``
            if c.start <= at < c.end:
                at = c.end
                end = at + duration
        nxt = next((c for c in t.clips if c.start >= at), None)
        if nxt:
            end = min(end, nxt.start)
        if end - at < MIN_CLIP_MS:
            return 0
        link = self._new_link()
        c = Clip(self._new_id(), track, int(at), int(end), text, link)
        t.clips.append(c)
        self._sort(track)
        self._commit()
        return c.id

    def add_text(self, at: int, duration: int = 3000, text: str = 'Text', **data) -> int:
        d = {'vertical': False, 'x': 0.1, 'y': 0.1, 'size': 0.07, 'color': '#FFFFFF',
             'font': 'Arial', 'bold': True, 'outline': True}
        d.update(data)
        c = Clip(self._new_id(), 'text', int(at), int(at + duration), text, self._new_link(), d)
        self.tracks['text'].clips.append(c)
        self._sort('text')
        self._commit()
        return c.id

    def shift_all(self, track: str, delta_ms: int) -> bool:
        """Move every clip of a caption track (fixes a constant offset)."""
        t = self.tracks.get(track)
        if not t or not t.clips or track not in EDITABLE:
            return False
        delta = max(delta_ms, -t.clips[0].start)
        if delta == 0:
            return False
        for c in t.clips:
            c.start += delta
            c.end += delta
        self._commit()
        return True

    # -------------------------------------------------------------------- stats
    @staticmethod
    def chars_per_second(c: Clip) -> float:
        text = re.sub(r'\s+', '', c.text or '')
        return len(text) / max(0.1, c.duration / 1000.0)
