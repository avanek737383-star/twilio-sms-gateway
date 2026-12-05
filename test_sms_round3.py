import asyncio,json,sqlite3,time,unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_sms_gateway import SmsTests
from sms_gateway import install_sms,format_outbound,format_search_reply,sms_length,OWNER_REPLY_LIMIT
from sms_personality import format_examples,apply_sentence_request
from sms_search import route_search
from sms_research import challenge_query
from fastapi import FastAPI

class FormattingTests(unittest.TestCase):
    def test_one_sentence_request_does_not_gain_extra_example_from_history(self):
        reply='A bank stores money. Example: You can open an account.'
        self.assertEqual(apply_sentence_request('Explain in one sentence.',reply),'A bank stores money.')
        self.assertEqual(apply_sentence_request('Use more than one sentence.',reply),reply)
        self.assertEqual(apply_sentence_request('In a single sentence please.','Dr. Smith saved money. Example: An account.'),'Dr. Smith saved money.')
    def test_example_sections_blank_lines_and_source_budget(self):
        for text in ['Main explanation. Example: A short example.',
                     'Main explanation.\n\nExample: A short example.',
                     'Main explanation. For example: A short example.',
                     'Main explanation. For example, A short example.',
                     'Main explanation. For instance, A short example.']:
            self.assertEqual(format_outbound(text,owner=True,subscriber=False),
                             'Main explanation.\n\nExample: A short example.')
        self.assertEqual(format_examples('For example, consider a coin.'),'For example, consider a coin.')
        hits=[{'url':'https://example.com/source','title':'Source','snippet':'A fact.'}]
        reply=format_search_reply('A complete sentence. '*100+' Example: A complete example.',hits)
        self.assertLessEqual(sms_length(reply),OWNER_REPLY_LIMIT)
        self.assertTrue(reply.endswith(hits[0]['url']))

    def test_context_fields_do_not_need_individually_enumerated_words(self):
        anchor="What's the weather in Allendale, Michigan right now? Please use Celsius."
        for text in ['And tomorrow instead, same place and units.',
                     'Next Monday, same location and temperature scale.',
                     'Tomorrow, same city and measurement preferences please.']:
            query,reason=route_search(text,[anchor])
            self.assertEqual(reason,'contextual')
            self.assertIn('Allendale',query);self.assertIn('Celsius',query)
        query,reason=route_search('New topic: what music comes out tomorrow?',[anchor])
        self.assertEqual(reason,'automatic');self.assertNotIn('Allendale',query)
        self.assertIn('Earlier question',challenge_query('Please correct your earlier explanation if needed.',['Earlier question']))

class DeliveryTests(SmsTests):
    # Use the existing signed-ASGI harness, but do not inherit its test methods.
    pass
for name in list(vars(SmsTests)):
    if name.startswith('test_'):
        setattr(DeliveryTests,name,None)

async def receipt(case,letter='a',status='delivered'):
    await case.request({'MessageSid':'SM'+'f'*32,'MessageStatus':status},
                       path='/sms/status',query='notice=SM'+letter*32)

async def test_waits_past_budget_without_reinference(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0)
    await self.request({'Body':'What is a piggy bank?'})
    await self.process()
    self.assertEqual(len(self.sent),1)
    self.assertEqual(self.sent[0]['validity_period'],60)
    self.assertEqual(self.rows('SELECT state FROM inbox'),[('waiting_notice',)])
    self.assertEqual(self.rows('SELECT * FROM history'),[])
    self.assertFalse(await self.process())
    self.assertEqual(len(self.prompts),1)
    await receipt(self)
    self.assertTrue(await self.process())
    self.assertEqual(len(self.sent),2)
    self.assertNotIn('validity_period',self.sent[1])
    self.assertEqual(self.rows('SELECT * FROM prepared_replies'),[])
    self.assertEqual(len(self.prompts),1)

async def test_failed_notice_releases_saved_answer_and_terminal_receipt_is_monotonic(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0)
    await self.request();await self.process()
    await receipt(self,status='failed')
    await receipt(self,status='queued')
    self.assertEqual(self.rows('SELECT delivery FROM progress_notices'),[('failed',)])
    await self.process()
    self.assertEqual(self.sent[-1]['body'],'Hello Andrew.')

async def test_restart_resumes_prepared_answer_without_model_call(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0)
    await self.request();await self.process()
    for f in self.app.router.on_shutdown:await f()
    self.app=FastAPI()
    self.process=install_sms(self.app,self.controls,'http://model.test/v1/chat/completions','test-model',self.path,{self.owner},self.number)
    await receipt(self);await self.process()
    self.assertEqual(len(self.prompts),1)
    self.assertEqual(len(self.sent),2)
    self.assertEqual(self.rows('SELECT state FROM inbox'),[('sent',)])

async def test_next_question_waits_for_original_answer(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0)
    await self.request({'Body':'What is a piggy bank?'});await self.process()
    await self.request({'MessageSid':'SM'+'b'*32,'Body':'Why do people use one?'})
    self.assertFalse(await self.process());self.assertEqual(len(self.prompts),1)
    await receipt(self);await self.process()
    await self.process()
    self.assertEqual(len(self.prompts),2)
    self.assertIn('Hello Andrew.',str(self.prompts[-1]))
    await receipt(self,'b');await self.process()

async def test_reset_cancels_waiting_answer(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0)
    await self.request();await self.process()
    await self.request({'MessageSid':'SM'+'b'*32,'Body':'RESET'})
    await receipt(self)
    await self.process()
    self.assertEqual(self.rows('SELECT * FROM history'),[])
    self.assertIn('history is cleared',self.sent[-1]['body'])
    self.assertEqual(self.rows("SELECT count(*) FROM inbox WHERE state='cancelled'"),[(1,)])
    self.assertEqual(self.rows('SELECT * FROM prepared_replies'),[])

async def test_provider_poll_recovers_lost_notice_callback(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0)
    await self.request();await self.process()
    # An installation has no in-memory poll cooldown, so this also exercises restart recovery.
    for f in self.app.router.on_shutdown:await f()
    self.app=FastAPI()
    self.process=install_sms(self.app,self.controls,'http://model.test/v1/chat/completions','test-model',self.path,{self.owner},self.number)
    resource=SimpleNamespace(fetch=lambda:SimpleNamespace(status='delivered',error_code=None))
    class Messages:
        def __call__(self,sid):return resource
        def create(_,**kwargs):
            self.sent.append(kwargs)
            return SimpleNamespace(sid='SM'+'e'*32)
    with patch('sms_gateway.Client',return_value=SimpleNamespace(messages=Messages())):
        await self.process()
    self.assertEqual(self.rows('SELECT delivery FROM progress_notices'),[('delivered',)])
    self.assertEqual(len(self.sent),2)
    self.assertEqual(len(self.prompts),1)

for fn in [test_waits_past_budget_without_reinference,test_failed_notice_releases_saved_answer_and_terminal_receipt_is_monotonic,
           test_restart_resumes_prepared_answer_without_model_call,test_next_question_waits_for_original_answer,
           test_reset_cancels_waiting_answer,test_provider_poll_recovers_lost_notice_callback]:
    setattr(DeliveryTests,fn.__name__,fn)
# Don't let unittest discover the imported harness a second time in this module.
del SmsTests

async def test_time_followup_preserves_waiting_questions_context(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0,
                    sms_dynamic_search_enabled=True,sms_web_search_enabled=True)
    await self.request({'Body':"What's the weather in Allendale, Michigan right now? Please use Celsius."})
    weather=('Allendale: 6°C, overcast.',[{'title':'Weather','snippet':'6°C','url':'https://example.com/weather'}])
    with patch('sms_gateway.structured_weather',return_value=weather):
        await self.process()
    await self.request({'MessageSid':'SM'+'b'*32,'Body':'And tomorrow instead, same place and units.'})
    query=self.rows("SELECT query FROM search_routes ORDER BY rowid DESC LIMIT 1")[0][0]
    self.assertIn('Allendale',query);self.assertIn('Celsius',query);self.assertIn('tomorrow',query)
    self.assertFalse(await self.process())

async def test_reset_during_delivery_wait_cannot_release_cancelled_answer(self):
    self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0.25)
    await self.request()
    task=asyncio.create_task(self.process())
    for _ in range(100):
        if self.rows("SELECT state FROM inbox")==[('waiting_notice',)]:break
        await asyncio.sleep(0.005)
    await self.request({'MessageSid':'SM'+'b'*32,'Body':'RESET'})
    await receipt(self)
    await task
    self.assertEqual(len(self.sent),1)
    await self.process()
    self.assertIn('history is cleared',self.sent[-1]['body'])
    self.assertNotIn('Hello Andrew.',str(self.sent))

DeliveryTests.test_time_followup_preserves_waiting_questions_context=test_time_followup_preserves_waiting_questions_context
DeliveryTests.test_reset_during_delivery_wait_cannot_release_cancelled_answer=test_reset_during_delivery_wait_cannot_release_cancelled_answer
