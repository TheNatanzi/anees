"""Import Amal's Google Doc ("Arabic Full Vocabulary list") into the Supabase `words` table. ONE WAY: the Doc is never written.

Sources, in order of preference:
  --file X          a saved export: markdown (Drive connector read_file_content) or Google-Docs HTML (export / publish-to-web)
  synced export     G:/My Drive/Anees doc sync/amal-vocab-doc.md (ANEES_DOC_SYNC_DIR), written every hour by the Apps
                    Script "Anees doc sync" under wc@adibs.com and brought here by Drive for desktop (AM-20, the hourly
                    Task Scheduler job's source); used only when at most 2 h old (scripts/doc_sync.py)
  ANEES_DOC_PUBLISHED_URL   env var with the Doc's "publish to web" URL -> fetched unattended (not set: the Doc is private)
  otherwise         nothing is written (logs that no live source exists); --from-snapshot rebuilds the JSON from the
                    newest data/vocab/doc_*.md snapshot on purpose

Idempotent: rows are keyed by Amal's Arabizi (loose form); unchanged rows are not rewritten, missing rows are archived
(active:false, history kept - AM-12). The snapshot fallback only rebuilds the JSON files; it never writes Supabase.
Usage:  python scripts/import_vocab.py [--file PATH] [--dry] [--json-only]
"""
import argparse, datetime, hashlib, html, io, json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from arabizi import loose, skeleton, arabic_norm, arabic_core, ARABIC
import anees_env as E

ROOT = Path(__file__).resolve().parent.parent
VOCAB = ROOT / 'data' / 'vocab'
DOCS_DATA = ROOT / 'docs' / 'data'
DOC_ID = '1inA6ZeETtqJZHQYiZxtubWytsN5xh8_klQH50yRyrjw'
MIN_WORDS = 1500          # below this the fetch is broken (the Doc has ~2,100 words); never mass-deactivate
HEAD_RE = re.compile(r'^\s*(?:\d+\.\s+)?(#{1,3})\s+(.*?)\s*$')
SEP_RE = re.compile(r'^\|\s*:?-')


def clean(c):
    c = html.unescape(c)
    c = c.replace('\\*', '').replace('**', '').replace('\\', '')
    c = re.sub(r'[​‌‍﻿]', '', c)
    return re.sub(r'\s+', ' ', c).strip()


def roles_from_header(cells):
    roles = []
    for c in cells:
        l = c.lower()
        # Amal's Doc 2026-12-06 renamed every "Transliteration" header to "Arabizi" (also "Arabizi (M / F / Plural)")
        if 'translit' in l or 'arabizi' in l:
            roles.append('arabizi')
        elif 'plural' in l or 'forms' in l:
            roles.append('plural')
        elif 'arabic' in l:
            roles.append('arabic')
        elif 'english' in l:
            roles.append('english')
        else:
            roles.append('')
    return roles if 'arabic' in roles and ('arabizi' in roles or 'english' in roles) else None


def roles_by_content(cells):
    """Fallback when a table has no header row: the Arabic-script cell is Arabic; first Latin cell is Arabizi; last is English."""
    n = len(cells)
    ar = [i for i, c in enumerate(cells) if ARABIC.search(c)]
    if not ar:
        return None
    a = ar[0]
    roles = [''] * n
    roles[a] = 'arabic'
    latin = [i for i in range(n) if i != a]
    if not latin:
        return None
    if n == 4 and a == 2:
        roles[0], roles[1], roles[3] = 'arabizi', 'plural', 'english'
    else:
        roles[latin[0]] = 'arabizi'
        if len(latin) > 1:
            roles[latin[-1]] = 'english'
    return roles


def split_slash(s):
    parts = [p.strip() for p in re.split(r'\s*/\s*', s) if p.strip()]
    return parts or [s]


def arabizi_forms(s):
    """'Mu7aadase/a' -> ['Mu7aadase', 'Mu7aadasa']; 'Babse6 / Btebse6' -> both; plain -> [s]."""
    # Reviewed source shorthand replaces the attached pronoun ending. It
    # must not append ak to ek, or index an isolated "ek?" as a word.
    if re.fullmatch(r'Allah ysallmek\s*/\s*ak', s, re.I):
        return ['Allah ysallmek', 'Allah ysallmak']
    if re.fullmatch(r'Allah ysallmak\s*/\s*ysallmek', s, re.I):      # the same row since 2026-12-06
        return ['Allah ysallmak', 'Allah ysallmek']
    opinion=re.fullmatch(r'(Shu ra2y)ak/ek(?:\?|\s*\+ verb \(no b-\)|\s+bi-/fi…\?)',s,re.I)
    if opinion:
        # The following text describes how to complete the construction; it
        # is not part of the spoken head or a standalone alternative word.
        return [opinion[1]+suffix for suffix in ['ak','ek']]
    if re.fullmatch(r'El-jaw\s*/\s*el-denia shoab',s,re.I):
        return ['El-jaw shoab','el-denia shoab']
    # This source row combines command variants with attached pronoun suffixes.
    # Preserve its existing base identity; never index bare ek/kom as verbs.
    if re.fullmatch(r'Jahhez\s*/\s*jahhzi\s*/\s*jahhzu\s+7aalak/ek/kom', s, re.I):
        return ['Jahhez', 'jahhzi', 'jahhzu', 'Jahhez 7aalak', 'jahhzi 7aalek', 'jahhzu 7aalkom']
    # This documented adjective shares its preposition across masculine and
    # feminine spellings. Never index the suffix fragment "a la" as a word.
    if re.fullmatch(r'mishtaaq/2/a\s+la', s, re.I):
        return ['mishtaaq la', 'mishtaa2 la', 'mishtaaqa la', 'mishtaa2a la']
    # Amal 2026-12-06: one Doc row for "I call", two verbs, each with its prepositions in brackets.
    call=re.fullmatch(r'(Ana bat\S+) \(3ala / la-\) (Ana barenn) \(3ala / la-\)',s,re.I)
    if call:
        return [call[1],call[2]]
    # "Shu 2a9dak/ek?": the attached -ek replaces -ak; a bare "ek?" is not a word.
    yours=re.fullmatch(r'(.*\w)ak/ek(\??)',s,re.I)
    if yours:
        return [yours[1]+suffix+yours[2] for suffix in ('ak','ek')]
    # "Miyye/a u e7da3sh", "La7me/a mafroome/a": the e/a ending inside a phrase is two spellings of the whole phrase.
    if ' / ' not in s and re.search(r'\we/a (?=\w)',s):
        return [re.sub(r'(?<=\w)e/a(?!\w)',v,s) for v in ('e','a')]
    # q/2 is an alternative spelling of one consonant, not a word boundary.
    alternate=re.search(r'(?<=[A-Za-z0-9])(q/2|2/q)',s,re.I)
    if alternate:
        left,right=alternate.group().split('/')
        return list(dict.fromkeys(v for letter in (left,right) for v in arabizi_forms(s[:alternate.start()]+letter+s[alternate.end():])))
    # Shared tail: both alternatives retain biddi/biddak/etc. Bare kaan is
    # "was", not the whole phrase "wanted".
    wanted=re.fullmatch(r'(kaan)\s*/\s*(kunet|kunti|kuntu|kunna)\s+(bidd\w+)',s,re.I)
    if wanted:
        return [wanted[1]+' '+wanted[3],wanted[2]+' '+wanted[3]]
    parts = split_slash(s)
    if len(parts) == 1:
        return parts
    base = parts[0]
    out = [base]
    for p in parts[1:]:
        # A short suffix replaces the ending of the word right before it: Amal's 2026-12-04 Doc row
        # "Baared / Baarde/a" means Baarde or Baarda, not Baared+a ("Baareda").
        if len(p) <= 2 and len(out[-1]) > 3:
            base = out[-1]
        if len(p) <= 2 and len(base) > 3:          # feminine / short suffix variant
            out.append(re.sub(r'[aeiou]?$', '', base) + p if base[-1:] in 'aeiou' else base + p)
        else:
            out.append(p)
    return out


# Medi 2026-10-27: Amal's Doc export dropped its per-topic tab titles ("# Numbers", "# Verbs List", "# Command Tense" ...);
# the sections now sit as "## Numbers" etc. inside a few big tabs, and the import put 1,108 words under one topic and 0 verbs
# in the Word Bank catalog. data/vocab/doc_topic_map.json maps each known section heading to the [tab, topic] it had in the
# last good import, wherever it sits now, so topics, verb groups and flashcard categories stay the same.
def _topic_norm(s):
    return re.sub(r'[^a-z0-9]+', ' ', s.lower().replace('&', ' and ')).strip()


def _load_topic_map():
    try:
        return json.loads((Path(__file__).resolve().parent.parent / 'data' / 'vocab' / 'doc_topic_map.json').read_text(encoding='utf-8'))['map']
    except (OSError, ValueError, KeyError):
        return {}


TOPIC_MAP = _load_topic_map()


def parse_markdown(text):
    lines = text.split('\n')
    tab = topic = sub = ''
    last_h1_had_rows = True
    roles = None
    rows, order = [], 0
    for line in lines:
        m = HEAD_RE.match(line)
        if m:
            level, title = len(m.group(1)), clean(re.sub(r'\s*\{#[^}]+\}\s*$', '', m.group(2)))
            known = TOPIC_MAP.get(_topic_norm(title))
            if known:
                # a known section keeps the tab/topic it had before Amal's Doc lost its per-topic tabs (2026-10-27)
                tab, topic = known
                sub = title if level >= 2 else ''
                last_h1_had_rows = True
                roles = None
                continue
            if level == 1:
                if not last_h1_had_rows and topic:
                    tab = topic                       # previous H1 was only a tab name
                else:
                    tab = title
                topic, sub = title, ''
                last_h1_had_rows = False
            else:
                sub = title
            roles = None
            continue
        if not line.startswith('|'):
            if not line.strip():
                pass
            continue
        if SEP_RE.match(line):
            continue
        cells = [clean(c) for c in line.strip().strip('|').split('|')]
        if all(c == '' for c in cells):
            continue
        r = roles_from_header(cells)
        if r:
            roles = r
            continue
        rr = roles if roles and len(roles) == len(cells) else roles_by_content(cells)
        if not rr:
            continue
        rec = {k: '' for k in ('arabizi', 'arabic', 'english', 'plural')}
        for role, c in zip(rr, cells):
            if role:
                rec[role] = (rec[role] + ' / ' + c) if rec[role] and c else (rec[role] or c)
        rec = plain_spelling(fix_swapped(rec))
        if not rec['arabizi'] or rec['arabizi'] in ('—', '-', '–') or not rec['arabic']:
            continue
        order += 1
        rows.append({**rec, 'topic': topic or tab, 'subtopic': sub or topic or tab, 'tab': tab or topic, 'doc_order': order})
        last_h1_had_rows = True
    return rows


def fix_swapped(rec):
    """Some Doc tables put Arabic under the Transliteration header and vice versa: trust the script, not the header."""
    if ARABIC.search(rec['arabizi']) and not ARABIC.search(rec['arabic']):
        rec['arabizi'], rec['arabic'] = rec['arabic'], rec['arabizi']
    return rec


NINE_S = re.compile(r'9/s(s?)', re.I)


def plain_spelling(rec):
    """Amal's Doc 2026-12-06 writes every ص as "9/s" ("9/saree7", "No9/ss", "5alle9/s"): one consonant with two spellings,
    like q/2, never a word boundary (split on "/" it gave 30 words all spelled "9"). Her letter 9 (RULES.md S1) is the
    spelling shown; the s spelling is kept in 's_spelling' and becomes an alias. A closing "(m)" / "(f)" is the noun's
    gender ("Shams (f)"), not part of the word."""
    raw = re.sub(r'\s*\([mf]\)\s*$', '', rec['arabizi'])
    rec['arabizi'] = NINE_S.sub(lambda m: '99' if m.group(1) else '9', raw)
    if rec['arabizi'] != raw:
        # keep a capital first letter: "9/saree7" was "Saree7"
        rec['s_spelling'] = NINE_S.sub(lambda m: ('S' if m.start() == 0 else 's') + ('s' if m.group(1) else ''), raw)
    rec['plural'] = NINE_S.sub(lambda m: '99' if m.group(1) else '9', rec['plural'])
    return rec


def parse_html(html_text):
    """Google Docs HTML (export or publish-to-web): headings h1/h2/h3 + tables. Same row logic as markdown."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html_text, 'html.parser')
    body = soup.body or soup
    tab = topic = sub = ''
    last_h1_had_rows = True
    rows, order = [], 0
    for el in body.find_all(['h1', 'h2', 'h3', 'table', 'p']):
        if el.name in ('h1', 'h2', 'h3'):
            title = clean(el.get_text(' '))
            if not title:
                continue
            if el.name == 'h1':
                tab = topic if (not last_h1_had_rows and topic) else title
                topic, sub, last_h1_had_rows = title, '', False
            else:
                sub = title
        elif el.name == 'p' and el.get('class') and any('title' in c for c in el.get('class')):
            # tab titles in publish-to-web are plain paragraphs with a title class
            tab, topic, sub, last_h1_had_rows = clean(el.get_text(' ')), clean(el.get_text(' ')), '', False
        elif el.name == 'table':
            roles = None
            for tr in el.find_all('tr'):
                cells = [clean(td.get_text(' ')) for td in tr.find_all(['td', 'th'])]
                if not cells or all(c == '' for c in cells):
                    continue
                r = roles_from_header(cells)
                if r:
                    roles = r; continue
                rr = roles if roles and len(roles) == len(cells) else roles_by_content(cells)
                if not rr:
                    continue
                rec = {k: '' for k in ('arabizi', 'arabic', 'english', 'plural')}
                for role, c in zip(rr, cells):
                    if role:
                        rec[role] = (rec[role] + ' / ' + c) if rec[role] and c else (rec[role] or c)
                rec = plain_spelling(fix_swapped(rec))
                if not rec['arabizi'] or rec['arabizi'] in ('—', '-', '–') or not rec['arabic']:
                    continue
                order += 1
                rows.append({**rec, 'topic': topic or tab, 'subtopic': sub or topic or tab, 'tab': tab or topic, 'doc_order': order})
                last_h1_had_rows = True
    return rows


def same_word(a, b):
    """Same Arabic word? Pronoun prefixes and bracketed extras are ignored ('أنا بخاف' == 'بخاف'; 'ساعة (ساعتين)' == 'ساعة');
    a Doc typo that truncates a word ('م' for 'ممكن') counts as the same word."""
    ca, cb = arabic_core(a), arabic_core(b)
    if ca == cb:
        return True
    lo, hi = sorted((ca, cb), key=len)
    return len(lo) >= 1 and hi.startswith(lo) and len(lo) * 2 < len(hi)


def _load_renames():
    d = {}
    try:
        d = json.loads((Path(__file__).resolve().parent.parent / 'data' / 'vocab' / 'key_renames.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        pass
    return d.get('by_english') or {}, d.get('by_arabic') or {}


RENAMED_EN, RENAMED_AR = _load_renames()


def source_key(row):
    """The word's key; a word Amal respelled keeps the key it had (data/vocab/key_renames.json)."""
    key = _spelling_key(row)
    if f"{key}|{row.get('english', '').strip().lower()}" in RENAMED_EN:
        return RENAMED_EN[f"{key}|{row['english'].strip().lower()}"]
    return RENAMED_AR.get(f"{key}|{arabic_norm(source_arabic_forms(row)[0])}", key) if row.get('arabic') else key


def _spelling_key(row):
    """Preserve reviewed lexical distinctions lost by loose transliteration."""
    raw=row['arabizi'].strip()
    # Preserve identities from the earlier importer while repairing display
    # and aliases. Their spelling alone must not reset existing histories.
    if re.fullmatch(r'Ana baq/2aatel',raw,re.I):return 'ana ba2'
    if re.fullmatch(r'Ana ba2/qul',raw,re.I):return 'ana ba2~2'
    if re.fullmatch(r'Ana balte2/qi',raw,re.I):return 'ana balte2'
    if re.fullmatch(r'mishtaaq/2/a\s+la',raw,re.I):return 'mishtA2'
    if re.fullmatch(r'kaan\s*/\s*kunet biddi',raw,re.I):return 'kAn'
    if re.fullmatch(r'El-jaw\s*/\s*el-denia shoab',raw,re.I):return 'aljaw'
    # Amal's Doc 2026-12-02 respelled 'Hadi' (This (F)) as 'Haadi', the same spelling as 'Haadi' (Calm): keep the old
    # 'hadi' identity so This (F) keeps its history and is not merged into Calm (WS-37 tells the two apart).
    if re.fullmatch(r'Haadi',raw,re.I) and re.fullmatch(r'This\s*\(F\)',row.get('english','').strip(),re.I):return 'hadi'
    base = loose(arabizi_forms(raw)[0])
    # Distinct documented lexical senses must not inherit each other's scores.
    # Preserve the first source identity and give the other sense a stable key.
    sense_keys={('2arIb','Relative'):'2arIb~relative',
                ('salon','Hair Salon'):'salon~hair-salon',
                ('sA7eb','Owner'):'sA7eb~owner',
                ('mara','One time'):'mara~time'}
    if (base,row.get('english','').strip()) in sense_keys:
        return sense_keys[(base,row['english'].strip())]
    if base == 'kul' and row.get('topic') == 'Command Tense' and row.get('english', '').strip().lower() == 'eat':
        return 'kul~eat'
    # Double k distinguishes scratch from talk even where unvowelled Arabic
    # and the loose Arabizi key coincide. Preserve existing talk identities.
    if row.get('topic') == 'Past Tense' and re.search(r'\bscratched\b', row.get('english', ''), re.I) and base in {
        'ana 7akait', 'inta 7akait', 'inti 7akaiti', 'intu 7akaitu',
        'i7na 7akaina', 'heiye 7akat', 'hume 7aku'}:
        return base + '~scratch'
    return base


def source_arabic_forms(row):
    """Expand only the reviewed shared-tail wanted phrases in the document."""
    if re.fullmatch(r'El-jaw\s*/\s*el-denia shoab',row['arabizi'],re.I) and row['arabic']=='الجو / الدنيا شوب':
        return ['الجو شوب','الدنيا شوب']
    if re.fullmatch(r'kaan\s*/\s*(kunet|kunti|kuntu|kunna)\s+bidd\w+',row['arabizi'],re.I):
        match=re.fullmatch(r'(كان)\s*/\s*(كنت\w*|كنا)\s+(بد\w+)',row['arabic'])
        if match:return [match[1]+' '+match[3],match[2]+' '+match[3]]
    return split_slash(row['arabic'])


def to_words(rows):
    """Rows -> unique word records keyed by loose(Arabizi). Same key + same Arabic = merged; same key + other Arabic = key~2."""
    words, by_key = [], {}
    dup_merged = 0
    for r in rows:
        forms = arabizi_forms(r['arabizi'])
        if r.get('s_spelling'):
            forms = list(dict.fromkeys(forms + arabizi_forms(r['s_spelling'])))
        key0 = source_key(r)
        if not key0:
            continue
        ar_parts = source_arabic_forms(r)
        shared_tail=bool(re.fullmatch(r'kaan\s*/\s*(kunet|kunti|kuntu|kunna)\s+bidd\w+|El-jaw\s*/\s*el-denia shoab',r['arabizi'],re.I))
        arabic, arabic_plural = ar_parts[0], (ar_parts[1] if len(ar_parts) > 1 else '')
        if shared_tail:
            arabic_plural=''
            forms=list(dict.fromkeys(forms+ar_parts[1:]))
        an = arabic_norm(arabic)
        key, n = key0, 1
        while key in by_key and not same_word(by_key[key]['arabic_norm'], an):
            n += 1; key = f'{key0}~{n}'
        if key in by_key:
            w = by_key[key]; dup_merged += 1
            if r['english'] and r['english'].lower() not in w['english'].lower():
                w['english'] = (w['english'] + ' / ' + r['english']) if w['english'] else r['english']
            for f in forms:
                if f not in w['aliases'] and f != w['arabizi']:
                    w['aliases'].append(f)
            continue
        plural = r.get('plural', '')
        if plural in ('—', '-', '–'):
            plural = ''
        w = {'key': key, 'arabizi': forms[0], 'arabic': arabic, 'english': r['english'], 'plural': plural, 'arabic_plural': arabic_plural,
             'topic': r['topic'], 'subtopic': r['subtopic'], 'tab': r['tab'], 'doc_order': r['doc_order'],
             'match_loose': loose(forms[0]), 'match_skeleton': skeleton(forms[0]), 'arabic_norm': an, 'aliases': forms[1:]}
        by_key[key] = w; words.append(w)
    for w in words:
        h = hashlib.sha1('|'.join([w['arabizi'], w['arabic'], w['english'], w['plural'], w['topic'], w['subtopic'], ','.join(w['aliases'])]).encode('utf-8')).hexdigest()[:16]
        w['row_hash'] = h
    return words, dup_merged


def load_source(path=None):
    """Returns (text, kind, label). kind = 'md' | 'html'."""
    if path:
        p = Path(path); t = io.open(p, encoding='utf-8').read()
        return t, ('html' if p.suffix.lower() in ('.html', '.htm') else 'md'), str(p)
    import doc_sync                      # AM-20: the hourly Google-side export of the Doc, synced to G:/My Drive
    ds = doc_sync.state()
    if ds['fresh']:
        return (io.open(ds['path'], encoding='utf-8').read(), 'md',
                f"{ds['path']} (synced Doc export {ds['exported_at']:%Y-%m-%d %H:%M})")
    print(f"synced Doc export not used: {ds['reason']}" + (f" (last good export {ds['exported_at']:%Y-%m-%d %H:%M})" if ds['exported_at'] else ''))
    url = E.env('ANEES_DOC_PUBLISHED_URL')
    if url:
        import requests
        r = requests.get(url, timeout=60)
        if r.status_code != 200:
            raise RuntimeError(f'published Doc fetch failed: HTTP {r.status_code}')
        return r.text, 'html', url
    snaps = sorted(VOCAB.glob('doc_markdown_*.md'))
    if not snaps:
        raise RuntimeError('no Doc source: pass --file or set ANEES_DOC_PUBLISHED_URL')
    return io.open(snaps[-1], encoding='utf-8').read(), 'md', f'{snaps[-1]} (snapshot; no live source configured)'


def sync(words, dry=False, db=None, min_words=MIN_WORDS, ages=None):
    """Upsert changed rows only; ARCHIVE rows that left the Doc (AM-12, Medi 2026-09-30: "She took a few verbs off the
    list that was added by mistake"): a word Amal removed gets active:false - never a DELETE, so its history (speaking
    events, card results, first_seen) stays; a word she puts back is re-activated with the same key. Returns counts plus
    the archived keys (so the run log shows Medi which words left). `db` is injectable for the offline test."""
    if db is None:
        import db
    existing = {r['key']: r for r in db.select('words', {'select': 'key,row_hash,active,first_seen'})}
    active_n = sum(1 for r in existing.values() if r['active'])
    if len(words) < min_words or (active_n and len(words) < 0.8 * active_n):
        # a broken/empty fetch must never wipe the table (mass-deactivate). Fail loudly instead.
        raise RuntimeError(f'refusing to sync: only {len(words)} words parsed (table has {active_n} active, floor {min_words})')
    changed = [w for w in words if existing.get(w['key'], {}).get('row_hash') != w['row_hash'] or not existing.get(w['key'], {}).get('active', True)]
    keys = {w['key'] for w in words}
    gone = sorted(k for k, r in existing.items() if r['active'] and k not in keys)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if not dry:
        payload = [{**w, 'active': True, 'updated_at': now} for w in changed]
        db.upsert('words', payload, on='key')
        for k in gone:
            db.rest('PATCH', 'words', params={'key': f'eq.{k}'}, body={'active': False, 'updated_at': now}, prefer='return=minimal')
    # AM-16: a word marked OLD (Amal's Add-as-OLD tap, or Medi's mark she did not overrule) is never NEW on Flashcards
    # (docs/js/cards-core.js: NEW = first_seen after NEW_SINCE). When the import sees it, its first_seen is set to the
    # NEW_SINCE day - only that word, only when it would otherwise count as new.
    import word_marks
    olds = word_marks.old_doc_words(words, word_marks.resolved_ages() if ages is None else ages)
    backdate = sorted(k for k in olds if k not in existing or str(existing[k].get('first_seen') or '9')[:10] > word_marks.NEW_SINCE)
    if not dry:
        for k in backdate:
            db.rest('PATCH', 'words', params={'key': f'eq.{k}'}, body={'first_seen': word_marks.OLD_FIRST_SEEN}, prefer='return=minimal')
    return {'total': len(words), 'inserted': sum(1 for w in changed if w['key'] not in existing),
            'updated': sum(1 for w in changed if w['key'] in existing and existing[w['key']].get('active', True)),
            'reactivated': sorted(w['key'] for w in changed if w['key'] in existing and not existing[w['key']].get('active', True)),
            'deactivated': len(gone), 'archived': gone, 'unchanged': len(words) - len(changed),
            'old_marked': [{'key': k, 'by': olds[k]['by']} for k in backdate]}


def live_source(label, from_file):
    """Only a real read of the Doc may change the table: --file (an export made now) or the published URL. The saved
    snapshot fallback is OLD - syncing it re-activated words Amal had removed and reverted newer rows every hour
    (2026-10-02: the hourly job on the 09-23 snapshot undid a newer sync; AM-12)."""
    return bool(from_file) or not str(label).endswith('(snapshot; no live source configured)')


PUBLIC_FIELDS = ('key', 'arabizi', 'arabic', 'english', 'plural', 'topic', 'subtopic', 'match_loose', 'match_skeleton', 'arabic_norm', 'aliases')
ARCHIVE = VOCAB / 'archived_words.json'
EVIDENCE = DOCS_DATA / 'word-bank-evidence.json'


def with_history(public, prev_items, archive, used_keys, today=None):
    """AM-12 history kept on the published list too. 2026-11-18 Amal's Doc lost its "Function (tool) words + el
    Combinations" section (43 words: tamaam, ma, la, aah ...) and docs/data/words.json dropped them, but 537 past
    Word Bank uses still point at those keys: the Word Bank audit failed its catalog check (779 integrity failures) and
    the Lessons page/ledger silently stopped counting them (11-17: Word Bank audit 289 Correct, ledger 267). A word that
    leaves the Doc is kept in `archive` (data/vocab/archived_words.json) and stays on the published list, marked
    archived, while a past lesson uses it; a word Amal puts back comes from the Doc again. Returns (items, archive)."""
    today = today or datetime.date.today().isoformat()
    keys = {w['key'] for w in public}
    archive = {k: v for k, v in (archive or {}).items() if k not in keys}
    for p in prev_items or []:
        if p.get('key') and p['key'] not in keys and p['key'] not in archive:
            archive[p['key']] = {**{k: p.get(k) for k in PUBLIC_FIELDS}, 'archived': True, 'archived_at': today}
    kept = [archive[k] for k in sorted(archive) if k in used_keys]
    return list(public) + kept, archive


def _json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8').lstrip('﻿'))
    except (OSError, ValueError):
        return default


def refuse_shrunk(n, prev_n, min_words=MIN_WORDS):
    """The same floor sync() has, BEFORE any file is written. 2026-12-06: new Doc headers parsed as 0 words; sync() would
    have refused, but the JSON lists were already emptied, so 41 lessons lost words and nothing published for 2 days."""
    if n < min_words or n < 0.8 * prev_n:
        raise RuntimeError(f'refusing to write: only {n} words parsed (last list {prev_n}, floor {min_words}); Doc layout changed?')


def write_public(words, snap):
    """docs/data/words.json = the Doc's words + archived words a past lesson still uses (with_history)."""
    prev = _json(DOCS_DATA / 'words.json', {}).get('items') or []
    used = {e.get('word_key') for e in _json(EVIDENCE, {}).get('events') or []}
    # a review may bind a use to a word the matcher had not (09-15 مرات -> 'sometimes'): those keys are used too
    review = _json(DOCS_DATA / 'word-bank-review.json', {})
    used |= {p['changes']['word_key'] for p in (review.get('patches') or {}).values() if (p.get('changes') or {}).get('word_key')}
    used |= {a['event'].get('word_key') for a in review.get('additions') or []}
    items, archive = with_history([{k: w[k] for k in PUBLIC_FIELDS} for w in words], prev, _json(ARCHIVE, {}), used)
    io.open(ARCHIVE, 'w', encoding='utf-8').write(json.dumps(archive, ensure_ascii=False, indent=1, sort_keys=True) + '\n')
    io.open(DOCS_DATA / 'words.json', 'w', encoding='utf-8').write(json.dumps({k: v for k, v in snap.items() if k != 'items'} | {'items': items}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--file'); ap.add_argument('--dry', action='store_true'); ap.add_argument('--json-only', action='store_true')
    ap.add_argument('--from-snapshot', action='store_true', help='rebuild the JSON files from the newest saved snapshot (never syncs Supabase)')
    a = ap.parse_args()
    text, kind, label = load_source(a.file)
    if not live_source(label, a.file) and not a.from_snapshot:
        # 2026-10-02: the hourly "Anees vocab import" task has no live source, so every hour it rebuilt words.json,
        # docs/data/words.json, word_bank_source.md and the catalog from the 09-04 snapshot - wiping the 09-23 "Added from
        # lessons" words in the hourly checkout. The Word Bank audit (old list) and the Lessons page (new list) then
        # disagreed (accuracy_gates: 09-23 words.right 71 vs 73, 09-30 66 vs 67: 3arabi, amriki) and the stuck hourly
        # commits carried the regression. An old snapshot never overwrites the committed list.
        print(f'source: {label}\nnothing written: no live Doc read (an old snapshot never overwrites the committed word '
              'list; pass --file <fresh export>, set ANEES_DOC_PUBLISHED_URL, or --from-snapshot to rebuild from it on purpose)')
        return
    digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
    if not a.file and not a.from_snapshot and not a.dry and last_synced() == digest:
        # AM-20: the hourly export is the same text the last successful sync used - nothing to write (no hourly churn)
        print(f'source: {label}\nunchanged since the last sync ({digest[:12]}): nothing written')
        return
    rows = parse_html(text) if kind == 'html' else parse_markdown(text)
    words, merged = to_words(rows)
    refuse_shrunk(len(words), _json(VOCAB / 'words.json', {}).get('words') or 0)
    VOCAB.mkdir(parents=True, exist_ok=True); DOCS_DATA.mkdir(parents=True, exist_ok=True)
    snap = {'doc_id': DOC_ID, 'source': label, 'exported': datetime.datetime.now().isoformat(timespec='seconds'), 'rows': len(rows), 'words': len(words), 'merged_duplicates': merged, 'items': words}
    io.open(VOCAB / 'words.json', 'w', encoding='utf-8').write(json.dumps(snap, ensure_ascii=False, indent=0))
    write_public(words, snap)
    print(f'source: {label}\nrows: {len(rows)}  words: {len(words)}  merged duplicates: {merged}  topics: {len({w["topic"] for w in words})}  subtopics: {len({(w["topic"], w["subtopic"]) for w in words})}')
    # Rebuild the source-linked Word Bank forms from this exact export, not a stale snapshot.
    import subprocess
    catalog_source = VOCAB / ('word_bank_source.html' if kind == 'html' else 'word_bank_source.md')
    catalog_source.write_text(text, encoding='utf-8')
    subprocess.run([sys.executable, str(ROOT / 'scripts' / 'build_word_bank_catalog.py'),
                    '--document', str(catalog_source), '--words', str(DOCS_DATA / 'words.json'),
                    '--output', str(DOCS_DATA / 'word-bank-catalog.json')], check=True)
    if a.json_only:
        return
    if not live_source(label, a.file):
        print('supabase: skipped - no live Doc read (the saved snapshot is never synced: it would undo newer syncs and '
              're-activate words Amal removed; pass --file <fresh export> or set ANEES_DOC_PUBLISHED_URL)')
        return
    res = sync(words, dry=a.dry)
    print('supabase:', json.dumps(res, ensure_ascii=False))
    if not a.dry:
        last_synced(digest, label)
    if res.get('old_marked') and not a.dry:
        record_old(words, res['old_marked'])


LAST_SYNC = VOCAB / 'doc-sync-last.json'      # PC-local (gitignored): sha of the text the last good Supabase sync used


def last_synced(digest=None, label=None, path=None):
    """Read (no digest) or record the sha256 of the Doc text the last successful sync used."""
    p = Path(path or LAST_SYNC)
    if digest is None:
        try:
            return json.loads(p.read_text(encoding='utf-8')).get('sha256')
        except Exception:
            return None
    p.write_text(json.dumps({'sha256': digest, 'source': label, 'at': datetime.datetime.now().isoformat(timespec='seconds')}), encoding='utf-8')


def record_old(words, rows, path=None):
    """Write each OLD word the import just placed on the NEW_SINCE day into data/word-marks.json doc_events (append-only)."""
    import word_marks
    path = path or word_marks.MARKS
    M = word_marks.load(path)
    by_key = {w['key']: w for w in words}
    ev = M.setdefault('doc_events', [])
    today = datetime.date.today().isoformat()
    for r in rows:
        w = by_key.get(r['key'], {})
        ev.append({'key': r['key'], 'arabic': w.get('arabic'), 'arabizi': w.get('arabizi'), 'age': 'old', 'by': r['by'],
                   'doc_seen': today, 'first_seen_set_to': word_marks.OLD_FIRST_SEEN,
                   'reason': 'marked old (AM-16): not NEW on Flashcards'})
    word_marks.save(M, path)


if __name__ == '__main__':
    main()
