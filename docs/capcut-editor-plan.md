# CapCut-style editor: plan

Status: agreed 2026-11-20, not started.

## Decisions (confirmed)
- Scope: all 5 phases, including a timeline where each clip can be selected and edited.
- The old main window is **replaced**, no "Classic mode". Safety comes from working on a git branch and
  deleting the old UI only after the parity checklist below is ticked.
- Primary use: one video at a time, edited carefully. Several files are still accepted (media pool),
  the editor opens one, and "Process all" runs the automatic pipeline on the rest with the same settings.
- Look: CapCut (dark, icon rail on the left, cyan accent).
- Out of scope: `cli.py`, `webui.py`, and the pipeline stages (`videotrans/task/*`) keep working unchanged.

## Target layout

```
┌ Home | Project ▾ | episode ▾                          Settings  [Export] ┐
├────────┬───────────────────────────┬───────────────────────┤
│ Media  │ Player: video + live      │ Properties of the     │
│ Captions│ captions / texts / cover │ selected clip         │
│ Audio  │ ▶ 00:12 / 06:23   16:9    │ (caption, voice,      │
│ Text   │                           │  text, bgm, video)    │
│ Effects│                           │                       │
│ Tools  │                           │                       │
├────────┴───────────────────────────┴───────────────────────┤
│ ↶ ↷ Split Delete Zoom  | Timeline                           │
│ Video · Original audio · Captions src · Captions target ·   │
│ Voice-over · BGM · Text · Effects                            │
└──────────────────────────────────────────────────────────────┘
```

## Where today's features go
- **Media**: select video/audio, folder, episodes of the project, output folder lives in Export.
- **Captions**: speech recognition (service, model, language, LLM correction, second pass, speakers,
  punctuation, import SRT), translation (channel, target language, send SRT, narration mode),
  glossary / project, external AI review (copy / paste).
- **Audio**: TTS service, voice, speed / volume / pitch, listen, voice clone, background music,
  vocal/BGM separation, original volume, loop BGM, TTS speed-up, slow video.
- **Text**: quick text, subtitle style, floating channel name.
- **Effects**: logo, cover of source hard subtitles, hard vs soft subtitles.
- **Tools**: the 15 standalone tools as cards (convert, merge, separate, watermark ...).
- **Settings**: the ~51 provider dialogs (translate 26, TTS 16, STT 9) in one dialog with tabs and search.
  The existing per-provider dialogs are reused as the tab pages.
- **Export**: folder, MP4 only, SRT output, auto shutdown, clear output, codec.
- **Home**: list of projects, created from templates (the old "modes").

## Architecture
New package `videotrans/editor/`:
- `shell.py` main window, splitters, rail. `theme.py` CapCut palette.
- `state.py` EditorState: project, active episode, selection, playhead (Qt signals; single source of truth).
- `project_store.py` project file: episodes, settings snapshot, glossary link (extends `util/project_glossary.py`).
- `panels/` media, captions, audio, text, effects, tools. `inspector/` one inspector per clip kind.
- `player.py` QMediaPlayer plus an overlay painter (captions, texts, cover mask, logo).
- `timeline/model.py` tracks and clips, `view.py` painting / zoom / snapping, `commands.py` undo-redo.
- `jobs.py` runs the existing pipeline stages as background jobs and reports progress inside the panel.
- `settings_dialog.py`, `export_dialog.py`, `home.py`.

Timeline model backed by the files the pipeline already writes (SRT stays the interchange format):
- Video: input video. Original audio: `vocal.wav` / source audio. BGM: `instrument.wav` or user file.
- Captions source / target: `{source_code}.srt`, `{target_code}.srt`. Paired by index, so split/merge acts on both (linked clips).
- Voice-over: per-cue wavs. Verified: `DubbingMixin._build_tts_queue` already caches each cue under an md5 of
  text + voice + rate + volume + pitch + tts type, so editing one caption only re-synthesises that cue.
- Text and effects: new JSON in `project.json` (quick text already uses the same fields).

## Phases
**0. Preparation.** Split `ui/en.py` and `ui/_setup_rows.py` into standalone panel widgets; one settings object
instead of widgets read directly; list every action in `mainwin/_actions_*`. Commit and branch first.
Done when: the old window works exactly as before, built from the new panels.

**1. New shell and re-organised features.** Rail, panels, inspector, export dialog, merged Settings and Tools.
No timeline yet; the Start button becomes "Auto captions → Translate → Dub" per panel with progress in the panel.
Done when: every item of the parity checklist is reachable in the new window.

**2. Player and read-only timeline.** Shared player with live overlays. Timeline built from pipeline output,
click a clip to seek and select, inspector edits a clip's text. The modal Edit dialogs are removed.
Done when: a full episode can be reviewed and fixed without leaving the window.

**3. Editable timeline.** Drag clip edges (ms precision, snapping), split, merge, delete, per-track volume,
text track, undo/redo, re-dub only changed cues, audio preview of the dub.
Risks: preview audio mixing (several players vs a rendered preview range), keeping source/target clips linked,
undo across long jobs.

**4. Home and projects.** Project file with episodes, glossary, settings and per-episode state; templates; Home screen.
Then delete the old window and its `_actions_*` code.

Rough size (estimates only): P0 days, P1 1-2 weeks, P2 ~2 weeks, P3 3+ weeks, P4 1-2 weeks.

## Parity checklist (must all exist before the old window is deleted)
Select video/audio; folder; clear output; save to; MP4 only; auto shutdown; STT service and model; LLM correction;
second STT pass; translate channel; source/target language; send SRT; narration mode; glossary and project;
TTS service / voice / listen; TTS speed-up; slow video; subtitle type (hard/soft); proxy; speed / volume / pitch;
separate vocal/BGM; re-embed BGM; keep original audio and volume; add BGM, loop, volume; subtitle style;
cover source hard subtitles and its position; logo (position, size, margin); floating channel name;
speaker identification and limit; punctuation fix; SRT output options; import SRT (spoken / target);
retry / restart; progress and queue; "extract subtitles only" mode; the 15 tools; all provider settings.

## Testing
pytest for the timeline model, commands (undo/redo) and project store; offscreen screenshot of each panel;
existing pipeline tests stay green; manual run of one real episode at the end of every phase.
