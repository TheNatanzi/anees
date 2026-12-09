from pathlib import Path
import import_vocab as iv
from speaking_evidence import StrictMatcher


def test_internal_alternative_consonants_keep_whole_words():
    assert iv.arabizi_forms('Ana baq/2aatel') == ['Ana baqaatel', 'Ana ba2aatel']
    assert iv.arabizi_forms('Ana ba2/qul') == ['Ana ba2ul', 'Ana baqul']
    assert iv.arabizi_forms('Ana balte2/qi') == ['Ana balte2i', 'Ana balteqi']
    assert set(iv.arabizi_forms('Azraq/2 / Zarq/2a')) == {'Azraq','Azra2','Zarqa','Zar2a'}
    assert set(iv.arabizi_forms('mishtaaq/2/a la')) == {'mishtaaq la','mishtaa2 la','mishtaaqa la','mishtaa2a la'}


def test_document_pronoun_shorthand_replaces_suffix_without_orphan_fragments():
    assert iv.arabizi_forms('Allah ysallmek / ak') == ['Allah ysallmek','Allah ysallmak']
    assert iv.arabizi_forms('Shu ra2yak/ek?') == ['Shu ra2yak','Shu ra2yek']
    assert iv.arabizi_forms('Shu ra2yak/ek + verb (no b-)') == ['Shu ra2yak','Shu ra2yek']
    assert iv.arabizi_forms('Shu ra2yak/ek bi-/fi…?') == ['Shu ra2yak','Shu ra2yek']
    source=Path(__file__).resolve().parents[1]/'data/vocab/word_bank_source.md'
    words,_=iv.to_words(iv.parse_markdown(source.read_text(encoding='utf-8')))
    by={w['key']:w for w in words}
    # Amal's Doc 2026-12-06 writes the row out, male first ('Allah ysallmak / ysallmek'), beside her 'Allah ysallmek' (f) row.
    assert by['alah isalmak']['arabizi']=='Allah ysallmak' and 'Allah ysallmek' in by['alah isalmak']['aliases']
    assert 'ysallmek' not in by['alah isalmak']['aliases']
    assert 'Allah ysallmekak' not in by['alah isalmek']['aliases']
    assert 'Shu ra2yek' in by['shu ra2yak']['aliases']
    assert 'How about' in by['shu ra2yak']['english']
    assert not any(a.strip() in {'ek?', 'ek + verb (no b-)', 'ek bi-', 'fi…?'} for a in by['shu ra2yak']['aliases'])


def test_hot_weather_shared_tail_is_not_bare_weather_or_a_plural():
    row={'arabizi':'El-jaw / el-denia shoab','arabic':'الجو / الدنيا شوب','english':"It's hot",'plural':'','topic':'Travel and Weather','subtopic':'Travel and Weather','tab':'Travel and Weather','doc_order':1}
    words,_=iv.to_words([row]);w=words[0]
    assert w['key']=='aljaw'  # Keep stable source identity.
    assert w['arabizi']=='El-jaw shoab' and w['arabic']=='الجو شوب'
    assert w['arabic_plural']==''
    assert set(w['aliases'])=={'el-denia shoab','الدنيا شوب'}
    assert not StrictMatcher(words).match('الجو')


def test_wanted_keeps_shared_phrase_and_person_identities():
    source=Path(__file__).resolve().parents[1]/'data/vocab/word_bank_source.md'
    rows=iv.parse_markdown(source.read_text(encoding='utf-8'))
    words,_=iv.to_words(rows)
    wanted=[w for w in words if w['topic']=='Past Tense' and 'wanted' in w['english']]
    assert len(wanted)==8
    assert len({w['key'] for w in wanted})==8
    assert all('بد' in w['arabic'] for w in wanted)
    assert all(not w['arabic_plural'] for w in wanted)
    first=next(w for w in wanted if w['english']=='I wanted')
    assert first['key']=='kAn'  # Existing identity/history stays stable.
    assert first['arabizi']=='Kaan biddi'  # Amal's Doc 2026-12-06 starts every row with a capital (was 'kaan').
    assert first['arabic']=='كان بدي'
    assert 'kunet biddi' in first['aliases'] and 'كنت بدي' in first['aliases']
    assert not any(a.strip() in {'kaan','كان','kunet','كنت'} for w in wanted for a in w['aliases'])
    by={w['key']:w for w in words}
    assert by['ana ba2']['english']=='I fight'
    assert by['ana ba2~2']['english']=='I say / tell'
    assert by['ana balte2']['arabizi']=='Ana balte2i'
    assert 'ana balte2i' not in by
    assert by['huwe kAn']['english']=='He was'
    assert by['ra7']['english']=='Will'
    assert by['rA7']['english']=='He went'
    matcher=StrictMatcher(words)
    assert set(matcher.match('كان'))=={'huwe kAn'}
    assert set(matcher.match('كان بدي'))=={'kAn'}
    assert set(matcher.match('راح'))=={'ra7','rA7'}
    assert set(matcher.match('raa7'))=={'ra7','rA7'}
    assert by['mara']['english']=='Woman / Wife / Woman'
    assert by['mara~time']['english']=='One time'
    # Amal's Doc 2026-12-02 widened this row from 'Close' to 'Near / Close'; the point (the adjective and the
    # 'Relative' noun stay two separate keys) is unchanged.
    assert by['2arIb']['english']=='Near / Close'
    assert by['2arIb~relative']['english']=='Relative'
    assert by['sA7eb']['english']=='Friend/boyfriend'
    assert by['sA7eb~owner']['english']=='Owner'
    assert by['salon']['english']=='Guest room'
    assert by['salon~hair-salon']['english']=='Hair Salon'
    # 2026-10-06: the Doc lists this verb twice (bazahheq/2 and bazahhe2); which one is the key and which the alias
    # follows the Doc's section order, which Amal changes. Both spellings must survive under one key.
    names={by['ana bazahe2']['arabizi']}|set(by['ana bazahe2']['aliases'])
    assert any('bazahheq' in n for n in names) and any('bazahhe2' in n for n in names), names
    assert set(matcher.match('قريب'))=={'2arIb','2arIb~relative'}


def test_2026_12_06_doc_layout_arabizi_header_and_nine_s_spelling():
    """Amal's Doc 2026-12-06: header "Transliteration" -> "Arabizi" (parsed as 0 words, the list was emptied and 2 days of
    publishes were blocked) and every ص written "9/s" (split on "/" it made 30 words all spelled "9")."""
    md = """# Adjectives

| Arabizi | Plural | Arabic | English |
| :---- | :---- | :---- | :---- |
| 9/saree7 / 9/saree7a |  | صريح/ة | Frank / Direct / Outspoken |
| No9/ss |  | نص | Half |
| Shams (f) | Shmoos | شمس / شموس | Sun |

| Arabizi (M / F / Plural) | Arabic | English |
| :---- | :---- | :---- |
| 9/sa3b / 9/sa3be/a | صعب/ة | Difficult |
"""
    words, _ = iv.to_words(iv.parse_markdown(md))
    by = {w['english'].split(' /')[0]: w for w in words}
    assert [by[k]['arabizi'] for k in ('Frank', 'Half', 'Sun', 'Difficult')] == ['9aree7', 'No99', 'Shams', '9a3b']
    assert 'Saree7' in by['Frank']['aliases'] and 'Noss' in by['Half']['aliases']
    assert by['Difficult']['aliases'][:2] == ['9a3be', '9a3ba']
    assert not any('/' in f or f in ('9', 's') for w in words for f in [w['arabizi'], *w['aliases']])
    assert iv.arabizi_forms('Miyye/a u e7da3sh') == ['Miyye u e7da3sh', 'Miyya u e7da3sh']
    # a respelled word keeps the key (history, flashcards) it had; two meanings with one spelling stay two words
    assert by['Difficult']['key'] == 'sa3b' and by['Frank']['key'] == 'sarI7' and by['Sun']['key'] == 'shams'
    row = lambda en: {'arabizi': '5ayaar', 'arabic': 'خيار', 'english': en, 'topic': 'x'}
    assert iv.source_key(row('Cucumber')) == '5iar' and iv.source_key(row('Option – options')) == '5ayAr'


def test_a_shrunken_parse_never_overwrites_the_word_list(tmp_path, monkeypatch):
    import sys, pytest
    doc = tmp_path / 'doc.md'
    doc.write_text("# A Doc whose tables the reader does not know", encoding='utf-8')
    monkeypatch.setattr(iv, 'VOCAB', tmp_path / 'v')
    monkeypatch.setattr(iv, 'DOCS_DATA', tmp_path / 'd')
    monkeypatch.setattr(sys, 'argv', ['import_vocab.py', '--file', str(doc), '--json-only'])
    with pytest.raises(RuntimeError, match='refusing to write'):
        iv.main()
    assert [p.name for p in tmp_path.iterdir()] == ['doc.md']
    iv.refuse_shrunk(2000, 2348)
    with pytest.raises(RuntimeError):
        iv.refuse_shrunk(1800, 2348)
