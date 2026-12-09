"""Grammar reference for the Grammar tab: prose (non-table) lines from the Doc's grammar tabs, grouped by heading, plus pointers
to the wiki. Output docs/data/grammar.json. The Doc is read from the saved markdown export; nothing is written to the Doc."""
import io, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GRAMMAR_TABS = ('Past Tense', 'Command Tense', 'Tense', 'Grammar Termonology & Causative Verbs', 'Sentence Toolbox')
HEAD_RE = re.compile(r'^\s*(?:\d+\.\s+)?(#{1,3})\s+(.*?)\s*$')


def build():
    snaps = sorted((ROOT / 'data' / 'vocab').glob('doc_markdown_*.md'))
    text = io.open(snaps[-1], encoding='utf-8').read()
    sections, tab, sub, cur = [], '', '', None
    for line in text.split('\n'):
        m = HEAD_RE.match(line)
        if m:
            lvl, title = len(m.group(1)), re.sub(r'\\\*|\*', '', m.group(2)).strip()
            title = title.replace(chr(92), '')
            if lvl == 1:
                tab, sub = title, ''
            else:
                sub = title
            cur = None
            continue
        if not any(tab.strip().startswith(g) for g in GRAMMAR_TABS):
            continue
        s = line.strip()
        if not s or s.startswith('[') or s.startswith('-----') or re.match(r'^\|\s*:?-', s):
            continue
        if s.startswith('|'):
            cells = [re.sub(r'\\\*|\*', '', c).strip() for c in s.strip('|').split('|')]
            if all(c == '' for c in cells) or any(c.lower() in ('arabic', 'english', 'transliteration', 'arabizi') for c in cells):
                continue
            s = ' — '.join(c for c in cells if c and c not in ('—', '-'))
        s = re.sub(r'^\s*(\d+\.|-)\s+', lambda mm: '• ' if mm.group(1) == '-' else mm.group(1) + ' ', s)
        s = s.replace('\\*', '').replace('**', '')
        if cur is None or cur['tab'] != tab or cur['heading'] != (sub or tab):
            cur = {'tab': tab.strip(), 'heading': (sub or tab).strip(), 'lines': []}
            sections.append(cur)
        cur['lines'].append(s)
    sections = [s for s in sections if any(len(l) > 12 for l in s['lines'])]
    # Amal's second Doc, "Arabic Materials" (grammar rules: prepositions, possessives, noun+adjective, time, bakoon, kul,
    # b-prefix drop, pointer rule). Snapshot data/vocab/grammar_materials_*.md; H1 = heading group, H2/H3 = heading.
    mats = sorted((ROOT / 'data' / 'vocab').glob('grammar_materials_*.md'))
    if mats:
        tab, sub, cur = "Amal's Arabic Materials", '', None
        for line in io.open(mats[-1], encoding='utf-8').read().splitlines()[3:]:
            m = HEAD_RE.match(line)
            if m:
                lvl, title = len(m.group(1)), m.group(2).strip()
                sub = title if lvl == 1 else f"{sub.split(' › ')[0]} › {title}" if sub else title
                cur = None
                continue
            t = line.strip()
            if not t:
                continue
            t = re.sub(r'^\s*-\s+', '• ', t)
            if cur is None:
                cur = {'tab': tab, 'heading': sub or tab, 'lines': []}
                sections.append(cur)
            cur['lines'].append(t)
    out = {'source': snaps[-1].name + (f' + {mats[-1].name}' if mats else ''), 'sections': sections,
           'wiki': [{'title': 'Palestinian Arabic specifics (dialect, diglossia, Arabizi)', 'url': 'https://github.com/TheNatanzi/anees/blob/master/wiki/05-palestinian-arabic-specifics-dialect-diglossia-ara.md'},
                    {'title': 'How to teach a spoken language (methods, evidence)', 'url': 'https://github.com/TheNatanzi/anees/blob/master/wiki/02-how-to-teach-a-spoken-language-methods-evidence-an.md'},
                    {'title': 'Vocabulary science: how words get learned and kept', 'url': 'https://github.com/TheNatanzi/anees/blob/master/wiki/03-vocabulary-science-how-words-get-learned-and-kept.md'}]}
    (ROOT / 'docs' / 'data').mkdir(parents=True, exist_ok=True)
    io.open(ROOT / 'docs' / 'data' / 'grammar.json', 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False, indent=1))
    return out


if __name__ == '__main__':
    g = build()
    print(len(g['sections']), 'sections;', sum(len(s['lines']) for s in g['sections']), 'lines')
    for s in g['sections'][:8]:
        print(' ', s['tab'], '›', s['heading'], len(s['lines']))
