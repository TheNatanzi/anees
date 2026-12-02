"""Hourly: find every new lesson (Recall API + both Drive Meet folder styles), load it, publish. Replaces the
process_recall_queue + lesson_pipeline pair, which (a) only knew bots written in recall_bots.json (missed 09-14, 09-21),
(b) only scanned 'Meet Recordings' although Meet saves each call in 'Google Meet/<code> - <date>' since 09-10 (missed 09-18),
(c) stopped on the host's silent track ('Ray Adib' = wc@adibs.com).

  python scripts/hourly_lessons.py [--raw C:/dev/anees/data/lessons] [--dry-run] [--no-push]

Rules kept: a saved transcript is never re-made (scribe*.json reused); per-person tracks beat the mixed Meet recording
(a date with Recall tracks never uses the Meet file); Amal's chat sidecar is always merged; nothing is emailed or sent.
A Meet recording is only paid for when Amal typed in its chat or the 3-minute Arabic pre-check passes (lesson_pipeline).
"""
from __future__ import annotations

import argparse, datetime, json, os, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parent
DRIVE = Path(os.environ.get('ANEES_DRIVE', 'G:/My Drive'))
MEET_NAME = re.compile(r'^([a-z]{3}-[a-z]{4}-[a-z]{3}) \((\d{4}-\d{2}-\d{2}) (\d{2})[ :](\d{2}) GMT[-+]\d+\)( \(\d+\))?$')
MIN_BYTES = 20_000_000
AUTO_START = '2026-09-10'          # earlier recordings were all decided by hand (see plan/LESSON-INVENTORY-2026-09-23.md)
CHAT_LATE_START = '2026-09-29'     # late-chat merge: lessons the hourly job loaded (Medi decision 7); 09-30's chat never reached its page


def log(*parts):
    print(datetime.datetime.now().strftime('%H:%M:%S'), *parts, flush=True)


# ---------- discovery (pure, tested) ----------

def bot_date(bot, tz_hours=-7):
    meta = (bot.get('metadata') or {}).get('anees_lesson')
    if meta:
        return meta
    stamp = bot.get('join_at') or ((bot.get('status_changes') or [{}])[0].get('created_at'))
    t = datetime.datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    try:
        from zoneinfo import ZoneInfo                # Pacific civil time: -7 in summer, -8 in winter (Codex 2026-09-23)
        return t.astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat()
    except Exception:
        return t.astimezone(datetime.timezone(datetime.timedelta(hours=tz_hours))).date().isoformat()


def merge_bots(ledger, bots):
    """Ledger rows for every API bot that the ledger does not know yet (the 09-14 and 09-21 misses)."""
    known = {e.get('bot_id') for e in ledger}
    new = []
    for b in bots:
        if b['id'] in known:
            continue
        mu = b.get('meeting_url')
        url = 'https://meet.google.com/' + mu['meeting_id'] if isinstance(mu, dict) and mu.get('meeting_id') else mu
        new.append({'t': str(b.get('join_at') or '')[:19], 'bot_id': b['id'], 'date': bot_date(b), 'meeting_url': url,
                    'found': 'Recall API list (hourly discovery)'})
    return new


def meet_recordings(drive):
    """Every host Meet recording in 'Meet Recordings/' AND 'Google Meet/<code> - <date>/' -> [(path, code, date, hhmm)]."""
    out = []
    folders = [drive / 'Meet Recordings'] + sorted(p for p in (drive / 'Google Meet').glob('*') if p.is_dir())
    for folder in folders:
        if not folder.exists():
            continue
        for p in sorted(folder.iterdir()):
            m = MEET_NAME.match(p.name)
            if m and p.is_file() and p.stat().st_size >= MIN_BYTES:
                out.append((p, m.group(1), m.group(2), m.group(3) + m.group(4)))
    return out


def chat_has_tutor(recording):
    import build_lesson_page as P
    side = recording.parent / (recording.name + ' - Chat Transcript')
    return side.exists() and any(c['who'] == 'Amal' for c in P.parse_chat(side.read_text(encoding='utf-8', errors='replace')))


def page_chat_lines(date, root=None):
    """How many Meet chat lines the published lesson page carries (rule PG-47); 0 when there is no page."""
    p = Path(root or ROOT) / 'docs' / 'lessons' / f'{date}.html'
    return p.read_text(encoding='utf-8').count('class="chat"') if p.exists() else 0


def plan(ledger, bots, recordings, loaded_dates, raw, decided=(), half_done=(), has_chat=None, page_chat=None):
    """What this hour should do. Tracks win over a Meet file; a loaded date is never re-transcribed.
    half_done = dates with a database row but no published page (a run that failed after loading): republish them.
    chat = a Recall-tracks lesson loaded before the host Meet recording reached Drive (Meet uploads it ~1 h after the call,
    the Recall tracks are ready sooner): once its '- Chat Transcript' with Amal's lines lands, the page is re-made with
    her typed lines (load_lesson --page-only, events untouched) and the lesson is re-fed + re-read. Marker: the raw
    folder's meet-chat-transcript.txt, which load_lesson writes when it merges a chat - AND the published page carrying the
    chat lines (page_chat): rule PG-47, 2026-10-08's 64 typed lines were merged at 16:21 but a rebase kept master's chat-less
    page (G1, the page had been committed before the chat landed) and the marker stopped the step from ever running again."""
    has_chat = has_chat or chat_has_tutor
    page_chat = page_chat or page_chat_lines
    todo, new_rows = [{'kind': 'republish', 'date': d} for d in sorted(half_done)], merge_bots(ledger, bots)
    loaded_dates = set(loaded_dates) | set(half_done)
    for d in sorted({r[2] for r in recordings}):
        if (d >= CHAT_LATE_START and d in loaded_dates and d not in half_done and (Path(raw) / d / 'tracks' / 'tracks.json').exists()
                and not ((Path(raw) / d / 'meet-chat-transcript.txt').exists() and page_chat(d))
                and any(r[2] == d and has_chat(r[0]) for r in recordings)):
            todo.append({'kind': 'chat', 'date': d})
    by_bot = {b['id']: b for b in bots}
    track_dates = set()
    for e in ledger + new_rows:
        d = e['date']
        if d < AUTO_START:
            continue
        track_dates.add(d)
        if d in loaded_dates:
            continue
        b = by_bot.get(e['bot_id'])
        codes = [s.get('code') for s in (b or {}).get('status_changes', [])]
        if b is not None and (codes[-1:] or [None])[0] != 'done':
            continue                              # still in the call / processing on Recall's side
        if b is not None and 'in_call_recording' not in codes:
            continue                              # LS-17: a bot that never recorded (left the waiting room, wrong meeting:
                                                  # 2026-10-14 bot f4a29aaf) has no tracks - another bot or the Meet file is used
        todo.append({'kind': 'tracks', 'date': d, 'bot_id': e['bot_id']})
    for path, code, d, hhmm in recordings:
        if d < AUTO_START or d in loaded_dates or d in track_dates or path.name in decided:
            continue
        if any(t['date'] == d for t in todo):
            continue
        todo.append({'kind': 'meet', 'date': d, 'path': str(path), 'code': code, 'hhmm': hhmm})
    return new_rows, todo


# ---------- actions ----------

def recall_bots():
    import recall_bot as R, requests
    url, out = f'{R.BASE}/bot/', []
    while url:
        r = requests.get(url, headers=R._h(), timeout=60); r.raise_for_status(); j = r.json()
        out += j.get('results', []); url = j.get('next')
    return out


def transcribe_once(out, mp3, label):
    """Never re-make a saved transcript (2026-09-05: a re-run on the mixed audio overwrote clean tracks)."""
    import hashlib, lesson_pipeline as lp
    if out.exists():
        log('reusing', out.name); return
    log('transcribing', label, mp3.name)
    res = lp.transcribe(mp3)
    out.write_text(json.dumps(res, ensure_ascii=False), encoding='utf-8')
    sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
    out.with_name(out.stem + '.provenance.json').write_text(json.dumps({
        'source_file': str(mp3), 'source_sha256': sha(mp3), 'provider': 'ElevenLabs Scribe v2', 'response_sha256': sha(out),
        'audio_duration_secs': res.get('audio_duration_secs'), 'language_code': res.get('language_code'),
        'words': sum(1 for w in res.get('words', []) if w.get('type') == 'word')}, indent=2), encoding='utf-8')
    try:     # run log (scripts/track.py): the saved transcript's path + sha256 and the model that answered (AI review 09-27)
        import track
        date = next((p for p in (out.parent.name, out.parent.parent.name) if re.fullmatch(r'20\d\d-\d\d-\d\d', p)), None)
        track.log_run('scribe.saved', date, kind='ingest', provider='elevenlabs', request_model='scribe_v2',
                      response_model=res.get('model_id') or 'scribe_v2', inputs=[mp3], outputs=[out],
                      params={'label': label, 'language_code': res.get('language_code')})
    except Exception as e:
        log('run log line not written:', e)


def meet_for(date, recordings):
    """The host recording of a lesson date (the one whose chat has Amal, else the longest)."""
    same = [r for r in recordings if r[2] == date]
    same.sort(key=lambda r: (not chat_has_tutor(r[0]), -r[0].stat().st_size))
    return same[0][0] if same else None


def longest_tracks(tracks):
    """{'Amal': track, 'Medi': track}: each person's longest recording (the host's silent track is skipped)."""
    return {who: trks[0] for who, trks in person_tracks(tracks).items()}


MIN_EXTRA_S = 3.0      # a reconnect recording shorter than this holds no speech worth a paid call


def person_tracks(tracks):
    """{'Amal': [longest, other...], 'Medi': [...]}: EVERY recording of each person (rule TR-17). A reconnect to the Meet
    makes a new track per person; before 2026-10-02 only the longest was transcribed, so Amal's first 20 min of 10-01
    (00:00-20:37, where she taught mitshajje3) never reached the transcript. The host's silent track is skipped."""
    import load_lesson as L
    out = {}
    for trk in tracks:
        who = L._person(trk['participant'])
        if who:
            out.setdefault(who, []).append(trk)
    for trks in out.values():
        trks.sort(key=lambda t: -(t.get('duration_s') or 0))
    return out


def track_transcripts(lesson_dir, tracks, min_extra_s=MIN_EXTRA_S):
    """[(out_json, track, who)] for every recording of each person (rule TR-17): the longest -> scribe_<who>.json (as
    before), every other one -> scribe_<who>_seg<start>.json, which load_lesson.add_segments places on the lesson clock
    by its own start offset. transcribe_once never pays twice for one file."""
    out = []
    for who, trks in person_tracks(tracks).items():
        out.append((Path(lesson_dir) / f'scribe_{who}.json', trks[0], who))
        for t in trks[1:]:
            if (t.get('duration_s') or 0) < min_extra_s:
                continue
            start = int(float((t.get('start') or {}).get('relative') or 0))
            out.append((Path(lesson_dir) / f'scribe_{who}_seg{start}.json', t, who))
    return out


def recording_file(lesson_dir, item):
    """The audio of one untranscribed recording: lessons before 09-18 reused one file name for every connection of a
    person (the file holds the longest), so a short one is its cut-out under tracks/recovered/ (recovery.json)."""
    d = Path(lesson_dir)
    rec = d / 'tracks' / 'recovered' / 'recovery.json'
    if rec.exists():
        import load_lesson as L
        for r in json.loads(rec.read_text(encoding='utf-8')).get('recovered') or []:
            if L._person(r.get('participant')) == item['who'] and abs(float(r['start']['relative']) - item['start_s']) < 1:
                return d / 'tracks' / 'recovered' / Path(r['file']).name
    return d / 'tracks' / item['file']


def fill_missing_recordings(raw, loaded, transcribe=None, log=log):
    """Rule TR-17 (Medi 2026-10-02: "fill always fill and be complete"): every hour, every untranscribed recording of every
    loaded lesson (scripts/missing_recordings.py) is transcribed as scribe_<who>_seg<start>.json - no per-lesson approval;
    the project's spending cap (pipeline_ext, 90 % of the cap) is the only stop. Returns (dates whose transcripts grew,
    LS-04 problems: one per lesson that is still missing audio, e.g. '09-26 lesson missing 18.6 min of audio: ...')."""
    import missing_recordings as MR
    import lesson_alerts as A
    transcribe = transcribe or transcribe_once
    grown, problems, left = set(), [], {}
    for m in MR.missing(raw):
        d = m['date']
        if d not in loaded or not (Path(raw) / d / f"scribe_{m['who']}.json").exists():
            continue                                    # a lesson not loaded yet goes through the normal tracks load
        out = Path(raw) / d / f"scribe_{m['who']}_seg{int(m['start_s'])}.json"
        try:
            f = recording_file(Path(raw) / d, m)
            if not f.exists():
                raise FileNotFoundError(f'no such file: {f.name} (.mp3)')
            transcribe(out, f, m['who'])
            grown.add(d)
        except (Exception, SystemExit) as e:           # lesson_pipeline.transcribe exits when the key is missing
            log('missing recording not transcribed', d, m['who'], m['file'], e)
            cause = 'the spending cap was reached' if 'budget' in str(e).lower() else A.plain_cause(e)
            x = left.setdefault(d, {'min': 0.0, 'cause': cause})
            x['min'] += m['duration_s'] / 60
    for d, x in sorted(left.items()):
        problems.append({'key': 'audio:' + d, 'kind': 'missing-audio', 'date': d, 'minutes': round(x['min'], 1), 'cause': x['cause']})
    return sorted(grown), problems


def load(date, lesson_dir, work, meet, apply, page_only=False, reconcile=False):
    cmd = [sys.executable, str(HERE / 'load_lesson.py'), date, '--raw', str(lesson_dir), '--work', str(work)]
    if meet:
        cmd += ['--meet', str(meet)]
    if apply:
        cmd += ['--apply']
    if page_only:
        cmd += ['--page-only']
    if reconcile:
        cmd += ['--reconcile-tracks']
    out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', cwd=ROOT)
    if out.returncode:
        raise RuntimeError(out.stderr[-800:])
    return json.loads(out.stdout)


def build_clips(dates, raw, work):
    """Word Bank excerpts for every learner event (build_audit_audio.py). The audio map lives with the raw archive
    (raw/audio-source-map.json, first written 2026-09-23); new lessons' recordings are hashed into it."""
    import hashlib
    review = json.loads((ROOT / 'docs/data/word-bank-review.json').read_text(encoding='utf-8'))
    events = json.loads((ROOT / 'docs/data/word-bank-evidence.json').read_text(encoding='utf-8'))['events']
    audited = [{**e, **review['patches'].get(e['id'], {}).get('changes', {})} for e in events] + [x['event'] for x in review['additions']]
    cw = work / 'clipbuild'
    (cw / 'audit-audio').mkdir(parents=True, exist_ok=True)
    (cw / 'audited-events.json').write_text(json.dumps(audited, ensure_ascii=False), encoding='utf-8')
    mp = raw / 'audio-source-map.json'
    amap = json.loads(mp.read_text(encoding='utf-8')) if mp.exists() else {}
    for d in dates:
        for f in list((raw / d).glob('tracks/*.mp3')) + list((raw / d).glob('meet-*/audio.mp3')) + list((raw / d).glob('tracks/recovered/*.mp3')):
            amap.setdefault(hashlib.sha256(f.read_bytes()).hexdigest(), str(f))
    mp.write_text(json.dumps(amap, indent=2), encoding='utf-8')
    (cw / 'audio-source-map.json').write_text(json.dumps(amap, indent=2), encoding='utf-8')
    subprocess.run([sys.executable, str(HERE / 'build_audit_audio.py'), str(cw)], check=True, cwd=ROOT, capture_output=True)


NODE = os.environ.get('ANEES_NODE') or (r'C:\dev\tools\node-v24.18.0-win-x64\node.exe' if os.path.exists(r'C:\dev\tools\node-v24.18.0-win-x64\node.exe') else 'node')
# 2026-10-06: OFF. From 10-03 to 10-06 the hourly job re-read 11 settled lessons because Medi's transcript corrections (TR-18/19,
# ~20 lines a lesson) changed their dumps: the readers returned 471 rows where 591 stood, uids moved, Amal's rulings and
# duplicates.json pointed at rows that no longer existed, full_audit_build exited 1 and every publish was blocked. A finished
# review is re-read only when a person runs scripts/review_lesson.py <date>; the guard's review_freshness check still says
# which lessons read an older transcript. A review that never FINISHED still runs by itself (pending_reviews 'never').
AUTO_REREVIEW = False


def run_step(name, cmd, failures, timeout=None, capture=True):
    """One build step. Fail closed (engineering audit 2026-09-29): a non-zero exit, a crash or a timeout is recorded in
    `failures` (which blocks the push and is retried next hour), never ignored and never raised."""
    try:
        kw = dict(capture_output=True, text=True, encoding='utf-8', errors='replace') if capture else {}
        r = subprocess.run(cmd, cwd=ROOT, timeout=timeout, **kw)
    except Exception as e:
        failures.append(f'{name} failed ({type(e).__name__}: {str(e)[:200]})'); log('FAILED', name, e)
        return None
    if r.returncode:
        tail = ((getattr(r, 'stderr', None) or getattr(r, 'stdout', None) or '').strip().splitlines() or [''])[-1][:200]
        failures.append(f'{name} exit {r.returncode}' + (f': {tail}' if tail else '')); log('FAILED', name, 'exit', r.returncode, tail)
    return r


def refresh_published(dates, raw, work):
    """Everything a lesson feeds, for `dates`: Word Bank evidence + review, clips, silent credits, reliability audit,
    lesson data, sentence ladder, build stamp, then the same-day review (two readers -> third -> pages -> Amal's items).
    Returns the failed steps (empty = all fed). Before 2026-09-29 the ladder and the review were 'never blocks the
    publish' (check=False): a failure published a lesson missing from pages and the review was never retried."""
    failures = []
    try:
        import speaking_snapshot
        # paged, never one rpc/speaking_snapshot call: from lesson 2026-10-01 on the single call hit the statement timeout
        # on every try and the lesson stayed blocked (freshness audit 2026-10-02; scripts/speaking_snapshot.py)
        events = speaking_snapshot.events(retries=4)
        # only lessons this tree has a page for (+ this batch): a lesson another run loaded into the database but has not
        # published yet has no reviewed overlay here, and its events failed the Word Bank integrity check (2026-10-02)
        events = [e for e in events if e['lesson_date'] in dates or (ROOT / 'docs' / 'lessons' / f"{e['lesson_date']}.html").exists()]
        (ROOT / 'docs/data/word-bank-evidence.json').write_text(
            json.dumps({'version': datetime.date.today().isoformat(), 'events': events}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    except Exception as e:
        failures.append(f'speaking snapshot (Word Bank evidence) failed: {type(e).__name__}: {str(e)[:200]}')
        log('FAILED speaking snapshot', e)
        return failures                                                  # nothing below is right without it
    run_step('review_new_lessons.py', [sys.executable, str(HERE / 'review_new_lessons.py'), *dates], failures)
    try:
        build_clips(dates, raw, work)
    except Exception as e:
        failures.append(f'build_audit_audio.py (Word Bank clips) failed: {type(e).__name__}: {str(e)[:200]}'); log('FAILED clips', e)
    track_dates = [d for d in dates if (raw / d / 'tracks' / 'tracks.json').exists()]
    if track_dates:
        run_step('review_silent_credits.py', [sys.executable, str(HERE / 'review_silent_credits.py'), '--raw', str(raw), '--work', str(work), *track_dates], failures)
    # unresolved / on-hold word events get their audit bins (Medi 2026-09-28); was never in the hourly path, so a new
    # lesson's events stayed un-binned and tests/test_vocab_audit.py went red (eng audit 2026-09-29, area 4)
    run_step('audit_vocab_unresolved.py', [sys.executable, str(HERE / 'audit_vocab_unresolved.py')], failures)
    # the Word Bank audit reads the overlay AFTER the unresolved-word bins (2026-10-02: run before them it counted a
    # restart as Correct and accuracy_gates blocked the publish: 10-01 words.right 88 vs audit 89)
    run_step('audit_word_bank_reliability.cjs', [NODE, str(HERE / 'audit_word_bank_reliability.cjs'), str(ROOT / 'docs/data/word-bank-evidence.json')], failures)
    # PR-15: Medi's transcript corrections (fail-open: a missing table or bad row never stops the hour)
    run_step('medi_corrections.py pull', [sys.executable, str(HERE / 'medi_corrections.py'), 'pull'], failures)
    # grammar uses (the Grammar % denominator): was never run by the hourly job - 09-28 went live with uses/pct = None
    run_step('detect_grammar_usage.py', [sys.executable, str(HERE / 'detect_grammar_usage.py')], failures)
    run_step('build_lessons_page_data.py', [sys.executable, str(HERE / 'build_lessons_page_data.py')], failures)   # the transcript on the lesson clock, for the readers
    run_step('build_sentence_ladder.py', [sys.executable, str(HERE / 'build_sentence_ladder.py')], failures, timeout=900)
    run_step('write_build.py', [sys.executable, str(HERE / 'write_build.py')], failures)
    # Same-day review (full audit step 8, Medi 2026-09-25): two readers -> third reader -> pages -> Amal's line items.
    # Its own log lines go to this log (not captured). A failure blocks the push and is retried every hour until it passes.
    for d in dates:
        run_step(f'review_lesson.py {d}', [sys.executable, str(HERE / 'review_lesson.py'), d, '--no-push'], failures, timeout=3 * 3600, capture=False)
    return failures


def _commit(paths, message):
    """Stage + commit (never push: the one push of a run goes through scripts/publish_guard.py). Returns True if a commit was made."""
    run = lambda *c: subprocess.run(['git', *c], cwd=ROOT, capture_output=True, text=True)
    run('add', *paths)
    return run('commit', '-m', message + '\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>').returncode == 0


# what the Tutor refresh rebuilds (data/accuracy: accuracy_gates annotate rewrites the verification queue on every
# lesson-data build; left uncommitted it made the guard's clean-tree check block every later hour)
TUTOR_PATHS = ['docs/data', 'docs/amal/grammar-rules.html', 'data/full-audit-2026-09-26.json', 'data/accuracy', 'RULE-BOOK.md',
               'data/lesson-work/ledger', 'data/lesson-work/ledger-amal.json',
               'data/lesson-work/translations/tutor.json',   # PG-48: English of her card lines; LS-11: the lesson ledgers change with every build of the lesson data
               'data/lesson-work/review-grades', 'data/lesson-work/tutor-grammar', 'data/lesson-work/full-audit/buckets.md', 'data/budget.json', 'data/runs']   # AM-29: her key-check answers + key; PG-46: a frozen exam key written by review_grades.py
# everything a run may build that the site or the guard reads: committed before the run's one push
BUILT_PATHS = ['docs', 'RULE-BOOK.md', 'data/full-audit-2026-09-26.json', 'data/accuracy', 'data/lesson-work/full-audit', 'data/lesson-work/ledger', 'data/lesson-work/ledger-amal.json', 'plan/FULL-AUDIT-2026-09-26.md',
               'data/budget.json', 'data/lessons/recall_bots.json', 'data/runs', 'data/decisions', 'data/backfill',
               'data/amal-trigger', 'data/vocab', 'data/lesson-work/amal-new-words', 'data/lesson-work/amal-new-words-verdicts.json',
               'data/lesson-work/rehear-status.json',   # PG-27: a new lesson's pending row (scripts/rehear_status.py, via build_lessons_page_data.py)
               'data/lesson-work/rehear', 'data/lesson-work/transcript-fixes.json']   # TR-29: the second listen's runs, money record, applied rows


def tutor_refresh(no_push=False, rebuild_all=False):
    """Every hour (2026-09-26): apply Amal's new taps (review page + after links) to the audit and pages, then rebuild the
    Tutor page data, commit, and publish through the guard right away (her taps should not wait for a long lesson run).
    Returns the failed steps (fail closed: they block the push and make the next hour rebuild everything the taps feed)."""
    failures = []
    try:
        run_step('apply_amal_audit_rulings.py', [sys.executable, str(HERE / 'apply_amal_audit_rulings.py')], failures, timeout=1800)
        # LS-11: a lesson ledger older than its inputs (a vocabulary import, a ruling file, a rebase that brought master's
        # inputs) would block every publish; it is rebuilt here, every hour, before anything is checked
        try:
            import lesson_ledger as LL
            stale = bool(LL.check(ROOT))      # any ledger problem: a rebuild is the fix (Codex 2026-10-02: not only staleness)
        except Exception as e:
            stale = True
            log('lesson ledger check crashed, rebuilding:', e)
        if stale and not rebuild_all:
            log('lesson ledger older than its inputs: rebuilding the lesson data')
        if rebuild_all or stale:  # an earlier hour failed: rebuild everything that reads the audit, not only on new taps
            # GR-37: the use counter reads the audit Amal's taps just changed, before the lesson data is rebuilt
            for s in ('detect_grammar_usage.py', 'build_amal_review.py', 'build_lessons_page_data.py', 'build_grammar_console.py', 'build_amal_grammar_rules.py'):
                run_step(s, [sys.executable, str(HERE / s)], failures, timeout=1800)
        # AM-31: her 'Add grammar' rows -> Claude's proposals -> her yes = a bucket; the rules pages follow
        run_step('tutor_grammar.py pull', [sys.executable, str(HERE / 'tutor_grammar.py'), 'pull'], failures, timeout=900)
        for s in ('build_grammar_buckets.py', 'build_grammar_console.py', 'build_amal_grammar_rules.py'):
            run_step(s, [sys.executable, str(HERE / s)], failures, timeout=600)
        run_step('build_tutor_more_check.py', [sys.executable, str(HERE / 'build_tutor_more_check.py')], failures, timeout=120)   # AM-36: 'clip too short' cards go back to her first
        run_step('amal_review_link.py --renew', [sys.executable, str(HERE / 'amal_review_link.py'), '--renew'], failures, timeout=120)   # her review link never runs out under her (10-26)
        run_step('build_tutor_data.py', [sys.executable, str(HERE / 'build_tutor_data.py')], failures, timeout=300)
        run_step('translate_lines.py tutor', [sys.executable, str(HERE / 'translate_lines.py'), 'tutor'], failures, timeout=900)   # PG-48: English under every line on her cards (new lines only)
        run_step('build_student_data.py', [sys.executable, str(HERE / 'build_student_data.py')], failures, timeout=300)   # Student tab + her uploads (Medi 2026-10-05)
        run_step('build_tutor_weak.py', [sys.executable, str(HERE / 'build_tutor_weak.py')], failures, timeout=300)   # PG-30: her Grammar / Vocab / Decay tabs
        run_step('build_tutor_key_check.py pull', [sys.executable, str(HERE / 'build_tutor_key_check.py'), 'pull'], failures, timeout=120)   # AM-29: her key-check taps -> data/ (read-only)
        run_step('build_tutor_note_check.py pull', [sys.executable, str(HERE / 'build_tutor_note_check.py'), 'pull'], failures, timeout=120)   # AM-30: her answers on his notes -> data/ (read-only; they hold the grade)
        run_step('review_grades.py', [sys.executable, str(HERE / 'review_grades.py')], failures, timeout=300)   # PG-46: the grade book (AI Reports › Grades), today's page vs his full reviews
        # rule PG-16: the rule book (docs/rules.html + RULE-BOOK.md) is rebuilt from rules/registry.json every hour
        run_step('build_rule_book.py', [sys.executable, str(HERE / 'build_rule_book.py')], failures)
        paths = [p for p in TUTOR_PATHS if (ROOT / p).exists()]
        changed = subprocess.run(['git', 'status', '--porcelain', '--', *paths], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        if not changed:
            return failures
        _commit(paths, "Amal's answers applied + Tutor page refreshed by the hourly job")
        if not no_push:
            publish('hourly: tutor refresh', failures)
        log('tutor_refresh:', changed.count('\n') + 1, 'files', ('FAILED ' + '; '.join(failures)) if failures else '')
    except Exception as e:
        failures.append(f'tutor_refresh crashed: {type(e).__name__}: {str(e)[:200]}'); log('tutor_refresh failed', e)
    return failures


def decisions_refresh(no_push=False):
    """After the lessons (AI tracking, plan/AI-ENGINEERING-REVIEW-2026-09-27.md item 2): pull Amal's answers and Medi's swipes
    into data/decisions (read-only, anon key) and commit the decision + run logs, so the clone is clean for the next hour.
    Append-only JSONL with a union merge driver (data/*/.gitattributes). Logs only (no page reads them): a failure is
    logged, never blocks. Pushed with the run's one guarded push."""
    try:
        r = subprocess.run([sys.executable, str(HERE / 'pull_decisions.py')], cwd=ROOT, timeout=300, capture_output=True, text=True)
        if r.returncode:
            log('decisions_refresh: pull_decisions exit', r.returncode, (r.stderr or '').strip()[-200:])
        paths = [p for p in ('data/decisions', 'data/runs') if (ROOT / p).exists()]
        changed = paths and subprocess.run(['git', 'status', '--porcelain', '--', *paths], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        if changed:
            _commit(paths, 'AI run + decision logs by the hourly job')
            log('decisions_refresh: logged', changed.count('\n') + 1, 'files')
    except Exception as e:
        log('decisions_refresh failed', e)


def gap_fill_refresh(raw, no_push=False, rebuild=False):
    """Meet gap filler (scripts/fill_meet_gaps.py, Medi 2026-09-28 "do it"): pending entries of data/backfill/meet_gaps.json
    get the missing speaker's side from the mixed Meet recording (one budget-checked Scribe call per gap, run-logged as
    meet_gap_fill). When an entry finishes (or an earlier rebuild failed: rebuild=True), the lesson data + sentence ladder
    are rebuilt and committed; r['failures'] lists failed rebuilds (they block the push, retried next hour). A crash of
    the filler itself changes no page: logged, returns None. Without a key it pays nothing (entries stay pending)."""
    try:
        import fill_meet_gaps as F
        r = dict(F.process_queue(drive=DRIVE, raw=Path(raw)) or {})
        r['failures'] = []
        if not r.get('changed') and not rebuild:
            return r
        if r.get('done') or rebuild:
            run_step('build_lessons_page_data.py (gap fill)', [sys.executable, str(HERE / 'build_lessons_page_data.py')], r['failures'], timeout=1800)
            run_step('build_sentence_ladder.py (gap fill)', [sys.executable, str(HERE / 'build_sentence_ladder.py')], r['failures'], timeout=900)
        paths = [p for p in ('data/backfill', 'data/budget.json', 'data/runs', 'docs/data/lessons.json', 'docs/data/lessons',
                             'docs/data/sentence-ladder.json', 'docs/data/sentence-ladder') if (ROOT / p).exists()]
        changed = subprocess.run(['git', 'status', '--porcelain', '--', *paths], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        if changed:
            _commit(paths, f"Meet gap fill: {', '.join(r.get('done') or []) or 'queue updated'} by the hourly job")
        log('gap_fill_refresh: done', r.get('done'), 'failed', r.get('failed'), *(['| rebuild FAILED:', '; '.join(r['failures'])] if r['failures'] else []))
        return r
    except Exception as e:
        log('gap_fill_refresh failed', e)
        return None


def commit_lessons(dates):
    """Commit the loaded lessons (was publish(): it pushed straight to master; the push is now the run's one guarded push)."""
    run = lambda *c: subprocess.run(['git', *c], cwd=ROOT, capture_output=True, text=True)
    # data/budget.json: transcribing writes the cost log; left unstaged it made 'pull --rebase' refuse (exit 128) and the
    # 2026-09-23 lesson commit never reached master (2026-09-24 fix; --autostash covers any other stray edit).
    run('add', 'docs/data', 'docs/js/build.js', 'data/lessons/recall_bots.json', 'data/budget.json',
        *[p for p in ('data/lesson-work/rehear-status.json',) if (ROOT / p).exists()],   # PG-27: the new lesson's pending row
        *[f'docs/lessons/{d}.html' for d in dates if (ROOT / 'docs' / 'lessons' / f'{d}.html').exists()],
        *[p for p in ('data/runs', 'data/decisions') if (ROOT / p).exists()])   # AI run + decision logs ride along (append-only)
    run('add', '-f', *[f'docs/lessons/{d}/audio/lesson.mp3' for d in dates if (ROOT / 'docs' / 'lessons' / d / 'audio' / 'lesson.mp3').exists()],
        *[f'docs/lessons/{d}/clips' for d in dates if (ROOT / 'docs' / 'lessons' / d / 'clips').exists()])
    return run('commit', '-m', f'Lessons {", ".join(dates)} loaded by the hourly job\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>').returncode == 0


# ---------- protocol §2.1 auto-freeze: the page a lesson was FIRST published with, for the grade book (PG-46) ----------

FIRST_DIR = 'data/lesson-work/review-grades'


def first_path(date, root=None):
    return Path(root or ROOT) / FIRST_DIR / f'{date}.first.json'


def published_dates(root=None, ref='origin/master'):
    """Lesson dates whose page data is on `ref` (docs/data/lessons/<date>.json)."""
    r = subprocess.run(['git', 'ls-tree', '--name-only', ref, 'docs/data/lessons/'], cwd=root or ROOT, capture_output=True,
                       text=True, encoding='utf-8', errors='replace')
    return {Path(x).stem for x in (getattr(r, 'stdout', '') or '').splitlines() if re.match(r'^20\d\d-\d\d-\d\d$', Path(x).stem)}


def freeze_first(before, root=None, sha=None, now=None):
    """Right BEFORE the guarded push (Codex review 2026-10-11: run after the push, it reached master one publish late):
    every lesson whose page data is in this commit (HEAD) but not on master yet (not in `before`) gets
    data/lesson-work/review-grades/<date>.first.json = {date, sha, published_utc, page}, committed so it goes out IN the
    same publish as the page. Until the lesson is on master the file follows the page about to be published (a blocked
    push, then a rebuilt page = the file is re-written to the page that really goes out); once the lesson is on master
    its date is in `before` and the file is never touched again. scripts/review_grades.py reads it as the exam's
    "before" instead of reconstructing the pipeline's first page from git. Returns the dates frozen."""
    root = Path(root or ROOT)
    git = lambda *c: subprocess.run(['git', *c], cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace')
    sha = sha or (getattr(git('rev-parse', 'HEAD'), 'stdout', '') or '').strip()
    made = []
    for d in sorted(published_dates(root, ref=sha) - set(before)):
        p = first_path(d, root)
        rel = p.relative_to(root).as_posix()
        if not getattr(git('cat-file', '-e', f'origin/master:{rel}'), 'returncode', 1):
            continue                                       # PR-26: master already has a first page: written once, never again
        r = git('show', f'{sha}:docs/data/lessons/{d}.json')
        try:
            page = json.loads(getattr(r, 'stdout', '') or '')
        except Exception:
            log('first-publish freeze: page data of', d, 'not readable at', sha[:12]); continue
        try:
            if json.loads(p.read_text(encoding='utf-8')).get('page') == page:
                continue                                   # already frozen on this very page
        except (OSError, ValueError):
            pass
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({'about': "The lesson page as the hourly job FIRST published it (protocol §2.1 auto-freeze; "
                                          "PG-46 grade book 'before'). Written once by scripts/hourly_lessons.py; never edited.",
                                 'date': d, 'sha': sha, 'published_utc': (now or datetime.datetime.now(datetime.timezone.utc))
                                 .isoformat(timespec='seconds').replace('+00:00', 'Z'), 'source': 'hourly first publish',
                                 'page': page}, ensure_ascii=False) + '\n', encoding='utf-8')
        made.append(d)
    if made:
        _commit([first_path(d, root).relative_to(root).as_posix() for d in made],
                f"Lesson {', '.join(made)}: first published page frozen for the grade book (hourly job)")
        log('first publish frozen for the grade book:', ', '.join(made))
    return made


def publish(source, failures):
    """The one door: the first-publish freeze of any lesson about to go live (committed, so it goes out in this same
    publish), then the publish guard's push."""
    import publish_guard as G
    try:
        freeze_first(published_dates(ROOT), ROOT)
    except Exception as e:
        log('first-publish freeze failed:', type(e).__name__, str(e)[:200])
    return G.guarded_push(ROOT, source=source, step_failures=failures, log=log)


def pending_reviews(root=None, include_changed=True):
    """Lessons (from AUTO_START) whose same-day review must run (again): never finished (no settled audit) first, then those
    whose transcript changed after the readers read it (only when include_changed; the hourly job passes AUTO_REREVIEW).
    [(date, why)], oldest first within each group."""
    root = Path(root or ROOT)
    work = root / 'data' / 'lesson-work' / 'full-audit'
    dates = sorted(p.stem for p in (root / 'docs' / 'lessons').glob('20??-??-??.html') if p.stem >= AUTO_START)
    never = [(d, 'the same-day review never finished (no settled audit)') for d in dates if not (work / f'{d}.settled.json').exists()]
    import review_lesson as RL
    changed = []
    for d in dates if include_changed else []:
        if (work / f'{d}.settled.json').exists():
            try:
                why = RL.readers_read_current(d, str(root))
            except Exception as e:
                why = f'transcript unreadable ({type(e).__name__})'
            if why:
                changed.append((d, why))
    return never + changed


def main():
    """One Anees job at a time: the hourly job waits up to 15 min for the shared lock the 15-minute Amal trigger uses."""
    import amal_trigger as T
    if '--dry-run' not in sys.argv and not T.acquire(wait_s=900):
        log('another Anees job has held the lock for 15 min; skipped this hour'); return 1
    try:
        return _main()
    finally:
        if '--dry-run' not in sys.argv:
            T.release()


def _main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--raw', default=os.environ.get('ANEES_RAW', str(ROOT / 'data' / 'lessons')))
    ap.add_argument('--work', default=str(ROOT / 'data' / 'lesson-work'))
    ap.add_argument('--dry-run', action='store_true'); ap.add_argument('--no-push', action='store_true')
    a = ap.parse_args()
    os.environ.setdefault('ANEES_STRICT', '1')        # builders fail closed instead of using silent offline fallbacks (eng audit 09-29)
    os.environ.setdefault('ANEES_TRIGGER', 'hourly')     # run log (scripts/track.py): every child call is tagged hourly
    import db, recall_bot as R
    import publish_guard as G
    import lesson_alerts as A
    raw, work = Path(a.raw), Path(a.work)
    R.LESSONS = raw
    ledger_path = ROOT / 'data' / 'lessons' / 'recall_bots.json'
    ledger = json.loads(ledger_path.read_text(encoding='utf-8-sig')) if ledger_path.exists() else []
    decided_path = raw / 'meet_decisions.json'
    decided = json.loads(decided_path.read_text(encoding='utf-8')) if decided_path.exists() else {}
    in_db = {r['date'] for r in db.select('lessons', {'select': 'date'}, retries=4)}
    published = {p.stem for p in (ROOT / 'docs' / 'lessons').glob('20??-??-??.html')}
    recordings = meet_recordings(DRIVE)
    new_rows, todo = plan(ledger, recall_bots(), recordings, in_db & published, raw, decided,
                          half_done={d for d in in_db - published if d >= AUTO_START})
    for r in new_rows:
        log('new Recall bot found in the API list', r['date'], r['bot_id'])
    if a.dry_run:
        print(json.dumps({'new_bots': new_rows, 'todo': todo, 'open_failures': G.open_failures(ROOT),
                          'pending_reviews': pending_reviews(ROOT)}, indent=1)); return 0
    open_before = G.open_failures(ROOT)          # failed steps of earlier hours: retried below, block every push until fixed
    if open_before:
        log('retrying failed steps of an earlier hour:', ', '.join(sorted(open_before)))
    run_failures = []
    f = tutor_refresh(no_push=a.no_push, rebuild_all='tutor' in open_before)   # Amal's taps -> scores + rules; Tutor page
    G.set_open_failures(ROOT, 'tutor', f); run_failures += f
    # Amal trigger (Medi M3 2026-09-29): any new/changed answer of hers in any source -> re-pull, rebuild, rescore, log.
    # Runs here every hour as the fallback for the 15-minute task (scripts/run_amal_trigger.ps1); this run's one guarded
    # push publishes it. A failed step keeps her old fingerprint, so the next run retries (open failure 'amal').
    try:
        import amal_trigger as T
        tr = T.run(publish=False, log=log)
        af = (tr.get('firing') or {}).get('failures') or []
    except Exception as e:
        af = [f'amal_trigger crashed: {type(e).__name__}: {str(e)[:200]}']
    G.set_open_failures(ROOT, 'amal', af); run_failures += af
    credits = A.elevenlabs_credits()      # every hour, before any transcribing: a free GET; None = unknown (no key / no network)

    def alerts(load_problems):
        """Rule LS-04: this hour's load failures + low credits -> docs/data/lesson-alerts.json (committed with the run's
        built files, so the run's one push carries it; an unchanged file makes no commit)."""
        probs = list(load_problems)
        low = A.credits_problem(credits)
        if low and not any(p['cause'] == 'voice-to-text credits ran out' for p in probs):
            probs.append(low)
        try:                                   # rule AM-20: Amal's Doc export missing or older than 2 h -> one line
            import doc_sync
            stale = doc_sync.stale_problem()
            if stale:
                probs.append(stale)
        except Exception as e:
            log('doc sync state not read:', e)
        try:                                   # the silent-stall alarm: one LS-04 line while the robot cannot publish
            import pipeline_health as PH
            stall = PH.alert_problem(PH.compute(ROOT))
            if stall:
                probs.append(stall)
        except Exception as e:
            log('pipeline health not read:', e)
        try:
            doc, changed, new = A.update(ROOT, probs, keep=() if credits is not None else ('credits',))
            for p in doc['problems']:
                log('ALERT', p['text'], '(since', str(p.get('since'))[:16] + ')', '(new)' if p['key'] in new else '')
        except Exception as e:
            log('lesson alerts not written:', e)

    if new_rows:
        ledger_path.write_text(json.dumps(sorted(ledger + new_rows, key=lambda e: e['t']), ensure_ascii=False, indent=1), encoding='utf-8')
    done, failures, load_problems = [], 0, []
    for t in todo:
        d = t['date']
        try:
            lesson_dir, meet = raw / d, meet_for(d, recordings)
            if t['kind'] == 'chat':
                # the host chat arrived after the lesson was loaded from its Recall tracks: page re-made with her lines
                receipt = load(d, lesson_dir, work, meet, apply=False, page_only=True)
                log('chat merged', d, receipt.get('chat_lines'), 'chat lines (host Meet recording landed after the load)')
                done.append(d)
                continue
            if t['kind'] == 'republish':
                if not (lesson_dir / 'tracks' / 'tracks.json').exists():
                    found = sorted(p.parent for p in lesson_dir.glob('meet-*/scribe.json'))
                    if not found:
                        raise RuntimeError('database has the lesson but no saved transcript on this PC')
                    lesson_dir = found[0]
            elif t['kind'] == 'tracks':
                if not (lesson_dir / 'tracks' / 'tracks.json').exists():
                    R.fetch(t['bot_id'], date=d, wait_minutes=0)
                # every recording of each person, not only the longest (rule TR-17, Medi 2026-10-02 "fix")
                for out_json, trk, who in track_transcripts(lesson_dir, json.loads((lesson_dir / 'tracks' / 'tracks.json').read_text(encoding='utf-8'))['tracks']):
                    f = Path(trk['file'])
                    transcribe_once(out_json, f if f.exists() else lesson_dir / 'tracks' / f.name, who)
            else:
                import lesson_pipeline as lp
                src = Path(t['path'])
                lesson_dir = raw / d / ('meet-' + t['code'])     # one folder per call: two calls on one day never share audio
                lesson_dir.mkdir(parents=True, exist_ok=True)
                mp3 = lp.extract_audio(src, lesson_dir / 'audio.mp3')
                if not (chat_has_tutor(src) or (lesson_dir / 'scribe.json').exists() or lp.is_arabic_lesson(mp3, lesson_dir)):
                    decided[src.name] = 'not a lesson (no tutor chat, Arabic pre-check failed)'
                    decided_path.write_text(json.dumps(decided, indent=1), encoding='utf-8'); continue
                transcribe_once(lesson_dir / 'scribe.json', mp3, 'mixed Meet recording')
                meet = src
            receipt = load(d, lesson_dir, work, meet, apply=True)
            log('loaded', d, receipt.get('events'), 'events')
            done.append(d)
        except Exception as ex:
            failures += 1; log('FAILED', d, str(ex)[:500])
            # rule LS-04: the failure reaches Medi this hour as one line on Progress + Lessons (docs/data/lesson-alerts.json)
            load_problems.append({'key': 'load:' + d, 'kind': 'not-loaded', 'date': d, 'cause': A.plain_cause(ex)})
    # every recording of every loaded lesson, always (rule TR-17): transcribe what is missing, re-load those lessons
    try:
        grown, audio_problems = fill_missing_recordings(raw, (in_db & published) | set(done))
    except Exception as e:
        grown, audio_problems = [], [{'key': 'audio:scan', 'kind': 'scan', 'cause': f'recording check failed: {A.plain_cause(e)}'}]
    for d in grown:
        try:
            r = load(d, raw / d, work, meet_for(d, recordings), apply=True, reconcile=True)
            log('re-loaded with every recording', d, r.get('tr17_overlay_patches'), 'events re-read')
            done.append(d)
        except Exception as ex:
            failures += 1; log('FAILED re-load', d, str(ex)[:500])
            load_problems.append({'key': 'load:' + d, 'kind': 'not-loaded', 'date': d, 'cause': A.plain_cause(ex)})
    load_problems += audio_problems
    alerts(load_problems)
    # every lesson fed this hour: the new ones + any whose feeding failed in an earlier hour (retried until it passes)
    retry = sorted(k.split(':', 1)[1] for k in open_before if k.startswith('refresh:'))
    batch = sorted(set(done) | set(retry))
    if batch:
        f = refresh_published(batch, raw, work)
        for d in batch:
            G.set_open_failures(ROOT, 'refresh:' + d, f)
        run_failures += f
        commit_lessons(batch)
        log('loaded + committed' if done else 'retried', batch, *(['| FAILED:', '; '.join(f)] if f else []))
    else:
        log('nothing new')
    # a lesson whose review never finished, or whose transcript grew after its readers ran: one re-review per hour
    if not batch:
        pend = pending_reviews(ROOT, include_changed=AUTO_REREVIEW)
        pend_dates = {d for d, _ in pend}
        for k in [k for k in G.open_failures(ROOT) if k.startswith('review:') and k.split(':', 1)[1] not in pend_dates]:
            G.set_open_failures(ROOT, k, [])     # fixed since (by hand or by a later run)
        if pend:
            d, why = pend[0]
            log('re-review', d, '-', why)
            f = []
            run_step(f'review_lesson.py {d}', [sys.executable, str(HERE / 'review_lesson.py'), d, '--no-push'], f, timeout=3 * 3600, capture=False)
            G.set_open_failures(ROOT, 'review:' + d, f); run_failures += f
    g = gap_fill_refresh(raw, no_push=a.no_push, rebuild='gapfill' in open_before)     # never raises (fill_meet_gaps.py)
    if g is not None:
        G.set_open_failures(ROOT, 'gapfill', g.get('failures') or []); run_failures += g.get('failures') or []
    decisions_refresh()                                 # logs only; never raises
    # TR-29 (Medi 2026-10-09 "go and fix it permanently"): the second listen (Gemini re-hear) runs by itself on every new
    # lesson, one step an hour, inside Medi's own allowance; a lesson that waits says why (chip + one LS-04 line). A
    # lesson it changed is read again by the three readers, one lesson an hour, when no new lesson is being fed.
    try:
        import rehear_auto as RH
        rh = RH.step(log=log)
        if rh['problems']:
            alerts(load_problems + rh['problems'])
        # 2026-12-02: a failed rebuild stayed open forever ('rehear-pages' since 2026-11-18) because it was only re-run on the
        # next status change: retry it every hour until it passes, like every other open failure.
        if rh.get('status_changed') or 'rehear-pages' in open_before:
            # the chip on the Lessons list and each lesson page changed: rebuild the page data + ledgers so the guard's
            # LS-11 / PG-27 checks see one truth (2026-10-09 09:13: the push was blocked on 'ledger older than its inputs')
            f = []
            run_step('build_lessons_page_data.py (second listen status)', [sys.executable, str(HERE / 'build_lessons_page_data.py')], f, timeout=1800)
            G.set_open_failures(ROOT, 'rehear-pages', f); run_failures += f
        queued = set((RH._J(RH.REREAD_P) or {}).get('lessons') or [])
        for k in [k for k in G.open_failures(ROOT) if k.startswith('reread:') and k.split(':', 1)[1] not in queued]:
            G.set_open_failures(ROOT, k, [])     # 2026-12-02: the lesson left the re-read queue since (its review passed)
        nxt = RH.reread_next()
        if nxt and not batch:
            f = []
            log('re-read after the second listen', nxt)
            run_step(f'review_lesson.py {nxt}', [sys.executable, str(HERE / 'review_lesson.py'), nxt, '--no-push'], f, timeout=3 * 3600, capture=False)
            G.set_open_failures(ROOT, 'reread:' + nxt, f); run_failures += f
            if not f:
                RH.reread_done(nxt)
    except Exception as e:
        log('second listen step failed:', type(e).__name__, str(e)[:200])
    # The run's ONE push (lessons, gap fill, logs, and any commit an earlier blocked hour left behind) goes through the
    # publish guard: it re-checks the numbers first; on a block nothing is published and the local commits wait.
    # whatever this hour built and no step committed (e.g. data/accuracy/verification-queue.json) goes in one last commit,
    # so the guard checks exactly what would be published
    rest = [p for p in BUILT_PATHS if (ROOT / p).exists()]
    # clips are *.mp3, which .gitignore excludes: without -f the Grammar console's clips never went live (515 of the 1,240
    # it links on master 2026-09-29 are not committed; the page falls back to seeking the lesson audio)
    clips = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / 'docs' / 'lessons').glob('20??-??-??/clips') if p.is_dir())
    # 2026-12-02: the 11-30 and 12-01 pages went in through this commit, not commit_lessons(), so their lesson.mp3 (also
    # *.mp3, gitignored) was never force-added: the page's <audio> pointed at nothing and lesson_coverage / check_pages
    # blocked every push. The lesson audio rides along with the clips.
    clips += sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / 'docs' / 'lessons').glob('20??-??-??/audio/lesson.mp3') if p.is_file())
    if clips:
        subprocess.run(['git', 'add', '-f', '--', *clips], cwd=ROOT, capture_output=True, text=True)
    if rest and subprocess.run(['git', 'status', '--porcelain', '--', *rest], cwd=ROOT, capture_output=True, text=True).stdout.strip():
        subprocess.run(['git', 'add', '-A', '--', *rest], cwd=ROOT, capture_output=True, text=True)
        _commit(rest, 'Hourly job: remaining built files')
    blocked = False
    if not a.no_push:
        ahead = subprocess.run(['git', 'rev-list', '--count', 'origin/master..HEAD'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        if ahead not in ('', '0'):
            what = ('lessons ' + ', '.join(done)) if done else 'retry ' + ', '.join(batch) if batch else f'{ahead} local commit(s)'
            res = publish(f'hourly: {what}', run_failures)
            blocked = not res.get('pushed')
    # self-repair (Medi 2026-11-16 "fix this once and for all"): a blocked or soft-failing guard -> one claude -p fix on his
    # plan (max 2 a day), then one more guarded push this same hour; a lesson not live 12 h after recording -> one email to Medi
    if not a.no_push and '--dry-run' not in sys.argv:
        import auto_fix_guard as AF
        fixed = AF.step(log=log)
        if fixed and blocked:
            res = publish('hourly: after auto-fix', [])
            blocked = not res.get('pushed')
    try:                                     # the stall alarm (docs/data/pipeline-health.json): every run, pass or fail
        import pipeline_health as PH
        PH.write(ROOT)
    except Exception as e:
        log('pipeline health not written:', e)
    return 1 if (failures or blocked or run_failures or G.open_failures(ROOT)) else 0


if __name__ == '__main__':
    raise SystemExit(main())
