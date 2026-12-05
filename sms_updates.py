"""Daily opt-in digests based on the deployed website's public Git snapshot."""
import datetime
import hashlib
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests

SITE = 'https://andrewtvanekportfolio.online'


class UpdateDigests:
    def __init__(self, db, receiving_number, status_provider=None, notice_provider=None):
        self.db, self.receiving_number = db, receiving_number
        # Optional zero-arg callable returning a short status-alert text
        # (or None). When it returns text, enqueue() queues that text as
        # its own inbox row immediately before each recipient's digest.
        self.status_provider = status_provider
        # Optional per-subscriber callable returning an extra text to
        # queue immediately after that subscriber's digest (or None).
        self.notice_provider = notice_provider
        db.executescript('''
            CREATE TABLE IF NOT EXISTS update_state (key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE IF NOT EXISTS update_events (sha TEXT PRIMARY KEY,observed REAL);
        ''')
        db.commit()

    def fetch(self):
        response = requests.get(SITE + '/data/changelog.json', timeout=(5, 15))
        response.raise_for_status()
        if len(response.content) > 2_000_000:
            raise ValueError('Update snapshot too large')
        return response.json()

    def observe(self, snapshot, now=None):
        now = time.time() if now is None else now
        commits = snapshot.get('commits', [])
        if snapshot.get('schema') != 1 or not commits or not all(re.fullmatch('[a-f0-9]{40}', c.get('sha', '')) for c in commits):
            raise ValueError('Invalid deployed snapshot')
        previous = self.db.execute("SELECT value FROM update_state WHERE key='head'").fetchone()
        shas = [c['sha'] for c in commits]
        # First run and rewritten history establish a baseline, never a historical blast.
        if previous and previous[0] in shas:
            for commit in commits[:shas.index(previous[0])]:
                if commit.get('subject', '').lower().startswith('[data]'):
                    continue
                self.db.execute('INSERT OR IGNORE INTO update_events VALUES (?,?)', (commit['sha'], now))
        self.db.execute("INSERT INTO update_state VALUES ('head',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (shas[0],))
        self.db.execute('DELETE FROM update_events WHERE observed<?', (now - 7*86400,))
        self.db.commit()

    def enqueue(self, now=None):
        now = time.time() if now is None else now
        local = datetime.datetime.fromtimestamp(now, ZoneInfo('America/Detroit'))
        if local.hour < 18:
            return 0
        day = local.date().isoformat()
        day_start = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        count = 0
        status_text = None
        status_checked = False
        for phone, consent_at, last_day in self.db.execute('SELECT phone,consent_at,last_digest_day FROM subscriptions WHERE active=1').fetchall():
            if last_day == day:
                continue
            last = self.db.execute('SELECT value FROM update_state WHERE key=?', ('sent:'+phone,)).fetchone()
            cutoff = max(day_start, consent_at, float(last[0]) if last else 0)
            changed = self.db.execute('SELECT count(*) FROM update_events WHERE observed>?', (cutoff,)).fetchone()[0]
            if not changed:
                continue
            if not status_checked:
                # Digest status pre-text (Dec 3, 2026): resolved at most
                # once per enqueue pass, and only when a digest will
                # actually go out. The provider returns None when nothing
                # is affected (or the feature is off); a provider failure
                # must never block the digest itself.
                status_checked = True
                if self.status_provider is not None:
                    try:
                        status_text = self.status_provider()
                    except Exception:
                        status_text = None
            sid = 'digest:' + day + ':' + hashlib.sha256(phone.encode()).hexdigest()[:24]
            if status_text:
                # Inserted first, so the lower rowid makes the worker send
                # the status text immediately before the digest. The
                # 'digest:' sid prefix keeps every digest-path behavior -
                # STOP cancellation of pending rows, the send-time
                # subscription recheck, the owner emoji exclusion -
                # identical for the status row and the digest row.
                self.db.execute('INSERT OR IGNORE INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)', ('digest:status:' + sid[7:], phone, self.receiving_number, '', now, 'pending', status_text, None, None, None))
            reply = f'Andrew Van Ek: Your daily website digest: {changed} published update(s). Read what changed: {SITE}/changelog Reply STOP to unsubscribe; HELP for help.'
            self.db.execute('INSERT OR IGNORE INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)', (sid, phone, self.receiving_number, '', now, 'pending', reply, None, None, None))
            if self.notice_provider is not None:
                # Featured Exchange publication notice (Dec 4, 2026):
                # at most one extra text per subscriber, queued after
                # that subscriber's digest (higher rowid = sent later).
                # The provider owns its pending flag and per-subscriber
                # consumption; any failure here must never block or
                # duplicate the digest itself.
                try:
                    notice_text = self.notice_provider(phone)
                except Exception:
                    notice_text = None
                if notice_text:
                    self.db.execute('INSERT OR IGNORE INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)', ('digest:notice:' + sid[7:], phone, self.receiving_number, '', now, 'pending', notice_text, None, None, None))
            self.db.execute('UPDATE subscriptions SET last_digest_day=? WHERE phone=?', (day, phone))
            self.db.execute('INSERT INTO update_state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('sent:'+phone, str(now)))
            count += 1
        self.db.commit()
        return count


class FeaturedNotice:
    """Pending-notice flag for Featured Exchange publications.

    The publisher drops a JSON flag file when a new feature goes live.
    The digest sender calls this provider once per subscriber while
    enqueueing that subscriber's digest: the first call for a given
    subscriber returns the notice text and records the subscriber as
    notified (persisted in the flag file), so every subscriber gets
    the extra text exactly once, riding the next digest they actually
    receive. A notice older than MAX_AGE_DAYS is dropped instead of
    surfacing stale. Fails closed: any error returns None.
    """

    MAX_AGE_DAYS = 10

    def __init__(self, path):
        self.path = path

    def __call__(self, phone):
        try:
            with open(self.path) as f:
                flag = json.load(f)
            url = str(flag['url'])
            published = float(flag['published_at'])
            str(flag['id'])
        except Exception:
            return None
        if time.time() - published > self.MAX_AGE_DAYS * 86400:
            try:
                os.unlink(self.path)
            except OSError:
                pass
            return None
        notified = flag.get('notified') or []
        if phone in notified:
            return None
        notified.append(phone)
        flag['notified'] = notified
        try:
            tmp = self.path + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(flag, f)
            os.replace(tmp, self.path)
        except Exception:
            return None
        return ('Andrew Van Ek: New on the Weekly Featured Exchange: Barb\'s latest '
                'finished conversation with a scammer is live: ' + url +
                ' Reply STOP to unsubscribe; HELP for help.')
