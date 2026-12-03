# -*- coding: utf-8 -*-
"""review_lesson.py (same-day review) must fail CLOSED (engineering audit 2026-09-29, area 4):
- reader files are reused only while their inputs (transcript, briefs, rules, vocabulary) are unchanged - 09-23 and 09-26
  grew by 266 / 149 transcript lines (Meet gap fill) AFTER their readers ran and were never re-read;
- a page builder that fails stops the push and makes the run exit non-zero;
- the push goes through the publish guard, never straight to master.
Offline: claude, the builders and git are replaced by fakes; nothing touches the real repo."""
import hashlib, json, os, subprocess, sys, types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import review_lesson as RL
import full_audit_prep as P

D = '2026-09-30'
TYPE_READ = {'date': D, 'type': 'review-grammar', 'review_mode': 'speaking',
             'why': '16:00-65:30 is the planned el- review (16:52 she says they will review el; 58:02 nothing new, just testing).',
             'taught': [], 'taught_words': [], 'read_by': 'fake reader', 'at': '2026-10-02T10:00:00-07:00'}


def turns(n):
    return [{'t': 10.0 * i, 'end': 10.0 * i + 5, 'who': 'Medi' if i % 2 else 'Amal', 'text': f'jumla {i}'} for i in range(n)]


def fresh_text(n):
    lines = [f"# Lesson {D} - {n} turns on the lesson clock (mm:ss = seconds on the page audio)", ""]
    for t in turns(n):
        lines.append(f"[{P.mmss(t['t'])}] {t['who']}: {t['text']}")
    return "\n".join(lines) + "\n"


class Fake:
    """Stands in for claude, the builders (py) and subprocess.run."""
    def __init__(self, fail_builders=(), gaps=0):
        self.claude_calls, self.py_calls, self.cmds, self.fail_builders, self.gaps = [], [], [], set(fail_builders), gaps

    def claude(self, prompt, label, **kw):
        self.claude_calls.append(label)
        for out in kw.get('outputs') or []:
            if out.endswith(('.r1.json', '.r2.json')):
                Path(out).write_text(json.dumps({'date': D, 'reader': label.split()[-1], 'rows': []}), encoding='utf-8')
            elif out.endswith('.r3.json'):          # the third reader's REAL shape (what settle reads), not "rows"
                Path(out).write_text(json.dumps({'date': D, 'reader': 'r3', 'note': '', 'rulings': [], 'added': []}), encoding='utf-8')
            elif 'lesson-types' in out:            # LS-01 type reader (step 2b)
                Path(out).write_text(json.dumps(TYPE_READ), encoding='utf-8')

    def py(self, *args, check=True):
        name = os.path.basename(args[0])
        self.py_calls.append((name,) + tuple(args[1:]))
        rc = 1 if name in self.fail_builders else 0
        if name == 'full_audit_compare.py' and args[1] == 'settle':
            Path(RL.WORK, f'{D}.settled.json').write_text(json.dumps({'counts': {'final': 0, 'agreement_pct': 100.0}}), encoding='utf-8')
        if check and rc:
            raise subprocess.CalledProcessError(rc, args)
        return subprocess.CompletedProcess(args, rc, '', '')

    def run(self, cmd, *a, **k):
        self.cmds.append([str(c) for c in cmd])
        if any('arabizi_gaps' in str(c) for c in cmd):
            return subprocess.CompletedProcess(cmd, 1 if self.gaps else 0, f'arabizi gaps on error cards: {self.gaps} words, 0 uses', '')
        return subprocess.CompletedProcess(cmd, 0, '', '')


@pytest.fixture
def repo(tmp_path, monkeypatch):
    work = tmp_path / 'data' / 'lesson-work' / 'full-audit'
    work.mkdir(parents=True)
    (tmp_path / 'docs' / 'data' / 'lessons').mkdir(parents=True)
    (tmp_path / 'docs' / 'lessons').mkdir(parents=True)
    (tmp_path / 'docs' / 'lessons' / f'{D}.html').write_text('x', encoding='utf-8')
    (tmp_path / 'docs' / 'data' / 'lessons' / f'{D}.json').write_text(json.dumps({'turns': turns(12)}), encoding='utf-8')
    (tmp_path / 'docs' / 'data' / 'words.json').write_text(json.dumps({'items': [{'key': 'k', 'english': 'car', 'arabizi': 'sayyara', 'arabic': 'سيارة'}]}), encoding='utf-8')
    (tmp_path / 'docs' / 'data' / 'grammar-buckets.json').write_text(json.dumps({'families': {'B': 'verbs'}, 'buckets': [{'id': 'B1', 'name': 'x'}]}), encoding='utf-8')
    (tmp_path / 'docs' / 'data' / 'names.json').write_text('{}', encoding='utf-8')
    (tmp_path / 'RULES.md').write_text('rules', encoding='utf-8')
    (tmp_path / 'data' / 'full-audit-2026-09-26.json').write_text(json.dumps({'rows': []}), encoding='utf-8')
    for b in ('READER-BRIEF.md', 'THIRD-READER-BRIEF.md', 'PATTERN-BRIEF.md'):
        (work / b).write_text(b, encoding='utf-8')
    monkeypatch.setattr(RL, 'REPO', str(tmp_path))
    monkeypatch.setattr(RL, 'WORK', str(work))
    monkeypatch.setattr(RL, 'LOG', str(work / 'review_lesson.log'))
    monkeypatch.setattr(RL, 'names_note', lambda date: '')
    monkeypatch.setattr(P, 'REPO', str(tmp_path), raising=False)
    monkeypatch.setattr(P, 'OUT', str(work), raising=False)
    return tmp_path


def install(monkeypatch, fake, pushes):
    monkeypatch.setattr(RL, 'claude', fake.claude)
    monkeypatch.setattr(RL, 'py', fake.py)
    monkeypatch.setattr(RL.subprocess, 'run', fake.run)
    import publish_guard
    monkeypatch.setattr(publish_guard, 'guarded_push', lambda *a, **k: pushes.append(k.get('source')) or {'pushed': True, 'outcome': 'pushed', 'reason': ''})


def old_readers(work, text):
    """Reader files from an earlier run: they read `text`."""
    (work / f'{D}.txt').write_text(text, encoding='utf-8')
    for r in ('r1', 'r2', 'r3'):
        (work / f'{D}.{r}.json').write_text(json.dumps({'date': D, 'reader': r, 'rows': [{'uid': 'old'}]}), encoding='utf-8')


def git_pushes(fake):
    return [c for c in fake.cmds if c[:2] == ['git', 'push']]


def test_readers_rerun_when_the_transcript_grew_after_they_read_it(repo, monkeypatch):
    """09-23 / 09-26: the gap fill added lines after the readers ran; reuse-by-existence kept the old readers."""
    work = Path(RL.WORK)
    old_readers(work, fresh_text(8))                  # they read 8 turns; the page now has 12
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    rc = _run_main(monkeypatch, [D, '--no-push'])
    assert sorted(c for c in fake.claude_calls if c.split()[-1] in ('r1', 'r2', 'r3')) == sorted([f'{D} r1', f'{D} r2', f'{D} r3'])
    assert rc == 0


def test_unchanged_legacy_readers_are_adopted_not_rerun(repo, monkeypatch):
    work = Path(RL.WORK)
    old_readers(work, fresh_text(12))                 # read exactly what the page shows now
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    rc = _run_main(monkeypatch, [D, '--no-push'])
    assert not [c for c in fake.claude_calls if c.endswith(('r1', 'r2', 'r3'))]
    assert rc == 0
    # adopted: from now on the manifest pins what they read
    assert (work / f'{D}.r1.json.inputs.json').exists()


def test_reader_rerun_when_the_reader_brief_changes(repo, monkeypatch):
    work = Path(RL.WORK)
    old_readers(work, fresh_text(12))
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    assert _run_main(monkeypatch, [D, '--no-push']) == 0          # adopt
    (work / 'READER-BRIEF.md').write_text('a new rule for readers', encoding='utf-8')
    fake2 = Fake(); install(monkeypatch, fake2, pushes)
    assert _run_main(monkeypatch, [D, '--no-push']) == 0
    assert {f'{D} r1', f'{D} r2'} <= set(fake2.claude_calls)


def test_a_failing_page_builder_stops_the_push_and_fails_the_run(repo, monkeypatch):
    work = Path(RL.WORK)
    old_readers(work, fresh_text(12))
    fake, pushes = Fake(fail_builders={'build_grammar_console.py'}), []
    install(monkeypatch, fake, pushes)
    rc = _run_main(monkeypatch, [D])
    assert rc != 0
    assert not pushes and not git_pushes(fake)


def test_arabizi_gaps_left_stop_the_push(repo, monkeypatch):
    work = Path(RL.WORK)
    old_readers(work, fresh_text(12))
    fake, pushes = Fake(gaps=3), []
    install(monkeypatch, fake, pushes)
    rc = _run_main(monkeypatch, [D])
    assert rc != 0
    assert not pushes and not git_pushes(fake)


def test_the_push_goes_through_the_publish_guard(repo, monkeypatch):
    work = Path(RL.WORK)
    old_readers(work, fresh_text(12))
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    assert _run_main(monkeypatch, [D]) == 0
    assert not git_pushes(fake)                       # never a bare `git push`
    assert pushes == [f'review_lesson {D}']


def test_a_reader_file_that_is_not_valid_json_fails_closed(repo, monkeypatch):
    work = Path(RL.WORK)
    (work / f'{D}.txt').write_text(fresh_text(12), encoding='utf-8')
    fake, pushes = Fake(), []

    def bad_claude(prompt, label, **kw):
        fake.claude_calls.append(label)
        for out in kw.get('outputs') or []:
            Path(out).write_text('{"date": "2026-09-30", "rows": [', encoding='utf-8')     # cut off mid-write
    install(monkeypatch, fake, pushes)
    monkeypatch.setattr(RL, 'claude', bad_claude)
    assert _run_main(monkeypatch, [D, '--no-push']) != 0


def test_third_reader_file_is_checked_against_its_own_shape(tmp_path):
    """Rule LS-07 (RULES.md S7 R3). 2026-10-02: r3 writes rulings/added (no rows); the old check wanted rows and failed every new lesson's review."""
    p = tmp_path / 'r3.json'
    p.write_text(json.dumps({'date': D, 'reader': 'r3', 'rulings': [{'id': 'D1', 'verdict': 'drop'}], 'added': []}), encoding='utf-8')
    assert RL.valid_reader_file(str(p), D, kind='third')
    assert not RL.valid_reader_file(str(p), D)                      # not a first/second reader file
    p.write_text(json.dumps({'date': D, 'rows': []}), encoding='utf-8')
    assert not RL.valid_reader_file(str(p), D, kind='third')        # no rulings list
    p.write_text(json.dumps({'date': '2026-01-01', 'rulings': []}), encoding='utf-8')
    assert not RL.valid_reader_file(str(p), D, kind='third')        # another lesson
    p.write_text('{"date": "2026-09-30", "rulings": [', encoding='utf-8')
    assert not RL.valid_reader_file(str(p), D, kind='third')        # cut off


def test_a_real_shaped_third_reader_settles_the_review(repo, monkeypatch):
    (Path(RL.WORK) / f'{D}.txt').write_text(fresh_text(12), encoding='utf-8')
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    assert _run_main(monkeypatch, [D, '--no-push']) == 0
    assert (Path(RL.WORK) / f'{D}.r3.json').exists() and not (Path(RL.WORK) / f'{D}.r3.invalid.json').exists()


def test_transcript_text_matches_full_audit_prep(repo, monkeypatch):
    """The freshness check compares against exactly what full_audit_prep writes for the readers."""
    monkeypatch.setattr(P, 'DATES', [D])
    P.main()
    assert Path(RL.WORK, f'{D}.txt').read_text(encoding='utf-8') == RL.transcript_text(D)


def _run_main(monkeypatch, argv):
    monkeypatch.setattr(sys, 'argv', ['review_lesson.py', *argv])
    return RL.main()


def test_a_run_that_stops_early_keeps_the_evidence_that_the_readers_are_stale(repo, monkeypatch):
    """A dry-run rewrites the transcript dump; the old readers must still count as stale afterwards."""
    work = Path(RL.WORK)
    old_readers(work, fresh_text(8))
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    assert _run_main(monkeypatch, [D, '--dry-run']) == 2
    assert RL.readers_read_current(D) is not None
    assert _run_main(monkeypatch, [D, '--dry-run']) == 2          # still stale on the second try


def test_source_audit_and_second_judge_run_for_every_new_lesson():
    """Eng audit 2026-09-29 (decisions 3 + 5): the same-day review must run the raw-audio source audit and the Codex
    re-judge for the new lesson, and rebuild Amal's check list, before the pages are committed."""
    import re
    src = (Path(__file__).resolve().parents[1] / "scripts" / "review_lesson.py").read_text(encoding="utf-8")
    body = src[src.index("def main"):]
    i_src, i_codex, i_list, i_git = (body.index('"source_audit.py"'), body.index('"codex_rejudge.py"), check'),
                                     body.index('"--list"'), body.index("# 8 git"))
    assert i_src < i_codex < i_list < i_git
    assert re.search(r'failures\.append\(f"source_audit\.py', body)


def test_a_second_new_word_pass_replaces_the_first_pass_failures():
    """2026-12-02: 12-01's 3 unjudged taught words were moved to not_taught by the cross-check; the second pass found
    none, but the first pass's failure stayed and blocked the push. Other failures (and the cross-check's) are kept."""
    first = ["taught words: 3 word(s) Amal taught on 2026-12-01 not judged against the Doc (AM-19)",
             "new words: 2 candidate(s) of 2026-12-01 not judged by the reader",
             "source_audit.py 2026-12-01 exit 1", "taught words cross-check (LS-09/LS-10): x"]
    assert RL.rejudged_failures(first, []) == ["source_audit.py 2026-12-01 exit 1", "taught words cross-check (LS-09/LS-10): x"]
    still = "taught words: 1 word(s) Amal taught on 2026-12-01 not judged against the Doc (AM-19)"
    assert RL.rejudged_failures(first, [still])[-1] == still


def test_shaky_words_are_rebuilt_after_the_last_page_rebuild_and_before_the_commit():
    """2026-12-02: the reviews of 11-30 / 12-01 changed both lessons' error rows after the hourly job built
    shaky-words.json; the review committed without rebuilding it and the publish guard's test failed."""
    src = (Path(__file__).resolve().parents[1] / "scripts" / "review_lesson.py").read_text(encoding="utf-8")
    body = src[src.index("def main"):]
    i_last_pages = body.rindex('"build_lessons_page_data.py"')
    i_shaky = body.index('"build_student_data.py"), "--offline"')
    assert i_last_pages < i_shaky < body.index("# 8 git")


# ---------------------------------------------------------------- LS-01: the lesson type is read the same day
def test_ls_01_the_same_day_review_reads_the_lesson_type_and_taught_words(repo, monkeypatch):
    """LS-01 (Medi 2026-10-02 "You need to tell from context when shes teaching me new words"): step 2b runs the type
    reader and its file is what the page builder reads."""
    (Path(RL.WORK) / f'{D}.txt').write_text(fresh_text(12), encoding='utf-8')
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    assert _run_main(monkeypatch, [D, '--no-push']) == 0
    assert f'{D} lesson type' in fake.claude_calls
    import lesson_type_read as LTR
    read, why = LTR.load(D, str(repo))
    assert read and read['type'] == 'review-grammar' and not why
    assert D in LTR.load_all(str(repo))


def test_ls_01_a_type_reader_that_writes_nothing_or_the_default_fails_the_run(repo, monkeypatch):
    """LS-01 planted mistakes: no file, then the builder's 'free-speak, Not read yet' default written as a read. Both fail
    the run loudly (exit 1, no push) instead of silently publishing the default."""
    (Path(RL.WORK) / f'{D}.txt').write_text(fresh_text(12), encoding='utf-8')
    fake, pushes = Fake(), []
    install(monkeypatch, fake, pushes)
    real = fake.claude

    def no_type(prompt, label, **kw):
        if 'lesson type' in label:
            fake.claude_calls.append(label)
            return
        real(prompt, label, **kw)
    monkeypatch.setattr(RL, 'claude', no_type)
    assert _run_main(monkeypatch, [D]) == 1
    assert not pushes and not git_pushes(fake)

    def default_type(prompt, label, **kw):
        if 'lesson type' in label:
            Path(kw['outputs'][0]).write_text(json.dumps({**TYPE_READ, 'type': 'free-speak', 'review_mode': None,
                                                          'why': 'Not read yet: default until Claude reads this lesson.'}), encoding='utf-8')
            return
        real(prompt, label, **kw)
    monkeypatch.setattr(RL, 'claude', default_type)
    assert _run_main(monkeypatch, [D]) == 1
    assert not pushes


def test_ls_01_a_type_read_must_be_a_real_reading():
    """LS-01: the file shape is checked - a known type, a review mode for reviews, a reason that cites transcript times."""
    import lesson_type_read as LTR
    assert LTR.problems(TYPE_READ, D) == []
    assert LTR.problems({**TYPE_READ, 'type': 'grammar'}, D)                       # not one of the five types
    assert LTR.problems({**TYPE_READ, 'review_mode': None}, D)                     # a review needs speaking/listening
    assert LTR.problems({**TYPE_READ, 'why': 'It was a grammar review of el, clearly, the whole lesson.'}, D)   # no mm:ss
    assert LTR.problems({**TYPE_READ, 'date': '2026-10-01'}, D)                    # another lesson
    assert LTR.problems({**TYPE_READ, 'taught': [{'latin': 'Ana bakser'}]}, D)     # no arabic / review flag
    assert LTR.problems({**TYPE_READ, 'taught_words': None}, D)                    # [] when none, never missing


def test_ls_01_every_published_lesson_has_a_type_read():
    """LS-01 on the committed data: every lesson on the Lessons page carries a reading (hand dict or reader file), and
    10-01 (the first reader file) is the el- review, not the default free-speak."""
    root = Path(__file__).resolve().parents[1]
    L = json.loads((root / 'docs' / 'data' / 'lessons.json').read_text(encoding='utf-8'))['lessons']
    import publish_guard as G
    ok, detail = G.check_lesson_type_read(root)
    assert ok, detail
    one = next((x for x in L if x['date'] == '2026-10-01'), None)
    if one:
        assert one['type'] == 'review-grammar' and one['type_read_by']
