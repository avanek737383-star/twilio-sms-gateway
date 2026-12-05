import datetime
import sqlite3
import unittest
from zoneinfo import ZoneInfo
from sms_updates import UpdateDigests


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.executescript('''
          CREATE TABLE subscriptions(phone TEXT PRIMARY KEY,active INTEGER,consent_at REAL,consent_sid TEXT,stopped_at REAL,last_digest_day TEXT);
          CREATE TABLE inbox(sid TEXT PRIMARY KEY,sender TEXT,recipient TEXT,body TEXT,created REAL,state TEXT,reply TEXT,outbound_sid TEXT,delivery TEXT,error TEXT);
        ''')
        self.d = UpdateDigests(self.db, '+19129153851')
        self.now = datetime.datetime(2026,11,26,18,0,tzinfo=ZoneInfo('America/Detroit')).timestamp()
        self.db.execute("INSERT INTO subscriptions VALUES ('+16165551234',1,?,NULL,NULL,NULL)",(self.now-3600,))

    def tearDown(self): self.db.close()

    def snapshot(self, *entries):
        return {'schema':1,'commits':[{'sha':letter*40,'subject':subject} for letter,subject in entries]}

    def test_baseline_data_filter_once_daily_and_stop(self):
        self.d.observe(self.snapshot(('a','Old update')),self.now-100)
        self.assertEqual(self.d.enqueue(self.now),0)
        self.d.observe(self.snapshot(('b','[data] Refresh'),('a','Old update')),self.now-80)
        self.assertEqual(self.d.enqueue(self.now),0)
        self.d.observe(self.snapshot(('c','[ui] New page'),('b','[data] Refresh'),('a','Old update')),self.now-20)
        self.assertEqual(self.d.enqueue(self.now),1)
        self.assertEqual(self.d.enqueue(self.now+30),0)
        self.d.observe(self.snapshot(('d','New project'),('c','[ui] New page')),self.now+100)
        self.assertEqual(self.d.enqueue(self.now+120),0)
        self.db.execute('UPDATE subscriptions SET active=0')
        self.assertEqual(self.d.enqueue(self.now+86400),0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)

    def test_no_pre_subscription_history_no_morning_send(self):
        self.d.observe(self.snapshot(('a','baseline')),self.now-8000)
        self.d.observe(self.snapshot(('b','project'),('a','baseline')),self.now-7000)
        self.assertEqual(self.d.enqueue(self.now),0)
        self.d.observe(self.snapshot(('c','new'),('b','project')),self.now-20)
        self.assertEqual(self.d.enqueue(self.now-3600),0)
        self.assertEqual(self.d.enqueue(self.now),1)

    def test_no_yesterday_backlog_on_quiet_day(self):
        self.d.observe(self.snapshot(('a','baseline')), self.now-100)
        self.d.observe(self.snapshot(('b','project'),('a','baseline')), self.now-20)
        self.assertEqual(self.d.enqueue(self.now),1)
        # A later change after today's digest must not roll into a quiet tomorrow.
        self.d.observe(self.snapshot(('c','late project'),('b','project')), self.now+100)
        self.assertEqual(self.d.enqueue(self.now+86400),0)
        self.d.observe(self.snapshot(('d','today project'),('c','late project')), self.now+86400-20)
        self.assertEqual(self.d.enqueue(self.now+86400),1)
        self.assertIn('1 published update(s)', self.db.execute('SELECT reply FROM inbox ORDER BY created DESC LIMIT 1').fetchone()[0])

    def test_bad_snapshot_and_rewritten_history_do_not_blast(self):
        with self.assertRaises(ValueError): self.d.observe({'schema':1,'commits':[{'sha':'bad'}]})
        self.d.observe(self.snapshot(('a','baseline')),self.now-100)
        self.d.observe(self.snapshot(('b','rewritten')),self.now-10)
        self.assertEqual(self.d.enqueue(self.now),0)

    def test_status_pretext_queued_immediately_before_digest(self):
        status = 'Status alert: Model training in progress.'
        d = UpdateDigests(self.db, '+19129153851', status_provider=lambda: status)
        d.observe(self.snapshot(('a','baseline')),self.now-100)
        d.observe(self.snapshot(('b','project'),('a','baseline')),self.now-20)
        self.assertEqual(d.enqueue(self.now),1)
        rows = self.db.execute('SELECT sid,reply FROM inbox ORDER BY rowid').fetchall()
        self.assertEqual(len(rows),2)
        self.assertTrue(rows[0][0].startswith('digest:status:'))
        self.assertEqual(rows[0][1],status)
        self.assertTrue(rows[1][0].startswith('digest:'))
        self.assertFalse(rows[1][0].startswith('digest:status:'))
        self.assertIn('1 published update(s)',rows[1][1])
        # Same-day re-enqueue stays a no-op for both rows.
        self.assertEqual(d.enqueue(self.now+30),0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM inbox').fetchone()[0],2)

    def test_status_pretext_absent_when_provider_returns_none(self):
        d = UpdateDigests(self.db, '+19129153851', status_provider=lambda: None)
        d.observe(self.snapshot(('a','baseline')),self.now-100)
        d.observe(self.snapshot(('b','project'),('a','baseline')),self.now-20)
        self.assertEqual(d.enqueue(self.now),1)
        rows = self.db.execute('SELECT sid FROM inbox').fetchall()
        self.assertEqual(len(rows),1)
        self.assertFalse(rows[0][0].startswith('digest:status:'))

    def test_status_provider_failure_never_blocks_digest(self):
        def boom(): raise RuntimeError('probe failed')
        d = UpdateDigests(self.db, '+19129153851', status_provider=boom)
        d.observe(self.snapshot(('a','baseline')),self.now-100)
        d.observe(self.snapshot(('b','project'),('a','baseline')),self.now-20)
        self.assertEqual(d.enqueue(self.now),1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)

    def test_status_provider_not_called_without_a_digest(self):
        calls = []
        d = UpdateDigests(self.db, '+19129153851', status_provider=lambda: calls.append(1) or 'Status alert: x.')
        d.observe(self.snapshot(('a','baseline')),self.now-100)
        self.assertEqual(d.enqueue(self.now),0)
        self.assertEqual(calls,[])




class FeaturedNoticeTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp()
        self.path = self.dir + '/featured-notice-pending.json'
        self.db = sqlite3.connect(':memory:')
        self.db.executescript('''
          CREATE TABLE subscriptions(phone TEXT PRIMARY KEY,active INTEGER,consent_at REAL,consent_sid TEXT,stopped_at REAL,last_digest_day TEXT);
          CREATE TABLE inbox(sid TEXT PRIMARY KEY,sender TEXT,recipient TEXT,body TEXT,created REAL,state TEXT,reply TEXT,outbound_sid TEXT,delivery TEXT,error TEXT);
        ''')
        self.now = datetime.datetime(2026,12,4,18,0,tzinfo=ZoneInfo('America/Detroit')).timestamp()
        self.db.execute("INSERT INTO subscriptions VALUES ('+16165551234',1,?,NULL,NULL,NULL)",(self.now-3600,))

    def tearDown(self): self.db.close()

    def snapshot(self, *entries):
        return {'schema':1,'commits':[{'sha':letter*40,'subject':subject} for letter,subject in entries]}

    def write_flag(self, published):
        import json
        with open(self.path,'w') as f:
            json.dump({'id':'feature-test','url':'https://andrewtvanekportfolio.online/featured-exchange','published_at':published},f)

    def test_notice_queued_after_digest_and_consumed_once(self):
        import time
        from sms_updates import FeaturedNotice
        self.write_flag(time.time())
        provider = FeaturedNotice(self.path)
        d = UpdateDigests(self.db, '+19129153851', notice_provider=provider)
        d.observe(self.snapshot(('a','baseline')),self.now-100)
        d.observe(self.snapshot(('b','project'),('a','baseline')),self.now-20)
        self.assertEqual(d.enqueue(self.now),1)
        rows = self.db.execute('SELECT sid,reply FROM inbox ORDER BY rowid').fetchall()
        self.assertEqual(len(rows),2)
        self.assertTrue(rows[0][0].startswith('digest:'))
        self.assertFalse(rows[0][0].startswith('digest:notice:'))
        self.assertTrue(rows[1][0].startswith('digest:notice:'))
        self.assertIn('featured-exchange',rows[1][1])
        # Next day's digest carries no second notice for this subscriber.
        d.observe(self.snapshot(('c','more'),('b','project')),self.now+86400-20)
        self.assertEqual(d.enqueue(self.now+86400),1)
        rows = self.db.execute('SELECT sid FROM inbox ORDER BY rowid').fetchall()
        self.assertEqual(len(rows),3)
        self.assertFalse(rows[2][0].startswith('digest:notice:'))

    def test_notice_provider_failure_never_blocks_digest(self):
        def boom(phone): raise RuntimeError('flag unreadable')
        d = UpdateDigests(self.db, '+19129153851', notice_provider=boom)
        d.observe(self.snapshot(('a','baseline')),self.now-100)
        d.observe(self.snapshot(('b','project'),('a','baseline')),self.now-20)
        self.assertEqual(d.enqueue(self.now),1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)

    def test_notice_provider_not_called_without_a_digest(self):
        calls = []
        d = UpdateDigests(self.db, '+19129153851', notice_provider=lambda phone: calls.append(phone))
        d.observe(self.snapshot(('a','baseline')),self.now-100)
        self.assertEqual(d.enqueue(self.now),0)
        self.assertEqual(calls,[])

    def test_notice_expires_and_missing_flag_is_none(self):
        import os, time
        from sms_updates import FeaturedNotice
        provider = FeaturedNotice(self.path)
        self.assertIsNone(provider('+16165551234'))
        self.write_flag(time.time() - 11*86400)
        self.assertIsNone(provider('+16165551234'))
        self.assertFalse(os.path.exists(self.path))


if __name__=='__main__': unittest.main(verbosity=2)
