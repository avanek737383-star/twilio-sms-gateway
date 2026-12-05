import sqlite3
import unittest
from sms_feedback import FeedbackJournal, reaction_feedback

class FeedbackTests(unittest.TestCase):
    def test_iphone_reaction_shapes_and_exclusions(self):
        for body,rating,quote in [('Liked “A good reply.”','positive','A good reply.'),('Disliked “Searching...”','negative','Searching...'),('Reacted 👍🏽 to "Hello"','positive','Hello')]:
            self.assertEqual(reaction_feedback({'Body':body}),(rating,quote))
        for body in ['Loved “Hello”','Removed a like from “Hello”','What is a thumbs up?','👍']:
            self.assertIsNone(reaction_feedback({'Body':body}))

    def test_ambiguous_answer_is_not_assigned_to_wrong_request(self):
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE inbox (sid,sender,state,reply,created,outbound_sid,body)')
        db.execute('CREATE TABLE progress_notices (inbound_sid,outbound_sid,body)')
        for index in range(2):db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?,?)',(str(index),'owner','sent','Same answer',index,'out'+str(index),'Question '+str(index)))
        journal=FeedbackJournal(db);journal.begin('reaction','owner','negative','Same answer',5)
        row=db.execute('SELECT match_status,target_sid FROM feedback_entries').fetchone()
        self.assertEqual(row,('ambiguous',None));self.assertIn('include which reply',journal.prompt('owner'))
        journal.begin('notice','owner','negative','Searching...',6)
        journal.capture('owner','note','It was wrong',7,0)
        self.assertIn('waiting notice',journal.prompt('owner'))
