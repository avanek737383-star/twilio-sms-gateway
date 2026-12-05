import unittest
from sms_personality import acknowledgement,ensure_emoji,vary_emoji
from sms_gateway import sms_length,finish_at_sentence,OWNER_REPLY_LIMIT
from sms_suggestions import split_suggestion
class PersonalityTests(unittest.TestCase):
    def test_acknowledgements_require_context_and_no_actual_question(self):
        h=[{'role':'assistant','content':'Adhesion sticks to glass.'}]
        self.assertEqual(acknowledgement('OH adhesion',h),'Right 🙂')
        for q in ['OH what is adhesion','OH unknownword',"What's adhesion again?",'OH adhesion?']:
            self.assertIsNone(acknowledgement(q,h))
        self.assertIsNone(acknowledgement('OH adhesion',[]))
    def test_emoji_budget_and_existing_emoji_and_source_position(self):
        text='A complete sentence. '*70+'\n\nSources: [1] https://example.com'
        out=ensure_emoji(text,OWNER_REPLY_LIMIT,sms_length,finish_at_sentence)
        self.assertLessEqual(sms_length(out),OWNER_REPLY_LIMIT)
        self.assertIn('🙂\n\nSources:',out)
        self.assertEqual(ensure_emoji('Nice 🌲',1200,sms_length,finish_at_sentence),'Nice 🌲')
    def test_generic_offers_are_never_sent_as_separate_nudges(self):
        for tail in ['Let me know if you want more examples!','If you need a deeper explanation or examples, feel free to ask!']:
            self.assertEqual(split_suggestion('A fact. '+tail,False),('A fact.',''))
            self.assertEqual(split_suggestion('A fact. '+tail,True),('A fact.',''))
    def test_emoji_never_repeats_the_previous_replys_emoji(self):
        out,used=vary_emoji('A cheerful answer 😀', '😀')
        self.assertNotIn('😀',out);self.assertNotEqual(used,'😀');self.assertIn(used,out)
        out,used=vary_emoji('A cheerful answer 😀', '🙂')
        self.assertEqual((out,used),('A cheerful answer 😀','😀'))
        out,used=vary_emoji('A plain answer.', '😀')
        self.assertEqual((out,used),('A plain answer.','😀'))
        out,used=vary_emoji('Answer 😀\n\nSources: [1] https://example.com', '😀')
        self.assertTrue(out.endswith('Sources: [1] https://example.com'));self.assertNotIn('😀',out)
        # Meaningful markers are not decorative variety candidates.
        out,used=vary_emoji('👎 About that reply', '👎')
        self.assertEqual((out,used),('👎 About that reply','👎'))
