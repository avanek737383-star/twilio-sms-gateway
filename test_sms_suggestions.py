import unittest
from sms_suggestions import split_suggestion,eligible_question
from sms_gateway import format_search_reply,sms_length,OWNER_REPLY_LIMIT

class SuggestionTests(unittest.TestCase):
    def test_only_one_short_optional_question_and_scheduling(self):
        self.assertTrue(eligible_question('Why are pine trees green?'))
        self.assertFalse(eligible_question('Convert 20 km to miles'))
        self.assertEqual(split_suggestion('A fact. Would you like to know more? Next question: How do needles retain water?',True),('A fact.','How do needles retain water?'))
        self.assertEqual(split_suggestion('A fact. Would you like to know more?',False),('A fact.',''))
        for allowed in [True,False]:
            answer,question=split_suggestion('A fact. Next question: How does it work?',allowed)
            self.assertEqual(answer,'A fact.');self.assertEqual(bool(question),allowed)
        for question in ['No question','Why? How?','x'*111+'?','See https://example.com?','Anything else?',
                         "If you need details about tomorrow, let me know! What time frame?"]:
            self.assertEqual(split_suggestion('A fact. Next question: '+question,True),('A fact.',''))
    def test_combined_budget_reserves_question_and_sources(self):
        hits=[{'url':'https://example.com/source','title':'Source','snippet':'A fact.'}]
        reply=format_search_reply('A complete sentence. '*100,hits,'How does this work?')
        self.assertLessEqual(sms_length(reply),OWNER_REPLY_LIMIT)
        self.assertIn('\n\nNext question: How does this work?\n\nSources:',reply)
