import asyncio,json,sqlite3,threading,time
from types import SimpleNamespace
from unittest.mock import patch
from test_sms_gateway import SmsTests

class BackendEvidenceTests(SmsTests):
    pass
for name in list(vars(SmsTests)):
    if name.startswith('test_'):setattr(BackendEvidenceTests,name,None)
del SmsTests

HITS=[{'title':'Mineral reference','url':'https://example.edu/mineral','snippet':'A measured hardness.'}]
RECORDS=[dict(HITS[0],passages='The hardness is 2.5-3.',retrieval='page')]

async def test_explicit_citation_request_uses_grounded_lookup_without_draft(self):
    self.enable_search();self.cfg['sms_evidence_guard_enabled']=True
    with patch('sms_gateway.fetch_results',return_value=HITS) as fetch,patch('sms_gateway.prepare_evidence',return_value=RECORDS),patch('sms_gateway.answer_from_evidence',return_value=('The measured hardness is 2.5-3.',HITS,True)):
        await self.request({'Body':'What is the measured hardness? Please cite a source.'})
        await self.process()
    self.assertEqual(self.rows('SELECT reason FROM search_routes'),[('verification',)])
    self.assertIn('https://example.edu/mineral',self.sent[-1]['body'])
    self.assertIn('2.5-3',self.sent[-1]['body']);self.assertEqual(self.prompts,[])
    fetch.assert_called_once()

async def test_numeric_draft_is_withheld_until_checked(self):
    self.enable_search();self.cfg['sms_evidence_guard_enabled']=True
    draft=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'The hardness is 6-7.'}}]})
    with patch('sms_gateway.requests.post',return_value=draft),patch('sms_gateway.fetch_results',return_value=HITS),patch('sms_gateway.prepare_evidence',return_value=RECORDS),patch('sms_gateway.answer_from_evidence',return_value=('The measured hardness is 2.5-3.',HITS,True)):
        await self.request({'Body':"What is mica's hardness?"});await self.process()
    self.assertNotIn('6-7',self.sent[-1]['body']);self.assertIn('2.5-3',self.sent[-1]['body'])
    self.assertIn('Sources:',self.sent[-1]['body'])
    self.assertEqual(self.rows('SELECT reason FROM search_routes'),[('numeric_verification',)])

async def test_verification_failure_does_not_enter_history_as_a_fact(self):
    self.enable_search();self.cfg['sms_evidence_guard_enabled']=True
    with patch('sms_gateway.fetch_results',return_value=HITS),patch('sms_gateway.prepare_evidence',return_value=RECORDS),patch('sms_gateway.answer_from_evidence',return_value=("I couldn't verify the requested value from these passages.",HITS,False)):
        await self.request({'Body':'Please verify the measured hardness.'});await self.process()
    self.assertIn("couldn't verify",self.sent[-1]['body'])
    self.assertIn('https://example.edu/mineral',self.sent[-1]['body'])
    self.assertEqual(self.rows('SELECT * FROM history'),[])

async def test_deterministic_conversion_does_not_need_search(self):
    self.enable_search();self.cfg['sms_evidence_guard_enabled']=True
    with patch('sms_gateway.fetch_results') as fetch:
        await self.request({'Body':'Convert 20 km to miles'});await self.process()
    fetch.assert_not_called();self.assertEqual(self.prompts,[])
    self.assertIn('12.4',self.sent[-1]['body'])

async def test_numeric_answer_without_search_cannot_be_passed_as_verified(self):
    self.cfg['sms_evidence_guard_enabled']=True
    response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'The measured value is 6-7.'}}]})
    with patch('sms_gateway.requests.post',return_value=response):
        await self.request({'Body':'What is the measured value?'});await self.process()
    self.assertNotIn('6-7',self.sent[-1]['body']);self.assertIn("haven't checked",self.sent[-1]['body'])

async def test_quick_answer_skips_progress_sms_and_never_waits(self):
    self.cfg.update(sms_adaptive_notices_enabled=True,sms_progress_rest_enabled=True,sms_progress_delay_seconds=6,sms_progress_wait_seconds=0)
    await self.request({'Body':'Explain a piggy bank.'});await self.process()
    self.assertEqual([m['body'] for m in self.sent],['Hello Andrew.'])
    self.assertEqual(self.rows('SELECT delivery,outbound_sid FROM progress_notices'),[('skipped',None)])
    self.assertEqual(self.rows('SELECT state FROM inbox'),[('sent',)])
    self.assertFalse(await self.process())

async def test_slow_direct_work_waits_for_route_before_notice(self):
    self.cfg.update(sms_adaptive_notices_enabled=True,sms_progress_rest_enabled=True,sms_progress_delay_seconds=0.15,sms_progress_wait_seconds=0,
                    sms_evidence_guard_enabled=True)
    entered=threading.Event();release=threading.Event()
    def slow(*args,**kwargs):
        entered.set();release.wait(3)
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'A completed explanation.'}}]})
    with patch('sms_gateway.requests.post',side_effect=slow):
        for fn in self.app.router.on_startup:await fn()
        try:
            await self.request({'Body':'Explain a complicated topic.'})
            for _ in range(100):
                if entered.is_set():break
                await asyncio.sleep(0.005)
            self.assertEqual(self.sent,[])
            await asyncio.sleep(0.2)
            self.assertEqual(self.sent,[])
            release.set()
            for _ in range(100):
                if self.sent:break
                await asyncio.sleep(0.01)
            self.assertEqual(self.sent[0]['body'],'Responding...')
            await self.request({'MessageSid':'SM'+'f'*32,'MessageStatus':'delivered'},path='/sms/status',query='notice=SM'+'a'*32)
            for _ in range(100):
                if len(self.sent)>1:break
                await asyncio.sleep(0.01)
            self.assertEqual(self.sent[-1]['body'],'A completed explanation.')
        finally:
            release.set()
            for fn in self.app.router.on_shutdown:await fn()
            self.app.router.on_shutdown.clear()

for fn in [test_explicit_citation_request_uses_grounded_lookup_without_draft,test_numeric_draft_is_withheld_until_checked,
           test_verification_failure_does_not_enter_history_as_a_fact,test_deterministic_conversion_does_not_need_search,
           test_numeric_answer_without_search_cannot_be_passed_as_verified,test_quick_answer_skips_progress_sms_and_never_waits,
           test_slow_direct_work_waits_for_route_before_notice]:setattr(BackendEvidenceTests,fn.__name__,fn)
