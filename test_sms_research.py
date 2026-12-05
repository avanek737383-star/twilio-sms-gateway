import unittest,sqlite3
from sms_research import followup_query,challenge_query,ResearchContext,evidence_covers_followup
from sms_suggestions import split_suggestion
class ResearchTests(unittest.TestCase):
    def test_qualifiers_preserved_but_new_subjects_not_dragged_in(self):
        anchor='What color is a distant planet sky at night?'
        answer='The excerpts mention atmospheric scattering and reflection.'
        query=followup_query('So what is atmospheric scattering? Where does reflection fit?',anchor,answer)
        self.assertIn('at night',query)
        self.assertIsNotNone(followup_query('So what is atmospheric scattering?',anchor,'An earlier answer with different wording.'))
        self.assertIsNone(followup_query('What is a sunrise?',anchor,answer))
        self.assertLessEqual(len(followup_query('So what is atmospheric scattering? '+'x'*300,anchor,answer)),300)
        self.assertIn('Earlier question',challenge_query('Why did you say that?',['Earlier question']))
    def test_lexically_unrelated_followup_evidence_rejected(self):
        q='So how do atmospheric scattering and reflection work?'
        self.assertFalse(evidence_covers_followup(q,[{'title':'Planet color','snippet':'The planet looks yellow.'}]))
        self.assertTrue(evidence_covers_followup(q,[{'title':'Atmosphere','snippet':'Atmospheric scattering changes light direction.'}]))

    def test_context_expiry_and_reset(self):
        d=sqlite3.connect(':memory:');r=ResearchContext(d)
        r.save('owner','First query','A fact',[],10)
        r.save('owner','A followup query','Updated fact',[],11,True)
        self.assertEqual(r.get('owner',12)[0],'First query')
        self.assertIsNone(r.get('owner',1812))
        r.clear('owner');self.assertIsNone(r.get('owner',12))
    def test_emoji_and_sentence_boundaries_for_both_offer_types(self):
        for emoji in ['🌤️','🌌','🙂']:
            for tail in ['If you want more examples, let me know!','If you meant another example, let me know!']:
                self.assertEqual(split_suggestion('A fact. '+emoji+' '+tail,False),('A fact. '+emoji,''))
                self.assertEqual(split_suggestion('A fact. '+emoji+' '+tail,True),('A fact. '+emoji,''))
