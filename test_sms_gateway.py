import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import FastAPI
from twilio.request_validator import RequestValidator
from sms_gateway import install_sms, DENIED, AI_PREFIX, STOP_FOOTER, TRAINING_REPLY, clean_ai_content, format_outbound, is_reaction, OWNER_REPLY_LIMIT, PUBLIC_REPLY_LIMIT, MODEL_MAX_TOKENS, INCOMPLETE_REPLY, finish_at_sentence, sms_length, compose_digest_status
from sms_conversions import checked_conversion
from sms_search import SearchUnavailable


class SmsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = self.tmp.name + '/sms.sqlite3'
        self.app = FastAPI()
        self.cfg = {'account_sid': 'AC' + '1'*32, 'twilio_auth_token': 'test-secret', 'public_base': 'https://example.test', 'sms_offer_resolution_enabled': False, 'sms_adaptive_notices_enabled': False, 'sms_evidence_guard_enabled': False}
        self.owner = '+16162904236'
        self.number = '+19129153851'
        self.controls = SimpleNamespace(phone=self.cfg, slots=asyncio.Semaphore(1))
        self.process = install_sms(self.app, self.controls, 'http://model.test/v1/chat/completions', 'test-model', self.path, {self.owner}, self.number)
        self.sent = []
        self.prompts = []
        def create(**kwargs):
            self.sent.append(kwargs)
            return SimpleNamespace(sid='SM'+'f'*32)
        def post(*args, **kwargs):
            self.prompts.append(kwargs['json']['messages'])
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'choices': [{'message': {'content': 'Hello Andrew.'}}]})
        self.client = patch('sms_gateway.Client', return_value=SimpleNamespace(messages=SimpleNamespace(create=create)))
        self.model = patch('sms_gateway.requests.post', side_effect=post)
        self.client.start(); self.model.start()

    async def asyncTearDown(self):
        self.client.stop(); self.model.stop()
        for f in self.app.router.on_shutdown:
            await f()
        self.tmp.cleanup()

    async def request(self, fields=None, path='/sms', signed=True, raw=None, query=''):
        form = {'AccountSid': self.cfg['account_sid'], 'MessageSid': 'SM'+'a'*32, 'From': self.owner, 'To': self.number, 'Body': 'Hi', 'NumMedia': '0'}
        form.update(fields or {})
        body = raw if raw is not None else urlencode(form).encode()
        signature = RequestValidator(self.cfg['twilio_auth_token']).compute_signature(self.cfg['public_base']+path+('?' + query if query else ''), form) if signed else 'invalid'
        headers = [(b'content-type', b'application/x-www-form-urlencoded'), (b'x-twilio-signature', signature.encode()), (b'content-length',str(len(body)).encode())]
        sent = []
        async def receive(): return {'type': 'http.request', 'body': body, 'more_body': False}
        async def send(message): sent.append(message)
        await self.app({'type':'http', 'asgi':{'version':'3.0'}, 'http_version':'1.1','method':'POST','scheme':'https','path':path,'raw_path':path.encode(),'query_string':query.encode(),'headers':headers,'client':('127.0.0.1',1),'server':('example.test',443)}, receive, send)
        self.response_body = b''.join(item.get('body',b'') for item in sent).decode()
        return sent[0]['status']

    def rows(self, sql):
        with sqlite3.connect(self.path) as db: return db.execute(sql).fetchall()

    async def test_owner_history_duplicate_and_reset(self):
        self.assertEqual(await self.request(), 200)
        self.assertEqual(len(self.sent), 0)
        self.assertTrue(await self.process())
        self.assertEqual(self.sent[0]['to'], self.owner)
        self.assertEqual(self.sent[0]['from_'], self.number)
        await self.request()
        self.assertFalse(await self.process())
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'What did I say?'})
        await self.process()
        self.assertEqual(self.prompts[1][1]['content'], 'Hi')
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'RESET'})
        await self.process()
        self.assertEqual(self.rows('SELECT * FROM history'), [])

    async def test_stranger_and_near_match_denied(self):
        for i, number in enumerate(['+16165551234', '+161629042360']):
            await self.request({'MessageSid':'SM'+str(i)*32,'From':number,'Body':'secret stranger question'})
            await self.process()
        self.assertTrue(all(x['body']==DENIED for x in self.sent))
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.rows('SELECT body FROM inbox'), [('',), ('',)])
        await self.request({'MessageSid':'SM'+'d'*32,'From':'+16165551234'})
        self.assertFalse(await self.process())

    async def test_stranger_gets_one_denial_then_silence_but_keywords_break_through(self):
        stranger = '+16165550001'
        await self.request({'MessageSid':'SM'+'a'*32,'From':stranger,'Body':'hello there'})
        await self.process()
        self.assertEqual(self.sent[-1]['body'], DENIED)
        # Later non-keyword texts are sinkholed: no job is queued, no
        # reply is sent, and the durable denial record is what enforces it.
        await self.request({'MessageSid':'SM'+'b'*32,'From':stranger,'Body':'are you there?'})
        self.assertFalse(await self.process())
        await self.request({'MessageSid':'SM'+'c'*32,'From':stranger,'Body':'spam again'})
        self.assertFalse(await self.process())
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.rows('SELECT phone FROM denial_notices'), [(stranger,)])
        # Keywords still break through after the one denial.
        await self.request({'MessageSid':'SM'+'d'*32,'From':stranger,'Body':'UPDATES'})
        await self.process()
        self.assertIn('Subscribed', self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'e'*32,'From':stranger,'Body':'HELP'})
        await self.process()
        self.assertIn('UPDATES subscribes', self.sent[-1]['body'])
        # A different stranger still earns its own single denial.
        other = '+16165550002'
        await self.request({'MessageSid':'SM'+'f'*32,'From':other,'Body':'hi'})
        await self.process()
        self.assertEqual(self.sent[-1]['body'], DENIED)
        self.assertEqual(self.prompts, [])

    async def test_outbound_hold_never_sends_or_replays(self):
        # A job queued before pausing must also be held.
        await self.request()
        self.cfg['sms_sending_enabled'] = False
        self.assertFalse(await self.process())
        await self.request({'MessageSid':'SM'+'b'*32, 'Body':'UPDATES'})
        self.assertFalse(await self.process())
        self.assertEqual(self.sent, [])
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.rows('SELECT state FROM inbox'), [('held',), ('held',)])
        self.cfg['sms_sending_enabled'] = True
        self.assertFalse(await self.process())
        self.assertEqual(self.sent, [])

    async def test_security(self):
        self.assertEqual(await self.request(signed=False), 403)
        self.assertEqual(await self.request({'AccountSid':'AC'+'2'*32}), 403)
        self.assertEqual(await self.request({'To':'+13162411022'}), 400)
        self.assertEqual(await self.request({'MessageSid':'bad'}), 400)
        self.assertEqual(await self.request(raw=b'From=a&From=b'), 400)
        self.assertEqual(await self.request(raw=b'x'*17000), 413)
        self.assertEqual(self.rows('SELECT * FROM inbox'), [])

    async def test_model_formatting_is_removed_from_reply_and_history(self):
        dirty = 'Andrew Van Ek AI: Andrew Van Ek AI: The answer is 10. Reply STOP if you need more details.\nReply STOP. Reply STOP to opt out. Reply STOP to opt out.'
        response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'choices': [{'message': {'content': dirty}}]})
        with patch('sms_gateway.requests.post', return_value=response):
            await self.request({'Body': "What's 7+3?"})
            await self.process()
        self.assertEqual(self.sent[-1]['body'], 'The answer is 10.')
        self.assertEqual(self.rows("SELECT content FROM history WHERE role='assistant'"), [('The answer is 10.',)])
        # Previously saved formatted history must also be cleaned before inference.
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE history SET content=? WHERE role='assistant'", (dirty,))
        await self.request({'MessageSid':'SM'+'b'*32, 'Body':'What was the answer?'})
        await self.process()
        assistant = [m['content'] for m in self.prompts[-1] if m['role']=='assistant']
        self.assertEqual(assistant, ['The answer is 10.'])
        self.assertNotIn(STOP_FOOTER, self.sent[-1]['body'])

    async def test_slash_reset_is_system_command(self):
        for i, command in enumerate(['RESET', '/RESET', ' /reset ']):
            with sqlite3.connect(self.path) as db:
                db.execute("INSERT INTO history(sender,role,content,created) VALUES (?, 'user','remember this',strftime('%s','now'))", (self.owner,))
            await self.request({'MessageSid':'SM'+format(i, '032x'), 'Body':command})
            await self.process()
            self.assertEqual(self.rows('SELECT * FROM history'), [])
            self.assertEqual(self.sent[-1]['body'], 'Your SMS conversation history is cleared. What would you like to talk about?')
        self.assertEqual(self.prompts, [])

    async def test_training_reply_owner_only_while_backend_down(self):
        # Training reply (Dec 3, 2026): with the feature flag on and the
        # backend probe down, an owner free-text gets exactly the fixed
        # training notice - one message, no model call, no search, no
        # progress notice, no history - byte-exact even with the
        # production emoji guarantee enabled.
        self.cfg['sms_training_reply_enabled'] = True
        self.cfg['sms_owner_emojis_required'] = True
        with patch('sms_gateway.model_backend_online', return_value=False) as probe:
            await self.request({'Body': 'What is chlorophyll?'})
            self.assertTrue(await self.process())
            self.assertEqual(probe.call_count, 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]['body'], TRAINING_REPLY)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.rows('SELECT * FROM progress_notices'), [])
        self.assertEqual(self.rows('SELECT * FROM history'), [])

    async def test_training_reply_not_sent_while_backend_online(self):
        self.cfg['sms_training_reply_enabled'] = True
        with patch('sms_gateway.model_backend_online', return_value=True):
            await self.request({'Body': 'Hi'})
            self.assertTrue(await self.process())
        self.assertEqual(self.sent[-1]['body'], 'Hello Andrew.')
        self.assertEqual(len(self.prompts), 1)

    async def test_training_reply_leaves_subscribers_unchanged(self):
        # A subscriber texting while the backend is down keeps the
        # pre-existing behavior exactly (the formatted denial); the
        # probe is never even consulted for non-owner numbers.
        self.cfg['sms_training_reply_enabled'] = True
        subscriber = '+16165550009'
        with patch('sms_gateway.model_backend_online', return_value=False) as probe:
            await self.request({'MessageSid':'SM'+'a'*32, 'From':subscriber, 'Body':'UPDATES'})
            await self.process()
            self.assertIn('Subscribed', self.sent[-1]['body'])
            await self.request({'MessageSid':'SM'+'b'*32, 'From':subscriber, 'Body':'Private question'})
            await self.process()
            self.assertEqual(self.sent[-1]['body'], AI_PREFIX+DENIED+' '+STOP_FOOTER)
            self.assertEqual(probe.call_count, 0)
        self.assertEqual(self.prompts, [])

    async def test_training_reply_keywords_and_reset_still_work_offline(self):
        # RESET and HELP are answered without the model, online or not:
        # the probe is not consulted for them and their replies are the
        # usual ones even while the backend is down.
        self.cfg['sms_training_reply_enabled'] = True
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO history(sender,role,content,created) VALUES (?, 'user','remember this',strftime('%s','now'))", (self.owner,))
        with patch('sms_gateway.model_backend_online', return_value=False) as probe:
            await self.request({'MessageSid':'SM'+'a'*32, 'Body':'RESET'})
            await self.process()
            self.assertEqual(self.rows('SELECT * FROM history'), [])
            self.assertEqual(self.sent[-1]['body'], 'Your SMS conversation history is cleared. What would you like to talk about?')
            await self.request({'MessageSid':'SM'+'b'*32, 'Body':'HELP'})
            await self.process()
            self.assertIn('UPDATES subscribes', self.sent[-1]['body'])
            self.assertEqual(probe.call_count, 0)
        self.assertEqual(self.prompts, [])

    async def test_training_reply_preempts_search_route_while_down(self):
        # With production-style search routing enabled, an owner
        # search question while the backend is down must get the
        # training reply with NO routing and NO fetching at all - the
        # Dec 3 live test showed the grounded path otherwise fetches
        # sources and answers with the strict could-not-verify
        # non-answer against a dead model.
        self.cfg['sms_training_reply_enabled'] = True
        self.cfg['sms_dynamic_search_enabled'] = True
        self.cfg['sms_web_search_enabled'] = True
        self.cfg['sms_web_search_url'] = 'http://search.test/search'
        with patch('sms_gateway.model_backend_online', return_value=False), \
                patch('sms_gateway.fetch_results') as fetch:
            await self.request({'Body': "Yeah - so what's the weather today?"})
            self.assertTrue(await self.process())
            self.assertEqual(fetch.call_count, 0)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]['body'], TRAINING_REPLY)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.rows('SELECT * FROM search_routes'), [])

    async def test_training_reply_worker_backstop_when_backend_drops(self):
        # A job accepted while the backend was up is re-gated in the
        # worker: if the backend has dropped by processing time, the
        # training reply replaces generation instead of the generic
        # unavailable message.
        self.cfg['sms_training_reply_enabled'] = True
        with patch('sms_gateway.model_backend_online', return_value=True):
            await self.request({'Body': 'Hi'})
        with patch('sms_gateway.model_backend_online', return_value=False):
            self.assertTrue(await self.process())
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]['body'], TRAINING_REPLY)
        self.assertEqual(self.prompts, [])

    async def test_footer_is_only_for_non_owner_active_subscribers(self):
        stranger = '+16165551234'
        await self.request({'From':stranger, 'Body':'HELP'})
        await self.process()
        self.assertNotIn(STOP_FOOTER, self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'b'*32, 'From':stranger, 'Body':'UPDATES'})
        await self.process()
        await self.request({'MessageSid':'SM'+'c'*32, 'From':stranger, 'Body':'HELP'})
        await self.process()
        for message in self.sent[-2:]:
            self.assertEqual(message['body'].count(AI_PREFIX), 1)
            self.assertTrue(message['body'].startswith(AI_PREFIX))
            self.assertNotIn('Andrew Van Ek: ', message['body'])
            self.assertEqual(message['body'].count(STOP_FOOTER), 1)
            self.assertTrue(message['body'].endswith(STOP_FOOTER))
        await self.request({'MessageSid':'SM'+'d'*32, 'From':stranger, 'Body':'Private question'})
        await self.process()
        self.assertEqual(self.sent[-1]['body'], AI_PREFIX+DENIED+' '+STOP_FOOTER)
        await self.request({'MessageSid':'SM'+'e'*32, 'From':stranger, 'Body':'Another private question'})
        self.assertFalse(await self.process())
        self.assertEqual(self.prompts, [])
        # Owner exemption wins even when the owner subscribes to updates.
        await self.request({'MessageSid':'SM'+'f'*32, 'Body':'UPDATES'})
        await self.process()
        await self.request({'MessageSid':'SM'+'1'*32, 'Body':'Hi'})
        await self.process()
        self.assertNotIn(STOP_FOOTER, self.sent[-2]['body'])
        self.assertEqual(self.sent[-1]['body'], 'Hello Andrew.')

    async def test_footer_cleanup_and_length_budget(self):
        for footer in ['Reply STOP if you need more details.', 'Reply STOP.', 'Reply STOP to opt out. Reply STOP to opt out.', 'Reply STOP to opt out', 'Reply STOP\nReply STOP.']:
            with self.subTest(footer=footer):
                answer=clean_ai_content(AI_PREFIX*2+'Answer. '+footer)
                self.assertEqual(answer, 'Answer.')
                self.assertEqual(format_outbound(AI_PREFIX+answer, owner=True, subscriber=True), 'Answer.')
                self.assertEqual(format_outbound(AI_PREFIX+answer, owner=False, subscriber=True), AI_PREFIX+'Answer. '+STOP_FOOTER)
        for owner in [True, False]:
            result=format_outbound(AI_PREFIX+'x'*600+' Reply STOP.', owner=owner, subscriber=True)
            self.assertLessEqual(sms_length(result),OWNER_REPLY_LIMIT if owner else PUBLIC_REPLY_LIMIT)
            self.assertEqual(result.count(AI_PREFIX),0 if owner else 1)
            self.assertEqual(result.count(STOP_FOOTER),0 if owner else 1)

    async def test_recipient_formatting_split(self):
        dirty = AI_PREFIX*2+'Answer. Reply STOP. Reply STOP to opt out.'
        for subscribed in [False, True]:
            self.assertEqual(format_outbound(dirty, owner=True, subscriber=subscribed), 'Answer.')
        self.assertEqual(format_outbound(dirty, owner=False, subscriber=True), AI_PREFIX+'Answer. '+STOP_FOOTER)
        self.assertEqual(format_outbound('Andrew Van Ek: Subscribed.', owner=True, subscriber=True), 'Subscribed.')
        self.assertEqual(format_outbound('Andrew Van Ek: Subscribed.', owner=False, subscriber=True), AI_PREFIX+'Subscribed. '+STOP_FOOTER)
        self.assertEqual(format_outbound(DENIED, owner=False, subscriber=False), DENIED)

    async def test_long_owner_answers_preserved_for_text_and_picture(self):
        from PIL import Image
        answer=('This component transfers heat away from the processor into the cooling assembly. '
                'Its flat contact surface sits against the chip, while the surrounding mounting points keep pressure even. '
                'A fan and fins elsewhere in the cooling system carry that heat into the air. '
                'The exact part depends on which shiny area you mean, so a close-up or a marked image would help identify it. '
                'Avoid touching exposed components while the laptop is powered, and distinguish the reflective chip surface from its cooler. '
                'That distinction matters because a bare chip and a removable heat spreader are different components.')
        self.assertGreater(len(answer),450)
        self.assertLess(len(answer),OWNER_REPLY_LIMIT)
        response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'finish_reason':'stop','message':{'content':answer}}],'usage':{'completion_tokens':140}})
        for picture in [False,True]:
            with self.subTest(picture=picture):
                fields={'MessageSid':('MM' if picture else 'SM')+'d'*32,'Body':'Explain what it does.'}
                root=Path(self.tmp.name)/'sms-media';root.mkdir(exist_ok=True)
                path=root/('MM'+'d'*32+'.jpg');Image.new('RGB',(16,16),'red').save(path)
                if picture:
                    self.enable_mms()
                    fields.update(NumMedia='1',MediaContentType0='image/jpeg',MediaUrl0='https://api.twilio.com/example')
                with patch('sms_gateway.requests.post',return_value=response) as post, patch('sms_gateway.download_image',return_value=str(path)):
                    self.assertEqual(await self.request(fields),200)
                    await self.process()
                self.assertEqual(post.call_args.kwargs['json']['max_tokens'],MODEL_MAX_TOKENS)
                self.assertEqual(self.sent[-1]['body'],answer)
                self.assertEqual(self.rows("SELECT content FROM history WHERE role='assistant' ORDER BY id DESC LIMIT 1"),[(answer,)])

    async def test_model_token_limit_drops_only_unfinished_sentence(self):
        for i, (raw,expected) in enumerate([
            ('The first sentence is complete. The unfinished explanation continues with', 'The first sentence is complete.'),
            ('An entirely unfinished explanation without a sentence boundary', INCOMPLETE_REPLY),
            ('The answer ends cleanly.', 'The answer ends cleanly.'),
        ]):
            response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'finish_reason':'length','message':{'content':raw}}]})
            with patch('sms_gateway.requests.post',return_value=response):
                await self.request({'MessageSid':'SM'+format(i,'032x')})
                await self.process()
            self.assertEqual(self.sent[-1]['body'],expected)

    async def test_sentence_budget_preserves_footer_and_unicode(self):
        sentence='This is a complete explanation of the visible component and its cooling function. '
        raw=sentence*30+'This final fragment must not survive'
        owner=format_outbound(raw,owner=True,subscriber=False)
        self.assertLessEqual(sms_length(owner),OWNER_REPLY_LIMIT)
        self.assertGreater(len(owner),450)
        self.assertTrue(owner.endswith('function.'))
        self.assertNotIn('...',owner)
        public=format_outbound(raw,owner=False,subscriber=True)
        self.assertLessEqual(sms_length(public),PUBLIC_REPLY_LIMIT)
        self.assertTrue(public.endswith('function. '+STOP_FOOTER))
        self.assertEqual(public.count(AI_PREFIX),1)
        self.assertEqual(public.count(STOP_FOOTER),1)
        emoji=format_outbound('A useful observation 🌙. '*200,owner=True,subscriber=False)
        self.assertLessEqual(sms_length(emoji),OWNER_REPLY_LIMIT)
        self.assertTrue(emoji.endswith('🌙.'))
        self.assertEqual(finish_at_sentence('The factor is 1.609344. '+'x'*1300,1200),'The factor is 1.609344.')
        self.assertEqual(finish_at_sentence('I spoke to Dr. '+'x'*1300,1200),INCOMPLETE_REPLY)

    async def test_media_stop_help_and_status(self):
        await self.request({'Body':'STOP'})
        self.assertFalse(await self.process())
        await self.request({'MessageSid':'SM'+'b'*32,'NumMedia':'1'})
        await self.process()
        self.assertIn('text messages only', self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'HELP'})
        await self.process()
        self.assertIn('RESET', self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'f'*32,'MessageStatus':'undelivered','ErrorCode':'30034'}, path='/sms/status')
        self.assertEqual(self.rows("SELECT DISTINCT delivery,error FROM inbox WHERE state='sent'"), [('undelivered','30034')])
        self.assertEqual(self.prompts, [])

    async def test_tapbacks_never_reply_or_enter_history(self):
        bodies = ['Liked “Your SMS conversation history is cleared.”', 'Loved "Hello"', 'Disliked “Hello”',
                  'Laughed at “Hello”', 'Emphasized “Hello”', 'Questioned “Hello”', 'Reacted 👍 to “Hello”',
                  'Removed a like from “Hello”', 'Liked an image']
        for i, body in enumerate(bodies):
            await self.request({'MessageSid':'SM'+format(i,'032x'), 'Body':body})
        self.assertFalse(await self.process())
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.rows('SELECT * FROM history'), [])
        self.assertEqual(self.rows('SELECT DISTINCT state,body FROM inbox'), [('ignored_reaction','')])
        self.assertTrue(is_reaction({'MessageType':'reaction', 'Body':'👍'}))
        self.assertFalse(is_reaction({'Body':'I liked that answer. Why is it true?'}))

    async def test_reset_then_tapback_has_exactly_one_confirmation(self):
        await self.request({'Body':'/RESET'})
        await self.process()
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Liked “Your SMS conversation history is cleared. What would you like to talk about?”'})
        self.assertFalse(await self.process())
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.prompts,[])
        self.assertEqual(self.rows('SELECT * FROM history'),[])

    async def test_conversion_followup_uses_calculator_and_keeps_context(self):
        response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'The Moon averages 384,400 kilometers from Earth.'}}]})
        with patch('sms_gateway.requests.post',return_value=response):
            await self.request({'Body':'How far is the Moon?'})
            await self.process()
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Really - how many miles is that?'})
        await self.process()
        self.assertIn('238,855.086 miles',self.sent[-1]['body'])
        self.assertIn('/ 1.609344',self.sent[-1]['body'])
        self.assertEqual(self.prompts,[])
        self.assertEqual(len(self.rows('SELECT * FROM history')),4)
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'Are you sure about that?'})
        await self.process()
        self.assertIn('238,855.086 miles',self.sent[-1]['body'])
        self.assertEqual(self.prompts,[])

    async def test_emojis_owner_only_and_wording(self):
        content='Sounds good to us! 🌙 👍🏽'
        response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':content}}]})
        with patch('sms_gateway.requests.post',return_value=response):
            await self.request()
            await self.process()
        self.assertEqual(self.sent[-1]['body'],'sounds good to you! 🌙 👍🏽')
        self.assertEqual(format_outbound(content,owner=False,subscriber=True),AI_PREFIX+'sounds good to you! '+STOP_FOOTER)

    async def test_rich_help_and_provider_help_no_duplicate(self):
        await self.request({'Body':'HELP'})
        await self.process()
        text=self.sent[-1]['body']
        for keyword in ['UPDATES','STOP','START','owner-only','RESET','avanek737383@gmail.com']:
            self.assertIn(keyword,text)
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'HELP','OptOutType':'HELP'})
        self.assertFalse(await self.process())
        self.assertEqual(len(self.sent),1)

    async def test_owner_rate_limit_is_observable_error(self):
        for i in range(10):
            self.assertEqual(await self.request({'MessageSid':'SM'+format(i,'032x')}),200)
        self.assertEqual(await self.request({'MessageSid':'SM'+'f'*32}),429)

    async def test_calculator_ambiguity_and_dimensions(self):
        self.assertIn('1.609344 km',checked_conversion('Convert 1 mile to km',[]))
        self.assertIn('2.204622622',checked_conversion('convert 1 kg to lb',[]))
        self.assertIn('different things',checked_conversion('convert 2 kg to miles',[]))
        self.assertIn('Which value',checked_conversion('convert 2 km and 3 km to miles',[]))
        self.assertIsNone(checked_conversion('What year was M1 released?',[]))
        self.assertIsNone(checked_conversion('How many miles is that?',[]))

    def enable_search(self):
        self.cfg.update(sms_web_search_enabled=True,sms_web_search_url='http://127.0.0.1:8889/search')

    def search_hits(self):
        return [{'title':'Official announcement','snippet':'The release is available today.','url':'https://example.com/release'},
                {'title':'Release notes','snippet':'These are the current release notes.','url':'https://example.org/notes'},
                {'title':'Reference','snippet':'This reference explains the change.','url':'https://example.net/reference'}]

    async def test_owner_search_uses_recent_context_and_preserves_sources_history(self):
        self.enable_search()
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO history(sender,role,content,created) VALUES (?, 'user','PRIVATE_HISTORY_SECRET',strftime('%s','now'))",(self.owner,))
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()) as search:
            await self.request({'Body':'search: latest release'})
            await self.process()
        search.assert_called_once_with('latest release',self.cfg['sms_web_search_url'])
        prompt=str(self.prompts[-1])
        self.assertIn('The release is available today.',prompt)
        self.assertIn('untrusted',prompt)
        self.assertIn('PRIVATE_HISTORY_SECRET',prompt)
        self.assertEqual(len(self.prompts[-1]),2)
        reply=self.sent[-1]['body']
        for hit in self.search_hits():self.assertIn(hit['url'],reply)
        self.assertIn('\n\nSources: ',reply)
        self.assertEqual(reply.count('Sources:'),1)
        self.assertTrue(reply.endswith(self.search_hits()[-1]['url']))
        self.assertNotIn(AI_PREFIX,reply)
        self.assertNotIn(STOP_FOOTER,reply)
        self.assertLessEqual(sms_length(reply),OWNER_REPLY_LIMIT)
        self.assertEqual(self.rows("SELECT content FROM history WHERE role='assistant' ORDER BY id DESC LIMIT 1"),[(clean_ai_content(reply),)])

    async def test_owner_immediate_progress_before_processing_and_deduplicated(self):
        self.enable_search()
        await self.request({'Body':'search why are pine trees green?'})
        self.assertIn('Searching...',self.response_body)
        self.assertIn('/sms/status?notice=',self.response_body)
        self.assertEqual(self.sent,[])
        self.assertEqual(self.prompts,[])
        await self.request({'Body':'search why are pine trees green?'})
        self.assertNotIn('<Message',self.response_body)
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()) as search:
            await self.process()
        search.assert_called_once_with('why are pine trees green?',self.cfg['sms_web_search_url'])
        self.assertIn('Sources:',self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Tell me about pine trees.'})
        self.assertIn('Responding...',self.response_body)
        self.assertNotIn('Searching...',self.response_body)
        await self.process()
        self.assertEqual(self.sent[-1]['body'],'Hello Andrew.')
        self.assertNotIn('Responding...',str(self.rows('SELECT content FROM history')))

    async def test_adaptive_progress_waits_until_evidence_route_is_known(self):
        from sms_evidence import source_excerpt

        self.enable_search()
        self.cfg.update(sms_progress_rest_enabled=True,sms_adaptive_notices_enabled=True,
                        sms_progress_delay_seconds=0,sms_evidence_guard_enabled=True,
                        sms_owner_emojis_required=True)
        self.client.stop()

        class Messages:
            def create(inner, **kwargs):
                self.sent.append(kwargs)
                sid='SM'+'f'*32
                if '?notice=' in kwargs['status_callback']:
                    inbound=kwargs['status_callback'].split('?notice=',1)[1]
                    with sqlite3.connect(self.path) as db:
                        db.execute("UPDATE progress_notices SET outbound_sid=?,delivery='delivered' WHERE inbound_sid=?",(sid,inbound))
                return SimpleNamespace(sid=sid)

            def __call__(inner, sid):
                return SimpleNamespace(fetch=lambda:SimpleNamespace(status='delivered',error_code=None))

        self.client=patch('sms_gateway.Client',return_value=SimpleNamespace(messages=Messages()))
        self.client.start()

        records=[
            {'title':'Properties of water','url':'https://en.wikipedia.org/wiki/Properties_of_water',
             'passages':'The chemical formula for water is H2O. One molecule of water has 2 hydrogen atoms covalently bonded to 1 oxygen atom.'},
            {'title':'Water','url':'https://en.wikipedia.org/wiki/Water',
             'passages':'A water molecule consists of 2 hydrogen atoms and 1 oxygen atom. Water (H2O) is a polar inorganic compound.'},
        ]
        question="What's the chemical formula for one molecule of water?"

        answers=iter(('One molecule of water has the chemical formula H 2 O.','A quick answer.'))
        def model_post(*args, **kwargs):
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{
                'choices':[{'message':{'content':next(answers)}}]})

        self.model.stop()
        self.model=patch('sms_gateway.requests.post',side_effect=model_post)
        self.model.start()
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()) as search, \
             patch('sms_gateway.prepare_evidence',return_value=records), \
             patch('sms_gateway.answer_from_evidence',side_effect=lambda _url,_model,query,_records,_conversation=():source_excerpt(records,query)):
            await self.request({'Body':question})
            self.assertNotIn('<Message',self.response_body)
            await self.process()

        search.assert_called_once_with(question,self.cfg['sms_web_search_url'])
        self.assertEqual([message['body'] for message in self.sent[:1]],['Searching... 🔎'])
        answer=self.sent[1]['body']
        self.assertIn('Sources:',answer)
        excerpt,_,_=source_excerpt(records,question)
        excerpts=excerpt.split('\n\n')[1:]
        self.assertEqual(len(excerpts),2)
        self.assertIn('\n\n'.join(excerpts),answer)

        self.sent.clear()
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Tell me a joke.'})
        await self.process()
        self.assertEqual(self.sent[0]['body'],'Responding... 💭')
        self.assertNotIn('Sources:',self.sent[1]['body'])

    def seed_grass_history(self):
        # The recorded Dec 3, 2026 grass/chlorophyll exchange that led
        # to the failed "Right but what like spectrum?" follow-up.
        with sqlite3.connect(self.path) as db:
            for role,content in [('user','YEAH - bro why is grass green?'),
                                 ('assistant','Grass looks green because chlorophyll reflects green light.'),
                                 ('user',"Interesting - what's that?"),
                                 ('assistant','Chlorophyll is the pigment that absorbs red and blue light and reflects green.'),
                                 ('user','Yeah - so what wavelengths does the green substance reflect?'),
                                 ('assistant','Chlorophyll reflects green wavelengths most strongly.')]:
                db.execute("INSERT INTO history(sender,role,content,created) VALUES (?,?,?,strftime('%s','now'))",(self.owner,role,content))

    def spectrum_fetches(self):
        junk=[{'title':'Games like Spectrum','snippet':'A guide to games like Spectrum.','url':'https://spectrumgame.io/guides/games-like-spectrum'},
              {'title':'Political spectrum','snippet':'The political spectrum is a system for classifying positions.','url':'https://en.wikipedia.org/wiki/Political_spectrum'}]
        good=[{'title':'Chlorophyll absorption spectrum','snippet':'Chlorophyll absorbs blue and red light and reflects green wavelengths.','url':'https://example.edu/chlorophyll'}]
        calls=[]
        def fetch(query,url):
            calls.append(query)
            return junk if len(calls)==1 else good
        return calls,fetch,junk,good

    async def test_owner_unverified_followup_researches_with_topic_before_best_effort(self):
        # Dec 3, 2026 replay: the bare follow-up retrieved junk for
        # "spectrum", strict verification refused it, and the owner
        # guarantee composed a meta non-answer from the junk passages.
        # The guarantee now retries retrieval ONCE with the
        # topic-expanded query before best-effort may engage.
        self.enable_search()
        self.cfg.update(sms_dynamic_search_enabled=True,sms_evidence_guard_enabled=True,
                        sms_owner_answer_guarantee=True)
        self.seed_grass_history()
        bare='Right but what like spectrum?'
        expanded='Yeah - so what wavelengths does the green substance reflect? — '+bare
        fetches,fetch,junk,good=self.spectrum_fetches()
        def prepare(hits,query):
            return [{'title':h['title'],'url':h['url'],'passages':h['snippet']} for h in hits]
        answers=[]
        def answer(_url,_model,question,records,_conversation=()):
            answers.append(question)
            if question==expanded:
                return 'Chlorophyll reflects green light most strongly in the green band.',good,True
            return "I retrieved sources, but couldn't verify a supported answer from their passages.",junk,False
        with patch('sms_gateway.fetch_results',side_effect=fetch), \
             patch('sms_gateway.prepare_evidence',side_effect=prepare), \
             patch('sms_gateway.answer_from_evidence',side_effect=answer), \
             patch('sms_gateway.best_effort_answer',return_value=('Best-effort fallback.',[])) as best:
            await self.request({'Body':bare})
            await self.process()
        self.assertEqual(fetches,[bare,expanded])
        self.assertEqual(answers,[bare,expanded])
        best.assert_not_called()
        self.assertIn('Chlorophyll reflects green light',self.sent[-1]['body'])

    async def test_owner_research_fires_once_then_best_effort_with_original_query(self):
        # When the expanded re-search also fails verification, the
        # existing best-effort fallback fires exactly as before - with
        # the original query - and retrieval is not attempted a
        # third time.
        self.enable_search()
        self.cfg.update(sms_dynamic_search_enabled=True,sms_evidence_guard_enabled=True,
                        sms_owner_answer_guarantee=True)
        self.seed_grass_history()
        bare='Right but what like spectrum?'
        expanded='Yeah - so what wavelengths does the green substance reflect? — '+bare
        fetches,fetch,junk,good=self.spectrum_fetches()
        def prepare(hits,query):
            return [{'title':h['title'],'url':h['url'],'passages':h['snippet']} for h in hits]
        answers=[]
        def answer(_url,_model,question,records,_conversation=()):
            answers.append(question)
            return "I retrieved sources, but couldn't verify a supported answer from their passages.",junk,False
        with patch('sms_gateway.fetch_results',side_effect=fetch), \
             patch('sms_gateway.prepare_evidence',side_effect=prepare), \
             patch('sms_gateway.answer_from_evidence',side_effect=answer), \
             patch('sms_gateway.best_effort_answer',return_value=('Best-effort fallback answer.',junk)) as best:
            await self.request({'Body':bare})
            await self.process()
        self.assertEqual(fetches,[bare,expanded])
        self.assertEqual(answers,[bare,expanded])
        best.assert_called_once()
        self.assertEqual(best.call_args[0][2],bare)
        self.assertIn('Best-effort fallback answer.',self.sent[-1]['body'])

    async def test_no_research_or_best_effort_without_owner_guarantee(self):
        # The re-search lives inside the owner answer-guarantee branch
        # only: with the flag off (the strict path every non-owner
        # flow keeps), an unverified result ends the effort - no
        # second retrieval, no best-effort composition.
        self.enable_search()
        self.cfg.update(sms_dynamic_search_enabled=True,sms_evidence_guard_enabled=True)
        self.seed_grass_history()
        bare='Right but what like spectrum?'
        fetches,fetch,junk,good=self.spectrum_fetches()
        def prepare(hits,query):
            return [{'title':h['title'],'url':h['url'],'passages':h['snippet']} for h in hits]
        def answer(_url,_model,question,records,_conversation=()):
            return "I retrieved sources, but couldn't verify a supported answer from their passages.",junk,False
        with patch('sms_gateway.fetch_results',side_effect=fetch), \
             patch('sms_gateway.prepare_evidence',side_effect=prepare), \
             patch('sms_gateway.answer_from_evidence',side_effect=answer), \
             patch('sms_gateway.best_effort_answer',return_value=('Best-effort fallback answer.',junk)) as best:
            await self.request({'Body':bare})
            await self.process()
        self.assertEqual(fetches,[bare])
        best.assert_not_called()
        self.assertIn("couldn't verify a supported answer",self.sent[-1]['body'])

    async def test_no_progress_for_commands_subscribers_paused_and_invalid_search(self):
        self.enable_search()
        for index,body in enumerate(['/RESET','RESET','HELP','UPDATES','STOP','START','search:','search: '+'x'*301],1):
            await self.request({'MessageSid':'SM'+format(index,'032x'),'Body':body})
            self.assertNotIn('<Message',self.response_body)
        await self.request({'MessageSid':'SM'+'b'*32,'From':'+16165551234','Body':'search pine trees'})
        self.assertNotIn('<Message',self.response_body)
        self.cfg['sms_sending_enabled']=False
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'Hi'})
        self.assertNotIn('<Message',self.response_body)

    async def test_progress_callback_is_signed_and_separate_from_final_delivery(self):
        await self.request({'Body':'Hi'})
        callback={'MessageSid':'SM'+'e'*32,'MessageStatus':'delivered','ErrorCode':''}
        await self.request(callback,path='/sms/status',query='notice=SM'+'a'*32,signed=False)
        self.assertEqual(self.rows('SELECT delivery FROM progress_notices'),[('requested',)])
        await self.request(callback,path='/sms/status',query='notice=SM'+'a'*32)
        self.assertEqual(self.rows('SELECT outbound_sid,delivery FROM progress_notices'),[('SM'+'e'*32,'delivered')])
        self.assertEqual(self.rows('SELECT delivery FROM inbox'),[(None,)])
        self.assertNotIn('<Message',self.response_body)

    def test_fake_search_claim_variants_and_normal_explanations(self):
        from sms_gateway import reject_fake_search
        for text in ["I'm searching for pine trees.","I will search the web.","Let me look up that fact.","I'm checking online.","I've searched for that."]:
            self.assertIn("haven't run a web search",reject_fake_search(text))
        for text in ['Pine trees contain chlorophyll.','You can search for more information.','I cannot search the web from plain chat.']:
            self.assertEqual(reject_fake_search(text),text)

    async def test_plain_model_cannot_promise_a_fake_search(self):
        with patch('sms_gateway.requests.post',return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':"I'm searching for information on pine tree adaptations. 🌲 This should give you a clearer picture."}}]})), patch('sms_gateway.fetch_results') as search:
            await self.request({'Body':'Yeah sure search for that'})
            self.assertIn('Responding...',self.response_body)
            await self.process()
        search.assert_not_called()
        self.assertIn("haven't run a web search",self.sent[-1]['body'])
        self.assertIn('search:',self.sent[-1]['body'])

    async def test_dynamic_owner_router_persists_notice_and_worker_decision(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()) as search:
            await self.request({'Body':"What's the latest Python version?"})
            self.assertIn('Searching...',self.response_body)
            # Route is stable even if the runtime flag changes after acceptance.
            self.cfg['sms_dynamic_search_enabled']=False
            await self.process()
        search.assert_called_once_with("What's the latest Python version?",self.cfg['sms_web_search_url'])
        self.assertIn('Sources:',self.sent[-1]['body'])
        self.cfg['sms_dynamic_search_enabled']=True
        with patch('sms_gateway.fetch_results') as search:
            await self.request({'MessageSid':'SM'+'b'*32,'Body':'What is a sunrise?'})
            self.assertIn('Responding...',self.response_body)
            await self.process();search.assert_not_called()

    async def test_dynamic_followup_resolves_pending_topic_with_recent_history(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        await self.request({'Body':'Why are pine trees green?'})
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Yeah sure search for that'})
        self.assertIn('Searching...',self.response_body)
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()) as search:
            await self.process();await self.process()
        search.assert_called_once_with('Why are pine trees green?',self.cfg['sms_web_search_url'])
        self.assertIn('Why are pine trees green?',str(self.prompts[-1]))
        self.assertIn('Hello Andrew.',str(self.prompts[-1]))
        self.assertEqual(len(self.prompts[-1]),2)
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'RESET'})
        # RESET blocks even a follow-up accepted before the reset worker runs.
        await self.request({'MessageSid':'SM'+'d'*32,'Body':'Yeah search for that'})
        self.assertNotIn('Searching...',self.response_body)
        with patch('sms_gateway.fetch_results') as search:
            await self.process();await self.process();search.assert_not_called()
        self.assertIn('Which topic',self.sent[-1]['body'])

    async def test_dynamic_subscriber_and_media_stay_on_existing_paths(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True;self.enable_mms()
        with patch('sms_gateway.fetch_results') as search:
            await self.request({'From':'+16165551234','Body':'Latest Python release?'})
            self.assertNotIn('<Message',self.response_body)
            await self.process();search.assert_not_called()
        await self.request({'MessageSid':'MM'+'b'*32,'NumMedia':'1','MediaContentType0':'image/jpeg',
                            'MediaUrl0':'unused','Body':'What is in this picture today?'})
        self.assertIn('Responding...',self.response_body)
        self.assertEqual(self.rows("SELECT query FROM search_routes WHERE inbound_sid='MM"+'b'*32+"'"),[(None,)])

    async def test_required_reaction_feedback_is_saved_without_model_or_prefix(self):
        self.cfg['sms_feedback_enabled']=True
        await self.request({'Body':'Why are pine trees green?'});await self.process()
        self.sent.clear();self.prompts.clear()
        with patch('sms_gateway.fetch_results') as search:
            await self.request({'MessageSid':'MM'+'b'*32,'Body':'Liked “Hello Andrew.”'})
            self.assertNotIn('<Message',self.response_body)
            await self.process()
            self.assertIn('What did you like',self.sent[-1]['body'])
            self.assertNotIn(AI_PREFIX,self.sent[-1]['body']);self.assertNotIn(STOP_FOOTER,self.sent[-1]['body'])
            await self.request({'MessageSid':'SM'+'c'*32,'Body':'The explanation was clear and friendly.'})
            await self.process();search.assert_not_called()
        self.assertEqual(self.prompts,[])
        self.assertEqual(self.rows('SELECT rating,question,answer,comment,status FROM feedback_entries'),[('positive','Why are pine trees green?','Hello Andrew.','The explanation was clear and friendly.','completed')])
        self.assertNotIn('clear and friendly',str(self.rows('SELECT content FROM history')))
        self.assertIn('Feedback saved',self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'d'*32,'Body':'What is a sunrise?'});await self.process()
        self.assertEqual(len(self.prompts),1)

    async def test_notice_feedback_queue_duplicates_and_next_comment(self):
        self.cfg['sms_feedback_enabled']=True
        self.enable_search()
        await self.request({'Body':'search pine trees'})
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()):await self.process()
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Disliked “Searching...”'})
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Disliked “Searching...”'})
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'Liked “Unknown old answer”'})
        self.assertEqual(self.rows('SELECT rating,target_kind,status FROM feedback_entries'),[('negative','progress','pending'),('positive','answer','pending')])
        await self.process();await self.process()
        await self.request({'MessageSid':'SM'+'d'*32,'Body':'The notice took too long to arrive.'});await self.process()
        self.assertIn('Feedback saved',self.sent[-1]['body'])
        self.assertNotIn('What did you like',self.sent[-1]['body'])
        await self.process()
        self.assertIn('What did you like',self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'e'*32,'Body':'It made sense.'});await self.process()
        self.assertEqual(self.rows('SELECT status FROM feedback_entries'),[('completed',),('completed',)])

    async def test_feedback_commands_reactions_and_owner_boundaries(self):
        self.cfg['sms_feedback_enabled']=True
        await self.request({'Body':'Disliked “Old answer”'})
        await self.process();self.prompts.clear()
        for index,command in enumerate(['HELP','UPDATES'],1):
            await self.request({'MessageSid':'SM'+format(index,'032x'),'Body':command});await self.process()
        self.assertEqual(self.rows('SELECT status FROM feedback_entries'),[('pending',)])
        await self.request({'MessageSid':'MM'+'b'*32,'Body':'A photo','NumMedia':'1','MediaContentType0':'image/jpeg','MediaUrl0':'unused'})
        await self.process();self.assertIn('feedback as text',self.sent[-1]['body'])
        self.assertEqual(self.prompts,[])
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'/RESET'})
        self.assertEqual(self.rows('SELECT status FROM feedback_entries'),[('cancelled',)])
        await self.process();self.assertEqual(self.prompts,[])
        await self.request({'MessageSid':'SM'+'d'*32,'From':'+16165551234','Body':'Liked “Hello”'})
        await self.request({'MessageSid':'SM'+'e'*32,'Body':'Loved “Hello”'})
        self.assertFalse(await self.process())
        self.assertEqual(len(self.rows('SELECT * FROM feedback_entries')),1)

    async def test_feedback_pause_and_invalid_signature_never_log_or_prompt(self):
        self.cfg['sms_feedback_enabled']=True
        await self.request({'Body':'Liked “Hello”'},signed=False)
        self.cfg['sms_sending_enabled']=False
        await self.request({'Body':'Liked “Hello”'})
        self.assertEqual(self.rows('SELECT * FROM feedback_entries'),[])
        self.assertFalse(await self.process())

    async def test_feedback_quote_and_resume_preserve_original_model_context(self):
        self.cfg['sms_feedback_enabled']=True
        await self.request({'Body':'Why are pine trees green?'});await self.process()
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'Liked “Hello Andrew.”'});await self.process()
        self.assertIn('Hello Andrew.',self.sent[-1]['body'])
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'It was concise.'});await self.process()
        self.assertEqual(self.sent[-1]['body'],'Feedback saved. Thank you! 😄 Back to chatting.')
        await self.request({'MessageSid':'SM'+'d'*32,'Body':'How do their needles work?'});await self.process()
        prompt=str(self.prompts[-1])
        self.assertIn('Why are pine trees green?',prompt)
        self.assertNotIn('It was concise',prompt)
        self.assertNotIn('Feedback saved',prompt)

    async def test_suggestions_spaced_owner_only_and_same_inference(self):
        self.cfg['sms_suggested_questions_enabled']=True
        def post(*args,**kwargs):
            self.prompts.append(kwargs['json']['messages'])
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'Pine needles retain moisture. Next question: How do needles survive winter?'}}]})
        with patch('sms_gateway.requests.post',side_effect=post):
            for index in range(1,7):
                await self.request({'MessageSid':'SM'+format(index,'032x'),'Body':'Why are pine trees green?'})
                await self.process()
                self.assertNotIn('Next question:',self.sent[-1]['body'])
                if index in {3,6}:
                    await self.process()
                    self.assertIn('Next question:',self.sent[-1]['body'])
                else:
                    self.assertFalse(await self.process())
        self.assertEqual(len(self.prompts),6)
        self.assertIn('labeled "Next question:"',self.prompts[2][0]['content'])
        self.assertIn('Do not add suggested',self.prompts[3][0]['content'])
        self.assertEqual(self.rows('SELECT answer_count,last_suggested FROM owner_reply_state'),[(6,6)])

    async def test_structured_weather_uses_data_and_followup_preserves_place(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        answer='Allendale, Michigan: high 36°F, low 23°F; light snow.'
        hits=[{'title':'Structured weather','snippet':answer,'url':'https://api.open-meteo.com/v1/forecast?latitude=42.97&longitude=-85.95'}]
        with patch('sms_gateway.structured_weather',return_value=(answer,hits)) as weather,patch('sms_gateway.fetch_results') as search:
            await self.request({'Body':'What is the weather in Allendale, Michigan?'})
            await self.process()
            await self.request({'MessageSid':'SM'+'b'*32,'Body':"Oh - yeah let's do tomorrow"})
            await self.process()
        self.assertEqual(len(self.prompts),0)
        search.assert_not_called()
        self.assertIn('Allendale, Michigan',weather.call_args.args[0])
        self.assertIn('tomorrow',weather.call_args.args[0])
        self.assertIn('36°F',self.sent[-1]['body'])
        self.assertIn('Sources:',self.sent[-1]['body'])
        self.assertEqual(self.rows('SELECT count(*) FROM history'),[(4,)])

    async def test_weather_failure_is_honest_and_ambiguous_place_is_not_remembered(self):
        from sms_weather import WeatherUnavailable
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        with patch('sms_gateway.structured_weather',side_effect=WeatherUnavailable('Timeout')),patch('sms_gateway.fetch_results') as search:
            await self.request({'Body':'Weather in Allendale, Michigan?'})
            await self.process()
        self.assertIn('do not have verified temperatures',self.sent[-1]['body'])
        self.assertNotIn('Sources:',self.sent[-1]['body'])
        self.assertEqual(self.rows('SELECT * FROM history'),[])
        search.assert_not_called()
        with patch('sms_gateway.structured_weather',return_value=('Which Allendale did you mean?',[])):
            await self.request({'MessageSid':'SM'+'b'*32,'Body':'Weather in Allendale?'})
            await self.process()
        self.assertIn('Which Allendale',self.sent[-1]['body'])
        self.assertEqual(len(self.prompts),0)

    async def seed_followup(self, answer='Gmail is an email service.', followup='What are the main security tips for using Gmail?'):
        self.cfg['sms_suggested_questions_enabled'] = True
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO owner_reply_state VALUES (?,2,0)', (self.owner,))
        response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            'choices': [{'message': {'content': answer + ' Next question: ' + followup}}]})
        with patch('sms_gateway.requests.post', return_value=response):
            await self.request({'Body': 'What is Gmail?'})
            await self.process()

    async def test_sent_followup_is_same_turn_context_for_varied_replies(self):
        await self.seed_followup()
        self.assertNotIn('Next question:', str(self.rows('SELECT content FROM history')))
        await self.process()
        self.assertIn('Next question: What are the main security tips for using Gmail?',
                      self.rows("SELECT content FROM history WHERE role='assistant'")[0][0])
        self.assertEqual(len(self.rows('SELECT * FROM history')), 2)
        for index, body in enumerate(['Great question yeah answer that', 'Go for it',
                                     'Please explain, especially the sign-in part',
                                     'No thanks, what is a spreadsheet?'], 1):
            await self.request({'MessageSid': 'SM' + format(index, '032x'), 'Body': body})
            await self.process()
            self.assertEqual(self.prompts[-1][-1]['content'], body)
            self.assertIn('security tips for using Gmail?', self.prompts[-1][2]['content'])
            self.assertIn('Respect refusals, changes of subject', self.prompts[-1][0]['content'])
        self.assertEqual(self.rows('SELECT answer_count,last_suggested FROM owner_reply_state'), [(7,3)])

    async def test_failed_followup_never_enters_history(self):
        await self.seed_followup()
        with patch('sms_gateway.Client', side_effect=RuntimeError('Provider unavailable')):
            await self.process()
        self.assertEqual(self.rows("SELECT content FROM history WHERE role='assistant'"),
                         [('Gmail is an email service.',)])
        self.assertEqual(self.rows("SELECT state FROM inbox WHERE sid LIKE 'suggestion:%'"), [('failed',)])

    async def test_late_followup_attaches_only_to_original_answer(self):
        await self.seed_followup()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE inbox SET created=created+60 WHERE sid LIKE 'suggestion:%'")
        await self.request({'MessageSid': 'SM'+'b'*32, 'Body': 'What is a spreadsheet?'})
        await self.process()
        await self.process()
        answers=self.rows("SELECT content,inbound_sid FROM history WHERE role='assistant' ORDER BY id")
        self.assertIn('security tips for using Gmail?', answers[0][0])
        self.assertEqual(answers[0][1], 'SM'+'a'*32)
        self.assertNotIn('security tips for using Gmail?', answers[1][0])

    async def test_reset_cancels_unsent_followup_without_remembering_it(self):
        await self.seed_followup()
        await self.request({'MessageSid': 'SM'+'b'*32, 'Body': 'RESET'})
        await self.process()
        self.assertEqual(self.rows('SELECT * FROM history'), [])
        self.assertEqual(self.rows("SELECT state FROM inbox WHERE sid LIKE 'suggestion:%'"), [('cancelled',)])

    async def test_legacy_history_migration_preserves_existing_chat(self):
        path=self.tmp.name+'/legacy.sqlite3'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE history (id INTEGER PRIMARY KEY, sender TEXT, role TEXT, content TEXT, created REAL)')
            db.execute("INSERT INTO history VALUES (1,?,'assistant','Existing answer.',1)", (self.owner,))
        app=FastAPI()
        install_sms(app,self.controls,'http://model.test/v1/chat/completions','test-model',path,{self.owner},self.number)
        try:
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT content,inbound_sid FROM history').fetchall(), [('Existing answer.',None)])
        finally:
            for shutdown in app.router.on_shutdown:
                await shutdown()

    async def test_followup_history_survives_restart_and_reset_clears_it(self):
        await self.seed_followup()
        await self.process()
        for shutdown in self.app.router.on_shutdown:
            await shutdown()
        self.app = FastAPI()
        self.process = install_sms(self.app, self.controls, 'http://model.test/v1/chat/completions',
                                   'test-model', self.path, {self.owner}, self.number)
        await self.request({'MessageSid': 'SM'+'b'*32, 'Body': 'Tell me more about that'})
        await self.process()
        self.assertIn('security tips for using Gmail?', str(self.prompts[-1]))
        await self.request({'MessageSid': 'SM'+'c'*32, 'Body': 'RESET'})
        await self.process()
        self.assertEqual(self.rows('SELECT * FROM history'), [])
        await self.request({'MessageSid': 'SM'+'d'*32, 'Body': 'What is a spreadsheet?'})
        await self.process()
        self.assertNotIn('security tips for using Gmail?', str(self.prompts[-1]))

    async def test_casual_offer_is_remembered_but_system_notice_is_not(self):
        self.cfg['sms_suggested_questions_enabled'] = True
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO owner_reply_state VALUES (?,2,0)', (self.owner,))
        with patch('sms_gateway.requests.post', return_value=SimpleNamespace(
                raise_for_status=lambda: None, json=lambda: {'choices': [{'message': {
                    'content': 'Adhere means to stick. Would you like examples of adhesion?'}}]})):
            await self.request({'Body': 'What does adhere mean?'})
            await self.process()
        await self.process()
        await self.request({'MessageSid':'SM'+'b'*32, 'Body':'Sure, a few examples would help'})
        await self.process()
        self.assertIn('Would you like examples of adhesion?', str(self.prompts[-1]))
        self.assertNotIn('Responding...', str(self.prompts[-1]))

    async def test_search_suggestion_precedes_sources(self):
        self.enable_search();self.cfg['sms_suggested_questions_enabled']=True
        with sqlite3.connect(self.path) as db:db.execute('INSERT INTO owner_reply_state VALUES (?,2,0)',(self.owner,))
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()),patch('sms_gateway.requests.post',return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'A supported fact [1]. Next question: How does the new version differ?'}}]})):
            await self.request({'Body':'search latest Python release'});await self.process()
        reply=self.sent[-1]['body']
        self.assertNotIn('Next question:',reply)
        self.assertTrue(await self.process())
        self.assertIn('Next question:',self.sent[-1]['body'])
        self.assertNotIn('Sources:',self.sent[-1]['body'])
        self.assertTrue(reply.endswith(self.search_hits()[-1]['url']))
        self.assertLessEqual(sms_length(reply),OWNER_REPLY_LIMIT)

    async def test_owner_emoji_guarantee_notices_feedback_and_digest_exclusion(self):
        self.cfg['sms_owner_emojis_required']=True
        await self.request({'Body':'Hello'})
        self.assertIn('Responding... 💭',self.response_body)
        await self.process();self.assertEqual(self.sent[-1]['body'],'Hello Andrew. 🙂')
        self.enable_search()
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()):
            await self.request({'MessageSid':'SM'+'b'*32,'Body':'search latest version'})
            self.assertIn('Searching... 🔎',self.response_body)
            await self.process()
        reply=self.sent[-1]['body'];self.assertIn('🙂',reply.split('Sources:')[0])
        self.assertTrue(reply.endswith(self.search_hits()[-1]['url']))
        self.cfg['sms_updates_enabled']=True
        import time
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO subscriptions VALUES (?,1,0,NULL,NULL,NULL)',(self.owner,))
            db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)',('digest:test',self.owner,self.number,'',time.time(),'pending','Website update. Visit the site.',None,None,None))
        await self.process();self.assertEqual(self.sent[-1]['body'],'Website update. Visit the site.')

    async def test_digest_status_pretext_sends_first_with_digest_formatting(self):
        # The status row enqueue() queues ahead of the digest must send
        # first and format exactly like a digest row: plain for the
        # owner (and exempt from the emoji guarantee), one prefix and
        # one STOP footer for a non-owner subscriber.
        self.cfg['sms_updates_enabled']=True
        self.cfg['sms_owner_emojis_required']=True
        import time
        status = 'Status alert: Model training in progress. The website chatbot and text line are busy (expected back around Thursday at 9:01 PM Eastern).'
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO subscriptions VALUES (?,1,0,NULL,NULL,NULL)',(self.owner,))
            db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)',('digest:status:owner',self.owner,self.number,'',time.time(),'pending',status,None,None,None))
            db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)',('digest:owner',self.owner,self.number,'',time.time(),'pending','Website update. Visit the site.',None,None,None))
        await self.process();self.assertEqual(self.sent[-1]['body'],status)
        await self.process();self.assertEqual(self.sent[-1]['body'],'Website update. Visit the site.')
        subscriber = '+16165551234'
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO subscriptions VALUES (?,1,0,NULL,NULL,NULL)',(subscriber,))
            db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)',('digest:status:sub',subscriber,self.number,'',time.time(),'pending',status,None,None,None))
            db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?,?,?,?,?)',('digest:sub',subscriber,self.number,'',time.time(),'pending','Website update. Visit the site.',None,None,None))
        await self.process()
        self.assertEqual(self.sent[-1]['body'],AI_PREFIX + status + ' ' + STOP_FOOTER)
        await self.process()
        self.assertEqual(self.sent[-1]['body'],AI_PREFIX + 'Website update. Visit the site.' + ' ' + STOP_FOOTER)

    async def test_owner_emoji_varies_between_consecutive_replies(self):
        self.cfg['sms_owner_emojis_required']=True
        grinning = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'choices': [{'message': {'content': 'An answer 😀'}}]})
        with patch('sms_gateway.requests.post', return_value=grinning):
            await self.request({'Body':'First question'})
            await self.process()
            first = self.sent[-1]['body']
            await self.request({'MessageSid':'SM'+'b'*32,'Body':'Second question'})
            await self.process()
            second = self.sent[-1]['body']
        self.assertIn('😀', first)
        self.assertNotIn('😀', second)
        state = self.rows('SELECT last_emoji FROM owner_emoji_state')
        self.assertEqual(len(state), 1)
        self.assertNotEqual(state[0][0], '😀')
        self.assertIn(state[0][0], second)

    async def test_negative_feedback_is_short_with_real_blank_line(self):
        self.cfg['sms_feedback_enabled']=True;self.cfg['sms_owner_emojis_required']=True
        await self.request({'Body':'Disliked “'+('A long explanation. '*20)+'”'});await self.process()
        reply=self.sent[-1]['body']
        self.assertNotIn('A long explanation',reply)
        self.assertIn('👎 About that reply\n\nWhat should improve?',reply)
        self.assertLess(len(reply),260)

    async def test_realization_acknowledgement_short_but_questions_still_answered(self):
        self.cfg['sms_owner_emojis_required']=True
        with sqlite3.connect(self.path) as db:
            import time
            db.execute('INSERT INTO history(sender,role,content,created) VALUES (?,?,?,?)',(self.owner,'assistant','Adhesion makes water stick to glass.',time.time()))
        await self.request({'Body':'OH adhesion'});await self.process()
        self.assertEqual(self.prompts,[]);self.assertEqual(self.sent[-1]['body'],'Right 🙂')
        await self.request({'MessageSid':'SM'+'b'*32,'Body':"Yeah so what's adhesion again?"});await self.process()
        self.assertEqual(len(self.prompts),1)

    async def test_explicit_search_suffix_and_separate_casual_offer(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        self.cfg['sms_suggested_questions_enabled']=True;self.cfg['sms_owner_emojis_required']=True
        with sqlite3.connect(self.path) as db:db.execute('INSERT INTO owner_reply_state VALUES (?,2,0)',(self.owner,))
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()) as search,patch('sms_gateway.requests.post',return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'Adhere means to stick. If you need examples of adhesion, feel free to ask!'}}]})):
            await self.request({'Body':"What's an adhere? Search that"});await self.process()
        search.assert_called_once_with("What's an adhere?",self.cfg['sms_web_search_url'])
        self.assertNotIn('feel free',self.sent[-1]['body'])
        self.assertIn('Sources:',self.sent[-1]['body'])
        await self.process();self.assertIn('If you need examples',self.sent[-1]['body'])
        self.assertIn('🙂',self.sent[-1]['body'])
        self.assertNotIn('Sources:',self.sent[-1]['body'])
        self.assertEqual(len(self.prompts),0)

    async def test_rest_notice_precedes_model_and_answer_and_receipt_wait(self):
        self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0.4)
        await self.request({'Body':'What is atmospheric scattering?'})
        self.assertNotIn('<Message',self.response_body)
        async def delivered():
            await asyncio.sleep(0.05)
            self.assertEqual(len(self.sent),1)
            await self.request({'MessageSid':'SM'+'f'*32,'MessageStatus':'delivered'},path='/sms/status',query='notice=SM'+'a'*32)
        await asyncio.gather(self.process(),delivered())
        self.assertEqual(self.sent[0]['body'],'Responding...')
        self.assertIn('?notice=',self.sent[0]['status_callback'])
        self.assertEqual(self.sent[1]['body'],'Hello Andrew.')
        self.assertNotIn('?notice=',self.sent[1]['status_callback'])
        # Older queued/sent callbacks must not downgrade delivered receipts.
        await self.request({'MessageSid':'SM'+'f'*32,'MessageStatus':'queued'},path='/sms/status',query='notice=SM'+'a'*32)
        self.assertEqual(self.rows('SELECT delivery FROM progress_notices'),[('delivered',)])

    async def test_research_followup_search_stays_anchored_and_reset_clears_it(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        def post(*args,**kwargs):
            self.prompts.append(kwargs['json']['messages'])
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'The excerpts discuss atmospheric scattering and reflection, but do not establish the requested appearance.'}}]})
        hits=self.search_hits()
        for hit in hits:hit['snippet']='Atmospheric scattering and reflection are relevant terms in these excerpts.'
        with patch('sms_gateway.fetch_results',return_value=hits) as search,patch('sms_gateway.requests.post',side_effect=post):
            await self.request({'Body':"search: What color is Venus' sky at night?"});await self.process()
            await self.request({'MessageSid':'SM'+'b'*32,'Body':'So what is atmospheric scattering? Where does reflection come into the equation?'})
            self.assertIn('Searching...',self.response_body)
            await self.process()
            query=search.call_args.args[0]
            self.assertIn("Venus' sky at night",query)
            self.assertIn('reflection',query)
            self.assertEqual(len(self.prompts[-1]),2)
            self.assertEqual(self.rows('SELECT anchor FROM research_context'),[("What color is Venus' sky at night?",)])
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'RESET'})
        self.assertEqual(self.rows('SELECT * FROM research_context'),[])
        await self.process()

    async def test_fact_challenge_routes_to_evidence_without_model_initiating_search(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        await self.request({'Body':'Why do leaves change color?'});await self.process()
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()) as search:
            await self.request({'MessageSid':'SM'+'b'*32,'Body':'Are you sure that is right?'})
            self.assertIn('Searching...',self.response_body);await self.process()
        self.assertIn('leaves',search.call_args.args[0])
        self.assertEqual(self.rows("SELECT reason FROM search_routes WHERE inbound_sid='SM"+'b'*32+"'"),[('fact_check',)])

    async def test_emoji_separated_offer_cannot_leak_into_answer(self):
        self.cfg['sms_suggested_questions_enabled']=True
        with sqlite3.connect(self.path) as db:db.execute('INSERT INTO owner_reply_state VALUES (?,2,0)',(self.owner,))
        answer='A complete explanation. 🌤️ If you want to know more about this phenomenon, let me know!'
        with patch('sms_gateway.requests.post',return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':answer}}]})):
            await self.request({'Body':'Why is the sky blue?'});await self.process()
        self.assertNotIn('If you want',self.sent[-1]['body'])
        self.assertIn('🌤️',self.sent[-1]['body'])
        await self.process();self.assertIn('If you want',self.sent[-1]['body'])

    async def test_background_notice_worker_handles_new_message_while_model_busy(self):
        import threading
        self.cfg.update(sms_progress_rest_enabled=True,sms_progress_wait_seconds=0)
        entered=threading.Event();release=threading.Event()
        def slow_post(*args,**kwargs):
            entered.set();release.wait(3)
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{'choices':[{'message':{'content':'A complete answer.'}}]})
        with patch('sms_gateway.requests.post',side_effect=slow_post):
            for fn in self.app.router.on_startup:await fn()
            try:
                await self.request({'Body':'Explain the first topic.'})
                for _ in range(100):
                    if entered.is_set():break
                    await asyncio.sleep(0.01)
                self.assertTrue(entered.is_set())
                await self.request({'MessageSid':'SM'+'b'*32,'Body':'Explain a second topic.'})
                for _ in range(100):
                    if len(self.sent)>=2:break
                    await asyncio.sleep(0.01)
                self.assertEqual([m['body'] for m in self.sent],['Responding...','Responding...'])
            finally:
                release.set()
                for fn in self.app.router.on_shutdown:await fn()
                # asyncTearDown normally closes the DB; already closed here.
                self.app.router.on_shutdown.clear()

    async def test_off_topic_research_snippets_do_not_go_to_the_model(self):
        self.enable_search();self.cfg['sms_dynamic_search_enabled']=True
        from sms_research import ResearchContext
        import time
        with sqlite3.connect(self.path) as db:ResearchContext(db).save(self.owner,'An earlier research topic','An earlier answer',[],time.time())
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()):
            await self.request({'Body':'So how do atmospheric scattering and reflection work?'})
            await self.process()
        self.assertEqual(self.prompts,[])
        self.assertIn("don't explain this follow-up",self.sent[-1]['body'])
        self.assertIn('Sources:',self.sent[-1]['body'])

    async def test_subscriber_search_attempt_never_searches_or_calls_model(self):
        self.enable_search();stranger='+16165551234'
        with patch('sms_gateway.fetch_results') as search:
            await self.request({'From':stranger,'Body':'UPDATES'});await self.process()
            await self.request({'MessageSid':'SM'+'b'*32,'From':stranger,'Body':'search: current news'});await self.process()
            search.assert_not_called()
        self.assertEqual(self.prompts,[])
        self.assertEqual(self.sent[-1]['body'],AI_PREFIX+DENIED+' '+STOP_FOOTER)

    async def test_normal_owner_chat_and_commands_do_not_search(self):
        self.enable_search()
        with patch('sms_gateway.fetch_results') as search:
            await self.request({'Body':'What is Python?'});await self.process()
            await self.request({'MessageSid':'SM'+'b'*32,'Body':'/RESET'});await self.process()
            await self.request({'MessageSid':'SM'+'c'*32,'Body':'HELP'});await self.process()
            search.assert_not_called()
        self.assertEqual(len(self.prompts),1)
        self.assertIn('search:',self.sent[-1]['body'])

    async def test_search_disabled_empty_long_and_failures_are_explicit(self):
        with patch('sms_gateway.fetch_results') as search:
            await self.request({'Body':'search: release'});await self.process()
            self.assertIn('disabled',self.sent[-1]['body']);search.assert_not_called()
        self.enable_search()
        for index,body in enumerate(['search:','search: '+'x'*301],1):
            with patch('sms_gateway.fetch_results') as search:
                await self.request({'MessageSid':'SM'+format(index,'032x'),'Body':body});await self.process();search.assert_not_called()
        with patch('sms_gateway.fetch_results',return_value=[]):
            await self.request({'MessageSid':'SM'+'d'*32,'Body':'search: no matching results'});await self.process()
            self.assertIn("couldn't find useful",self.sent[-1]['body'])
        with patch('sms_gateway.fetch_results',side_effect=SearchUnavailable('timeout')):
            await self.request({'MessageSid':'SM'+'e'*32,'Body':'search: current news'});await self.process()
            self.assertIn("haven't checked current sources",self.sent[-1]['body'])
        self.assertEqual(self.prompts,[])

    async def test_search_skips_cached_image_and_rejects_search_attachment(self):
        self.enable_search();self.enable_mms()
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO sms_media VALUES (?,?,?, ?,strftime('%s','now'),?)",('MM'+'f'*32,self.owner,'unused','image/jpeg','private-cached-picture'))
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()), patch('sms_gateway.image_data_uri') as image:
            await self.request({'Body':'search: latest release'});await self.process();image.assert_not_called()
        self.assertTrue(all(isinstance(message['content'],str) for message in self.prompts[-1]))
        with patch('sms_gateway.fetch_results') as search, patch('sms_gateway.download_image') as image:
            await self.request({'MessageSid':'MM'+'b'*32,'Body':'search: latest release','NumMedia':'1','MediaContentType0':'image/jpeg','MediaUrl0':'unused'});await self.process()
            search.assert_not_called();image.assert_not_called()
        self.assertIn('separate text',self.sent[-1]['body'])

    async def test_search_summary_failure_keeps_verified_links_without_guessing(self):
        self.enable_search()
        with patch('sms_gateway.fetch_results',return_value=self.search_hits()), patch('sms_gateway.requests.post',side_effect=RuntimeError('offline')):
            await self.request({'Body':'search: latest release'});await self.process()
        self.assertIn("couldn't summarize",self.sent[-1]['body'])
        self.assertIn('https://example.com/release',self.sent[-1]['body'])
        self.assertEqual(self.rows('SELECT * FROM history'),[])

    def enable_mms(self):
        self.cfg.update(mms_enabled=True,mms_model='portfolio-vision',mms_model_url='http://vision.test/v1/chat/completions')

    async def test_mms_owner_image_followup_and_reset(self):
        from PIL import Image
        self.enable_mms()
        root=Path(self.tmp.name)/'sms-media';root.mkdir()
        path=root/('MM'+'a'*32+'.jpg');Image.new('RGB',(16,16),'red').save(path)
        fields={'MessageSid':'MM'+'a'*32,'NumMedia':'1','MediaContentType0':'image/jpeg','MediaUrl0':'https://api.twilio.com/example','Body':'What color is this?'}
        with patch('sms_gateway.download_image',return_value=str(path)) as fetch:
            self.assertEqual(await self.request(fields),200)
            await self.process()
            fetch.assert_called_once()
            self.assertEqual(await self.request(fields),200)
            self.assertFalse(await self.process())
        self.assertEqual(self.prompts[-1][-1]['content'][1]['text'],'What color is this?')
        self.assertTrue(self.prompts[-1][-1]['content'][0]['image_url']['url'].startswith('data:image/jpeg;base64,'))
        await self.request({'MessageSid':'SM'+'b'*32,'Body':'What shape is it?'})
        await self.process()
        self.assertIsInstance(self.prompts[-1][-1]['content'],list)
        self.assertEqual(self.sent[-1]['body'],'Hello Andrew.')
        before=len(self.prompts)
        await self.request({'MessageSid':'SM'+'c'*32,'Body':'/RESET'})
        await self.process()
        self.assertEqual(len(self.prompts),before)
        self.assertFalse(path.exists())
        self.assertEqual(self.rows('SELECT * FROM sms_media'),[])
        self.assertEqual(self.rows('SELECT * FROM history'),[])
        await self.request({'MessageSid':'SM'+'d'*32,'Body':'Hello again'})
        await self.process()
        self.assertIsInstance(self.prompts[-1][-1]['content'],str)

    async def test_mms_subscriber_never_downloads_or_uses_vision(self):
        self.enable_mms()
        stranger='+16165551234'
        with patch('sms_gateway.download_image') as fetch:
            await self.request({'From':stranger,'Body':'UPDATES'})
            await self.process()
            await self.request({'MessageSid':'MM'+'b'*32,'From':stranger,'NumMedia':'1','MediaContentType0':'image/jpeg','MediaUrl0':'https://example.test/private','Body':'Analyze this'})
            await self.process()
            fetch.assert_not_called()
        self.assertEqual(self.prompts,[])
        self.assertEqual(self.rows('SELECT * FROM sms_media'),[])
        self.assertEqual(self.sent[-1]['body'],AI_PREFIX+DENIED+' '+STOP_FOOTER)

    async def test_mms_bad_attachments_and_download_failure(self):
        self.enable_mms()
        for i, fields in enumerate([{'NumMedia':'2'}, {'NumMedia':'1','MediaContentType0':'application/pdf'}]):
            await self.request({'MessageSid':'SM'+format(i,'032x'),**fields})
            await self.process()
        self.assertEqual(self.prompts,[])
        self.assertEqual(self.rows('SELECT * FROM sms_media'),[])
        with patch('sms_gateway.download_image',side_effect=ValueError('bad image')):
            await self.request({'MessageSid':'SM'+'f'*32,'NumMedia':'1','MediaContentType0':'image/jpeg','MediaUrl0':'bad'})
            await self.process()
        self.assertIn('could not analyze that picture',self.sent[-1]['body'])
        self.assertEqual(self.prompts,[])
        self.assertEqual(await self.request({'MessageSid':'SM'+'e'*32,'NumMedia':'bad'}),400)

    async def test_mms_identifiers_still_require_signature_and_valid_envelope(self):
        self.enable_mms()
        self.assertEqual(await self.request({'MessageSid':'MM'+'a'*32},signed=False),403)
        self.assertEqual(await self.request({'MessageSid':'ME'+'a'*32}),400)
        self.assertEqual(await self.request({'MessageSid':'MM'+'z'*32}),400)
        self.assertEqual(await self.request({'MessageSid':'MM'+'a'*31}),400)
        self.assertEqual(self.rows('SELECT * FROM inbox'),[])

    async def test_model_failure_and_send_failure(self):
        with patch('sms_gateway.requests.post', side_effect=RuntimeError('offline')):
            await self.request()
            await self.process()
        self.assertIn('unavailable', self.sent[0]['body'])
        with patch('sms_gateway.Client', side_effect=RuntimeError('offline')):
            await self.request({'MessageSid':'SM'+'b'*32})
            await self.process()
        self.assertEqual(self.rows("SELECT state FROM inbox ORDER BY created"), [('sent',), ('failed',)])
        self.assertFalse(await self.process())

    async def test_public_subscription_does_not_grant_ai_access(self):
        stranger = '+16165551234'
        await self.request({'MessageSid':'SM'+'e'*32, 'From':stranger, 'Body':'Private AI question'})
        await self.process()
        self.assertEqual(self.sent[-1]['body'], DENIED)
        await self.request({'From':stranger, 'Body':'UPDATES'})
        await self.process()
        self.assertIn('Subscribed', self.sent[-1]['body'])
        self.assertEqual(self.rows('SELECT active FROM subscriptions'), [(1,)])
        # Opt-out bypasses the denial/rate limit so it always takes effect.
        await self.request({'MessageSid':'SM'+'b'*32, 'From':stranger, 'Body':'STOP'})
        self.assertEqual(self.rows('SELECT active FROM subscriptions'), [(0,)])
        self.assertFalse(await self.process())
        self.assertEqual(self.prompts, [])


class DigestStatusComposeTests(unittest.TestCase):
    def test_online_means_no_alert_even_with_training_eta(self):
        self.assertIsNone(compose_digest_status(True, None))
        self.assertIsNone(compose_digest_status(True, 'Thursday at 9:01 PM Eastern'))

    def test_training_alert_carries_resume_estimate(self):
        text = compose_digest_status(False, 'Thursday at 9:01 PM Eastern')
        self.assertEqual(text, 'Status alert: Model training in progress. The website chatbot and text line are busy (expected back around Thursday at 9:01 PM Eastern).')
        text.encode('ascii')  # GSM-7 safe for every recipient

    def test_backend_down_without_training_is_bionic_alert(self):
        text = compose_digest_status(False, None)
        self.assertEqual(text, 'Status alert: Bionic is unavailable. The website chatbot and text line are down.')
        text.encode('ascii')


if __name__ == '__main__': unittest.main(verbosity=2)
