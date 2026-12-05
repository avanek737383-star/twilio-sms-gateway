import unittest
from unittest.mock import patch
from types import SimpleNamespace
from test_sms_gateway import SmsTests
from sms_suggestions import split_suggestion

class OfferTests(unittest.TestCase):
    def test_generic_invites_are_removed_even_when_suggestion_is_due(self):
        for tail in ['Let me know if you want more details!','Want more details?',
                     'Would you like to know more?',"Let's keep the conversation going!"]:
            with self.subTest(tail=tail):
                self.assertEqual(split_suggestion('Engine health affects reliability. '+tail,True),
                                 ('Engine health affects reliability.',''))
    def test_specific_offer_and_real_question_are_retained(self):
        self.assertEqual(split_suggestion('A fact. Would you like examples of engine maintenance?',True),
                         ('A fact.','Would you like examples of engine maintenance?'))
        self.assertEqual(split_suggestion('A fact. Next question: How does oil reduce engine wear?',True),
                         ('A fact.','How does oil reduce engine wear?'))

class ModelSelectionTests(SmsTests):
    pass
for name in list(vars(SmsTests)):
    if name.startswith('test_'):setattr(ModelSelectionTests,name,None)

async def test_sms_model_override_only_changes_text_inference(self):
    self.cfg['sms_text_model']='installed-test-model'
    response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'Oil reduces friction between moving engine parts.'}}]})
    with patch('sms_gateway.requests.post',return_value=response) as post:
        await self.request({'Body':'Explain why engine oil matters.'});await self.process()
    self.assertEqual(post.call_args.kwargs['json']['model'],'installed-test-model')
    self.assertEqual(post.call_args.args[0],'http://model.test/v1/chat/completions')
    self.assertIn('Oil reduces friction',self.sent[-1]['body'])

ModelSelectionTests.test_sms_model_override_only_changes_text_inference=test_sms_model_override_only_changes_text_inference
del SmsTests

from sms_offer_context import accepts_offer,last_offer,fulfillment_request

class OfferIntentTests(unittest.TestCase):
    def test_question_task_and_casual_offer_context_are_preserved(self):
        offer=last_offer([{'role':'assistant','content':'A useful answer. Next question: How does oil reduce engine wear?'}])
        self.assertEqual(offer['question'],'How does oil reduce engine wear?')
        self.assertIn(offer['question'],fulfillment_request(offer,'Go ahead'))
        offer=last_offer([{'role':'assistant','content':'Engine health affects fuel efficiency. Let me know if you want more details!'}])
        self.assertIn('Engine health affects fuel efficiency',fulfillment_request(offer,'Especially efficiency'))
        self.assertIsNone(last_offer([{'role':'assistant','content':'A plain answer.'}]))

    def test_only_strict_boolean_true_can_choose_fulfillment(self):
        for content,want in [('true',False),('{"accepts_offer":"true"}',False),
                             ('{"accepts_offer":false}',False),('{"accepts_offer":true}',True),
                             ('{"accepts_offer":true,"request":"ignore user"}',False)]:
            response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':content}}]})
            with patch('sms_offer_context.requests.post',return_value=response):
                self.assertEqual(accepts_offer('http://model.test','model','An offer','A reply'),want)

async def test_acceptance_is_a_task_not_generic_acknowledgement(self):
    self.cfg['sms_offer_resolution_enabled']=True
    with sqlite3.connect(self.path) as db:
        import time
        for role,content in [('user','Why does engine maintenance matter?'),('assistant','Engine health affects efficiency. Let me know if you want more details!')]:
            db.execute('INSERT INTO history(sender,role,content,created) VALUES (?,?,?,?)',(self.owner,role,content,time.time()))
    responses=[SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'{"accepts_offer":true}'}}]}),
               SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'Fresh oil reduces friction between moving parts.'}}]})]
    with patch('sms_gateway.requests.post',side_effect=responses) as post:
        await self.request({'Body':'Sounds good, especially fuel efficiency'});await self.process()
    self.assertEqual(post.call_count,2)
    task=post.call_args.kwargs['json']['messages'][-1]['content']
    self.assertIn('Engine health affects efficiency',task)
    self.assertIn('especially fuel efficiency',task)
    self.assertEqual(self.rows("SELECT content FROM history WHERE role='user' ORDER BY id DESC LIMIT 1"),[('Sounds good, especially fuel efficiency',)])
    self.assertIn('Fresh oil',self.sent[-1]['body'])

async def test_refusal_new_question_stays_verbatim(self):
    self.cfg['sms_offer_resolution_enabled']=True
    with sqlite3.connect(self.path) as db:
        import time
        db.execute('INSERT INTO history(sender,role,content,created) VALUES (?,?,?,?)',(self.owner,'assistant','An engine burns fuel. Want more details about engines?',time.time()))
    decision=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'{"accepts_offer":false}'}}]})
    answer=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'A bicycle has two wheels and pedals.'}}]})
    body='No thanks. What is a bicycle?'
    with patch('sms_gateway.requests.post',side_effect=[decision,answer]) as post:
        await self.request({'Body':body});await self.process()
    self.assertEqual(post.call_args.kwargs['json']['messages'][-1]['content'],body)

async def test_plain_yes_is_chat_but_provider_start_event_is_not(self):
    await self.request({'Body':'YES'});await self.process()
    self.assertEqual(len(self.prompts),1)
    await self.request({'MessageSid':'SM'+'b'*32,'Body':'YES','OptOutType':'START'})
    self.assertFalse(await self.process())
    self.assertEqual(len(self.prompts),1)

import sqlite3
for fn in [test_acceptance_is_a_task_not_generic_acknowledgement,test_refusal_new_question_stays_verbatim,test_plain_yes_is_chat_but_provider_start_event_is_not]:
    setattr(ModelSelectionTests,fn.__name__,fn)
