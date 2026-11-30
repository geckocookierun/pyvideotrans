"""The editor's separate steps: what each one needs, what it leaves behind, and the real export."""
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from videotrans.configure import config  # noqa: E402

config.init_run()

from videotrans.configure.excepts import VideoTransError  # noqa: E402
from videotrans.task import stage_job  # noqa: E402


def fake_trk(tmp_path, **kw):
    cfg = SimpleNamespace(source_sub=(tmp_path / 'en.srt').as_posix(), target_sub=(tmp_path / 'vi.srt').as_posix(),
                          cache_folder=(tmp_path / 'cache').as_posix(), target_dir=tmp_path.as_posix(),
                          novoice_mp4=(tmp_path / 'cache' / 'novoice.mp4').as_posix(),
                          target_wav=(tmp_path / 'cache' / 'target.wav').as_posix(),
                          target_wav_output=(tmp_path / 'vi.m4a').as_posix(), video_autorate=False)
    (tmp_path / 'cache').mkdir(exist_ok=True)
    calls = []
    trk = SimpleNamespace(cfg=cfg, should_trans=True, should_dubbing=True, calls=calls, inline_hardsub=False,
                          _exit=lambda: False, signal=lambda **k: None, source_srt_list=[],
                          prepare=lambda: calls.append('prepare'), recogn=lambda: calls.append('recogn'),
                          diariz=lambda: calls.append('diariz'), trans=lambda: calls.append('trans'),
                          dubbing=lambda: calls.append('dubbing'), align=lambda: calls.append('align'),
                          hardsub_check=lambda force=False: calls.append(f'hardsub:{force}'))
    for k, v in kw.items():
        setattr(trk, k, v)
    return trk


def test_retire_keeps_a_copy_and_removes_the_original(tmp_path):
    f = tmp_path / 'vi.srt'
    f.write_text('old', encoding='utf-8')
    copy = stage_job.retire(f.as_posix(), 'before-rerun')
    assert not f.exists() and Path(copy).read_text(encoding='utf-8') == 'old'
    assert stage_job.retire(f.as_posix(), 'x') is None


def test_recognize_starts_from_scratch_and_backs_up(tmp_path):
    trk = fake_trk(tmp_path)
    Path(trk.cfg.source_sub).write_text('old', encoding='utf-8')
    (tmp_path / 'ocr_fusion.json').write_text('{}', encoding='utf-8')
    stage_job._recognize(trk, {'redo': True})
    assert trk.calls == ['prepare', 'recogn', 'diariz']
    assert not Path(trk.cfg.source_sub).exists() and not (tmp_path / 'ocr_fusion.json').exists()
    assert len(list(tmp_path.glob('en.srt.before-rerun-*'))) == 1
    assert trk.inline_hardsub is False
    stage_job._recognize(trk, {'inline_ocr': True})
    assert trk.inline_hardsub is True


def test_ocr_needs_captions_and_runs_forced(tmp_path):
    trk = fake_trk(tmp_path)
    with pytest.raises(VideoTransError):
        stage_job._ocr(trk, {})
    Path(trk.cfg.source_sub).write_text('1\n00:00:00,000 --> 00:00:01,000\nhi\n', encoding='utf-8')
    stage_job._ocr(trk, {})
    assert trk.calls == ['hardsub:True'] and len(trk.source_srt_list) == 1


def test_translate_needs_source_and_replaces_the_old_translation(tmp_path):
    trk = fake_trk(tmp_path)
    with pytest.raises(VideoTransError):
        stage_job._translate(trk, {})
    Path(trk.cfg.source_sub).write_text('s', encoding='utf-8')
    Path(trk.cfg.target_sub).write_text('old', encoding='utf-8')
    stage_job._translate(trk, {})
    assert trk.calls == ['trans'] and not Path(trk.cfg.target_sub).exists()
    assert list(tmp_path.glob('vi.srt.before-rerun-*'))
    trk.should_trans = False
    with pytest.raises(VideoTransError):
        stage_job._translate(trk, {})


def test_voice_needs_a_voice_and_translated_captions(tmp_path):
    trk = fake_trk(tmp_path, should_dubbing=False)
    with pytest.raises(VideoTransError):
        stage_job._voice(trk, {})
    trk.should_dubbing = True
    with pytest.raises(VideoTransError):
        stage_job._voice(trk, {})


def test_voice_keeps_the_clean_voice_and_a_slowed_picture(tmp_path, monkeypatch):
    trk = fake_trk(tmp_path)
    trk.cfg.video_autorate = True
    Path(trk.cfg.target_sub).write_text('t', encoding='utf-8')
    monkeypatch.setattr(stage_job, 'ensure_novoice', lambda t, fresh=False: calls_nv.append(fresh))
    calls_nv = []

    def align():
        trk.calls.append('align')
        Path(trk.cfg.target_wav).write_bytes(b'voice')
        Path(trk.cfg.novoice_mp4).write_bytes(b'slow picture')

    trk.align = align
    import videotrans.util.help_ffmpeg as hf
    monkeypatch.setattr(hf, 'runffmpeg', lambda cmd, **k: Path(cmd[-1]).write_bytes(b'm4a'))
    monkeypatch.setattr(stage_job, 'level_voice', lambda src, dst: dst)
    out = stage_job._voice(trk, {})
    assert trk.calls == ['prepare', 'dubbing', 'align'] and calls_nv == [True]
    assert Path(stage_job.voice_file(trk)).read_bytes() == b'voice'
    assert (tmp_path / stage_job.ALIGNED_PICTURE).read_bytes() == b'slow picture'
    assert out == trk.cfg.target_wav_output and Path(out).is_file()


def test_run_step_rejects_unknown_steps():
    with pytest.raises(ValueError):
        stage_job.run_step('nope', {}, {'uuid': 'x'})


# ------------------------------------------------------------------ the real export
@pytest.fixture(scope='module')
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp('stage_media')
    clip = d / 'clip.mp4'
    r = subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'testsrc=size=320x180:rate=10:duration=6',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=6', '-shortest', '-pix_fmt', 'yuv420p',
                        clip.as_posix()], capture_output=True)
    if r.returncode:
        pytest.skip('ffmpeg missing')
    return clip


BASE_CFG = dict(source_language='English', target_language='Vietnamese', source_language_code='en',
                target_language_code='vi', app_mode='biaozhun', voice_role='No', subtitle_type=0, translate_type=0,
                recogn_type=0, tts_type=0, model_name='', is_separate=False, embed_bgm=False,
                keep_original_audio=False)


@pytest.fixture()
def episode(media, tmp_path):
    from videotrans.util.help_ffmpeg import format_video
    f = format_video(media.as_posix(), (tmp_path / 'out').as_posix())
    d = Path(f['target_dir'])
    d.mkdir(parents=True)
    (d / 'en.srt').write_text('1\n00:00:00,500 --> 00:00:02,000\nHello there\n\n2\n00:00:02,500 --> 00:00:04,000\nHow\n',
                              encoding='utf-8')
    (d / 'vi.srt').write_text('1\n00:00:00,500 --> 00:00:02,000\nXin chao\n\n2\n00:00:02,500 --> 00:00:04,000\nBan\n',
                              encoding='utf-8')
    yield f, d
    shutil.rmtree(Path(config.TEMP_DIR) / f['uuid'], ignore_errors=True)


def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,codec_name,width,height,r_frame_rate',
                        '-of', 'csv=p=0', path], capture_output=True, text=True)
    return r.stdout


def test_export_writes_video_audio_and_srt_files(episode):
    f, d = episode
    out = stage_job.run_step('export', BASE_CFG, f, {'name': 'final', 'out_dir': d.as_posix(), 'export_video': True,
                                                    'voice': False, 'audio_format': 'mp3', 'srt_source': True,
                                                    'srt_target': True})
    assert out == (d / 'final.mp4').as_posix()
    assert {'final.mp4', 'final.mp3', 'final.en.srt', 'final.vi.srt'} <= {p.name for p in d.iterdir()}
    assert 'video' in probe(out) and 'audio' in probe(out)
    assert not (d / 'clip.mp4').exists()               # the plain assembly is renamed, not duplicated


def test_export_resolution_frame_rate_and_soft_captions(episode):
    f, d = episode
    out = stage_job.run_step('export', BASE_CFG, f, {'name': 'small', 'out_dir': d.as_posix(), 'export_video': True,
                                                    'voice': False, 'subtitle_type': 2, 'resolution': '480p',
                                                    'fps': 5, 'quality': 'small'})
    info = probe(out)
    assert '5/1' in info and 'mov_text' in info and 'h264' in info
    # never upscaled: the clip is 180 px high
    assert ',180,' in info


def test_export_demands_a_voice_over_when_a_voice_is_chosen(episode):
    f, d = episode
    cfg = dict(BASE_CFG, voice_role='some voice')
    with pytest.raises(VideoTransError):
        stage_job.run_step('export', cfg, f, {'name': 'x', 'out_dir': d.as_posix(), 'voice': True})
    # muted on the timeline: the export goes on with the original sound
    out = stage_job.run_step('export', cfg, f, {'name': 'x', 'out_dir': d.as_posix(), 'voice': False})
    assert Path(out).is_file()


def test_export_uses_the_saved_voice_over_and_keeps_it_clean(episode):
    f, d = episode
    cfg = dict(BASE_CFG, voice_role='some voice')
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=880:duration=6', '-c:a', 'aac',
                    (d / 'vi.m4a').as_posix()], capture_output=True, check=True)
    before = (d / 'vi.m4a').read_bytes()
    out = stage_job.run_step('export', cfg, f, {'name': 'dubbed', 'out_dir': d.as_posix(), 'voice': True,
                                               'voice_volume': 0.5})
    assert Path(out).is_file() and 'audio' in probe(out)
    assert (d / 'vi.m4a').read_bytes() == before        # the timeline's voice-over file is never overwritten
    again = stage_job.run_step('export', cfg, f, {'name': 'dubbed2', 'out_dir': d.as_posix(), 'voice': True})
    assert Path(again).is_file()


# ---------------------------------------------------------------- sound: every track at its own volume
def level(path, start=0.0, dur=None):
    """(mean, max) volume in dB of the audio of ``path``."""
    cmd = ['ffmpeg', '-v', 'info', '-ss', str(start)] + (['-t', str(dur)] if dur else []) + \
          ['-i', str(path), '-vn', '-af', 'volumedetect', '-f', 'null', '-']
    err = subprocess.run(cmd, capture_output=True, text=True).stderr
    vals = {}
    for key in ('mean_volume', 'max_volume'):
        for line in err.splitlines():
            if key in line:
                vals[key] = float(line.split(key + ':')[1].split('dB')[0])
    return vals['mean_volume'], vals['max_volume']


def run_export(episode, layers, tmp_name, **extra):
    f, d = episode
    opts = {'name': tmp_name, 'out_dir': d.as_posix(), 'export_video': True, 'voice': False, 'layers': layers}
    opts.update(extra)
    return stage_job.run_step('export', BASE_CFG, f, opts)


def test_export_leaves_the_original_sound_alone_when_nothing_was_changed(episode, media):
    out = run_export(episode, [{'kind': 'video', 'volume': 1.0}], 'plain')
    assert abs(level(out)[0] - level(media)[0]) < 0.6


def test_export_follows_the_volume_the_user_dragged(episode, media):
    out = run_export(episode, [{'kind': 'video', 'volume': 0.5}], 'quiet')
    assert abs((level(out)[0] - level(media)[0]) - (-6.0)) < 0.8          # half the amplitude is -6 dB
    out = run_export(episode, [{'kind': 'orig', 'volume': 1.5}], 'loud')
    assert abs((level(out)[0] - level(media)[0]) - 3.5) < 0.8


def test_export_with_every_sound_muted_is_silent_not_broken(episode):
    out = run_export(episode, [], 'silent')
    assert 'video' in probe(out) and level(out)[1] < -60


def test_export_adds_the_music_as_loud_as_asked_and_can_repeat_it(episode, media, tmp_path):
    music = tmp_path / 'music.wav'
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=330:duration=2', music.as_posix()],
                   capture_output=True, check=True)
    layers = [{'kind': 'video', 'volume': 1.0}, {'kind': 'bgm', 'volume': 1.0}]
    once = run_export(episode, layers, 'once', bgm_path=music.as_posix(), bgm_loop=False)
    looped = run_export(episode, layers, 'looped', bgm_path=music.as_posix(), bgm_loop=True)
    # seconds 4-6: the video sound alone when the music has ended, video + music when it repeats
    alone, together = level(once, 4, 2)[0], level(looped, 4, 2)[0]
    assert together > alone + 1.5
    assert abs(alone - level(media, 4, 2)[0]) < 0.8                       # the music did not touch the original level
    assert abs(level(once, 0, 1.5)[0] - level(looped, 0, 1.5)[0]) < 0.3  # identical while the music plays


def test_export_uses_separated_stems_when_asked(episode, media):
    f, d = episode
    for name, hz in (('vocal.wav', 440), ('instrument.wav', 220)):
        subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', f'sine=frequency={hz}:duration=6', (d / name).as_posix()],
                       capture_output=True, check=True)
    both = run_export(episode, [{'kind': 'vocal', 'volume': 1.0}, {'kind': 'music', 'volume': 1.0}], 'both')
    music_only = run_export(episode, [{'kind': 'music', 'volume': 1.0}], 'music')
    assert level(both)[0] > level(music_only)[0] + 2


def test_separate_step_demands_both_stems(tmp_path):
    trk = fake_trk(tmp_path)
    trk.cfg.is_separate = False
    with pytest.raises(VideoTransError):
        stage_job._separate(trk, {})
    assert trk.cfg.is_separate is True and trk.calls == ['prepare']      # it asks the pipeline step to separate
    (tmp_path / 'vocal.wav').write_bytes(b'x' * 10)
    (tmp_path / 'instrument.wav').write_bytes(b'x' * 10)
    assert stage_job._separate(trk, {'redo': False}).endswith('instrument.wav')


def test_prepare_sound_decisions(tmp_path):
    trk = fake_trk(tmp_path, video_time=6000, video_info={'streams_audio': 1})
    trk.cfg.name = 'nofile.mp4'
    trk.cfg.keep_original_audio = trk.cfg.embed_bgm = True
    trk.cfg.background_music = 'x.mp3'
    # no track list: the old behaviour, nothing changes
    stage_job.prepare_sound(trk, {}, False)
    assert trk.cfg.keep_original_audio is True
    # the video sound at 100%, no voice-over: the soundtrack is passed through untouched
    trk.should_dubbing = True
    stage_job.prepare_sound(trk, {'layers': [{'kind': 'video', 'volume': 1.0}]}, False)
    assert trk.should_dubbing is False
    assert trk.cfg.keep_original_audio is False and trk.cfg.embed_bgm is False and trk.cfg.background_music == ''
    # the voice-over alone needs no mixing: its file goes through as it is
    trk.should_dubbing = True
    Path(trk.cfg.target_wav).write_bytes(b'wav')
    stage_job.prepare_sound(trk, {'layers': [{'kind': 'voice', 'volume': 0.5}]}, True)
    assert trk.should_dubbing is True and trk.cfg.target_wav.endswith('target.wav')


def test_level_voice_makes_a_quiet_dub_louder(tmp_path):
    quiet = tmp_path / 'quiet.wav'
    loud = tmp_path / 'loud.wav'
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                    '-af', 'volume=0.05', quiet.as_posix()], capture_output=True, check=True)
    stage_job.level_voice(quiet.as_posix(), loud.as_posix())
    assert loud.is_file() and loud.stat().st_size > 1000
    before, after = level(quiet, 0, 2)[0], level(loud, 0, 2)[0]
    assert after > before * 3


def test_separate_redo_deletes_old_stems(tmp_path, monkeypatch):
    trk = fake_trk(tmp_path)
    trk.cfg.vocal = (tmp_path / 'cache' / 'vocal.wav').as_posix()
    trk.cfg.instrument = (tmp_path / 'cache' / 'instrument.wav').as_posix()
    for p in (trk.cfg.vocal, trk.cfg.instrument,
              tmp_path / 'vocal.wav', tmp_path / 'instrument.wav'):
        Path(p).write_bytes(b'old')
    cleared = []

    def prepare():
        cleared.append(not Path(trk.cfg.vocal).exists() and not (tmp_path / 'vocal.wav').exists())
        Path(tmp_path / 'vocal.wav').write_bytes(b'new')
        Path(tmp_path / 'instrument.wav').write_bytes(b'new')

    trk.prepare = prepare
    stage_job._separate(trk, {'redo': True})
    assert cleared == [True]
