import pytest

from videotrans.util import project_glossary as pg


@pytest.fixture(autouse=True)
def tmp_projects(tmp_path, monkeypatch):
    monkeypatch.setattr(pg, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(pg, 'STATE_FILE', tmp_path / '_state.json')


def test_create_active_rename_delete():
    name = pg.create_project('Series: One')
    assert name == 'Series_ One' and pg.list_projects() == [name]
    with pytest.raises(FileExistsError):
        pg.create_project(name)
    pg.set_active(name)
    assert pg.get_active() == name
    new = pg.rename_project(name, 'Series Two')
    assert pg.get_active() == new and pg.list_projects() == [new]
    pg.delete_project(new)
    assert pg.list_projects() == [] and pg.get_active() == ''


def test_rank_targets_best_first_then_shorter():
    ranked = pg.rank_targets(['Liễu Bạch tiên sinh', 'Bạch', 'Liễu Bạch', 'Liễu Bạch tiên sinh quá dài hơn', 'Bạch'])
    # a lone syllable ("Bạch") carries no meaning, so it is not offered as a stand-in
    assert ranked == ['Liễu Bạch tiên sinh', 'Liễu Bạch']


def test_fragments_are_dropped_but_locked_terms_untouched():
    assert pg.is_fragment('Tâm') and pg.is_fragment('Ngạc')
    assert not pg.is_fragment('Công Chúa') and not pg.is_fragment('山')
    cleaned = pg._clean_term({'source': 'x', 'targets': ['Thiên Hung Tộc', 'Hung Tộc', 'Tộc']})
    assert cleaned['targets'] == ['Thiên Hung Tộc', 'Hung Tộc']
    kept = pg._clean_term({'source': 'x', 'targets': ['Thiên Hung Tộc', 'Tộc'], 'locked': True})
    assert kept['targets'] == ['Thiên Hung Tộc', 'Tộc']


def test_merge_never_overwrites_human_edit_and_tracks_episodes():
    name = pg.create_project('p')
    pg.merge_terms(name, [{'source': '柳白', 'targets': ['Liễu Bạch', 'Bạch']}], 'ep01')
    data = pg.load_project(name)
    data['terms'][0]['targets'] = ['Lưu Bạch']
    data['terms'][0]['locked'] = True
    pg.save_project(name, data)
    added = pg.merge_terms(name, [{'source': '柳白', 'targets': ['Khác']},
                                  {'source': '大楚', 'targets': ['Đại Sở']}], 'ep02')
    data = pg.load_project(name)
    by = {t['source']: t for t in data['terms']}
    assert added == 1
    assert by['柳白']['targets'] == ['Lưu Bạch'] and by['柳白']['episodes'] == ['ep01', 'ep02']
    assert set(data['episodes']) == {'ep01', 'ep02'}


def test_prompt_block_levels_and_episode_filter():
    name = pg.create_project('p')
    pg.set_active(name)
    pg.merge_terms(name, [{'source': '柳白', 'targets': ['Liễu Bạch', 'Bạch']},
                          {'source': '大楚', 'targets': ['Đại Sở']}], 'ep01')
    block = pg.build_prompt_block(source_text='柳白说话')
    assert '柳白' in block and 'Liễu Bạch' in block and 'Bạch' in block
    assert '大楚' not in block and 'Level 1' in block and 'shortest' in block
    assert pg.build_prompt_block(source_text='没有术语') == ''
    assert pg.level1_pairs() == [{'source': '柳白', 'target': 'Liễu Bạch'},
                                 {'source': '大楚', 'target': 'Đại Sở'}]


def test_parse_terms_tolerates_noise():
    raw = '<think>x</think>[{"source":"柳白","targets":["Liễu Bạch","Bạch"]},{"source":"a","targets":"b"}]'
    assert pg.parse_terms(raw) == [{'source': '柳白', 'targets': ['Liễu Bạch', 'Bạch']},
                                   {'source': 'a', 'targets': ['b']}]
    assert pg.parse_terms('{"source":"x","targets":["y"]} junk {"bad"') == [{'source': 'x', 'targets': ['y']}]
    assert pg.parse_terms('') == []


def test_extract_for_episode_uses_model_once(monkeypatch):
    name = pg.create_project('p')

    class Fake:
        temperature = 1.0
        ainame = 'chatgpt'
        prompt = ''
        calls = 0

        def _item_task(self, data):
            Fake.calls += 1
            assert '柳白' in data and '{batch_input}' in self.prompt and 'Vietnamese' in self.prompt
            return '[{"source":"柳白","targets":["Liễu Bạch","Bạch"]}]'

    import videotrans.translator._runner as runner
    from videotrans.translator._constants import AI_TRANS_CHANNELS
    monkeypatch.setattr(runner, 'get_model_transobj', lambda **kw: Fake())
    ttype = AI_TRANS_CHANNELS[0]
    kw = dict(name=name, episode='ep01', text_list=[{'text': '柳白来了'}], translate_type=ttype,
              target_language='Vietnamese')
    assert pg.extract_for_episode(**kw) == 1
    assert pg.extract_for_episode(**kw) == 0  # same episode: no second LLM call
    assert Fake.calls == 1
    assert pg.extract_for_episode(**{**kw, 'translate_type': 0, 'episode': 'ep2'}) == 0  # not an AI channel
