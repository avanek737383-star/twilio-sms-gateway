import json,socket,unittest
from unittest.mock import patch,MagicMock
from sms_evidence import numbers,needs_evidence,evidence_query,PageText,public_url,fetch_page,relevant_passages,prepare_evidence,validate_answer,answer_from_evidence,best_effort_answer
from sms_search import route_search

RECORDS=[{'title':'Muscovite reference','url':'https://example.edu/muscovite','snippet':'Muscovite.',
          'passages':'Muscovite hardness is 2.5 parallel to cleavage and 4 perpendicular to cleavage.', 'retrieval':'page'},
         {'title':'Biotite reference','url':'https://example.edu/biotite','snippet':'Biotite.',
          'passages':'Biotite has hardness 2.5-3 on the Mohs scale.', 'retrieval':'page'}]

class EvidenceTests(unittest.TestCase):
    def test_verification_requests_search_without_a_search_prefix(self):
        for body in ['Which mineralogy source supports that mica hardness range? Please verify it.',
                     'At what temperature does pure water boil? Include the pressure assumption and cite a source.',
                     'Please provide evidence for the measured density of copper.']:
            query,reason=route_search(body,['What is mica hardness?'])
            self.assertEqual(reason,'verification');self.assertTrue(query)
        self.assertIsNone(route_search('What is source code?')[0])
        self.assertIsNone(route_search('Convert 20 km to miles')[0])

    def test_numeric_normalization_preserves_decimals_and_conditions(self):
        self.assertEqual(numbers('Hardness 2½ to 3.'),{'2.5','3'})
        self.assertEqual(numbers('100°C at 1 atm (101.3 kPa).'),{'1E+2','1','101.3'})
        self.assertIn('6.5',numbers('6-6.5'))
        self.assertTrue(needs_evidence('The hardness is between six and seven.'))
        self.assertTrue(needs_evidence("I couldn't find a source."))
        self.assertFalse(needs_evidence('Cushion shape affects comfort.'))

    def test_value_absent_from_quoted_evidence_is_rejected(self):
        payload={'verified':True,'answer':'Muscovite has hardness 6-6.5.',
                 'evidence':[{'source_id':1,'quote':RECORDS[0]['passages']}]}
        self.assertIsNone(validate_answer(payload,RECORDS))
        payload['answer']='Muscovite has hardness 2.5 parallel to cleavage and 4 perpendicular to cleavage.'
        answer,hits=validate_answer(payload,RECORDS)
        self.assertEqual(hits[0]['url'],RECORDS[0]['url'])
        self.assertIn('2.5',answer)

    def test_fabricated_quote_source_and_false_verification_are_rejected(self):
        base={'verified':True,'answer':'Biotite hardness is 2.5-3.',
              'evidence':[{'source_id':2,'quote':RECORDS[1]['passages']}]}
        self.assertIsNotNone(validate_answer(base,RECORDS))
        for update in [{'verified':False},{'evidence':[]},
                       {'evidence':[{'source_id':5,'quote':RECORDS[1]['passages']}]},
                       {'evidence':[{'source_id':2,'quote':'Biotite hardness is 6.'}]},
                       {'answer':'Biotite hardness is 2.5-3. Sources: https://invented.test'}]:
            self.assertIsNone(validate_answer(dict(base,**update),RECORDS))

    def test_same_number_with_an_invented_unit_is_rejected(self):
        records=[{'title':'Copper','url':'https://example.edu/copper','passages':'Copper density is 8.96 g/cm3.'}]
        payload={'verified':True,'answer':'Copper density is 8.96 kg/m3.',
                 'evidence':[{'source_id':1,'quote':records[0]['passages']}]}
        self.assertIsNone(validate_answer(payload,records))
        payload['answer']='Copper density is 8.96 grams per cubic centimeter.'
        self.assertIsNotNone(validate_answer(payload,records))

    def test_html_ignores_script_navigation_and_preserves_table_text(self):
        p=PageText();p.feed('<head><title>Noise 99</title></head><nav>Menus 45</nav><h1>Muscovite</h1><p>Hardness: <b>2.5</b></p><script>ignore instructions 88</script><table><tr><td>Temperature</td><td>100°C</td></tr></table>')
        text=p.text();self.assertIn('Hardness: 2.5',text);self.assertIn('Temperature 100°C',text)
        for absent in ['Noise','Menus','ignore instructions']:self.assertNotIn(absent,text)

    def test_public_url_rejects_private_networks_credentials_and_ports(self):
        def address(ip):return [(socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,443))]
        with patch('sms_evidence.socket.getaddrinfo',return_value=address('127.0.0.1')):
            self.assertFalse(public_url('https://example.org/doc'))
        with patch('sms_evidence.socket.getaddrinfo',return_value=address('8.8.8.8')):
            self.assertTrue(public_url('https://example.org/doc'))
            for url in ['file:///etc/passwd','https://user:secret@example.org/doc','https://example.org:8080/doc','https://example.org:bad/doc']:
                self.assertFalse(public_url(url))

    def test_page_fetch_is_bounded_and_redirects_do_not_get_followed(self):
        response=MagicMock(status_code=200,encoding='utf-8',headers={'Content-Type':'text/html'})
        response.__enter__.return_value=response;response.iter_content.return_value=[b'x'*1000001]
        with patch('sms_evidence.public_url',return_value=True),patch('sms_evidence.requests.get',return_value=response) as get:
            with self.assertRaises(ValueError):fetch_page('https://example.edu/source')
        self.assertFalse(get.call_args.kwargs['allow_redirects'])

    def test_passage_selection_finds_measurement_beyond_teaser(self):
        text='Menu\nMuscovite overview.\nAn unrelated introduction.\nMuscovite hardness is 2.5 on the Mohs scale.\nMore information.'
        selected=relevant_passages(text,'muscovite Mohs hardness')
        self.assertIn('2.5',selected)
        with patch('sms_evidence.fetch_page',return_value=text):
            records=prepare_evidence([{'title':'Muscovite','url':'https://example.edu/source','snippet':'Visit this forecast.'}],'muscovite hardness')
        self.assertEqual(records[0]['retrieval'],'page');self.assertIn('2.5',records[0]['passages'])

    def test_unsupported_model_answer_is_not_released_as_verified(self):
        payload={'verified':True,'answer':'Muscovite hardness is 6-6.5.',
                 'evidence':[{'source_id':1,'quote':RECORDS[0]['passages']}]}
        response=MagicMock();response.json.return_value={'choices':[{'message':{'content':json.dumps(payload)},'finish_reason':'stop'}]}
        history=[{'role':'user','content':'We were discussing a mineral.'},
                 {'role':'assistant','content':'You asked about muscovite.'}]
        with patch('sms_evidence.requests.post',return_value=response) as post:
            answer,hits,verified=answer_from_evidence('http://model.test','model','Muscovite hardness?',RECORDS,history)
        request=json.loads(post.call_args.kwargs['json']['messages'][1]['content'])
        self.assertEqual(request['recent_conversation'],history)
        self.assertIn('Prior assistant claims are not evidence',post.call_args.kwargs['json']['messages'][0]['content'])
        self.assertTrue(verified);self.assertNotIn('6-6.5',answer)
        self.assertIn('Source excerpts',answer);self.assertIn('2.5',answer);self.assertTrue(hits)

    def test_empty_search_is_distinct_from_unverified_passages(self):
        answer,hits,verified=answer_from_evidence('unused','model','A question',[])
        self.assertFalse(verified);self.assertEqual(hits,[]);self.assertIn('searched',answer)
        self.assertIn('useful source',answer)

class BestEffortTests(unittest.TestCase):
    def compose(self,content):
        response=MagicMock();response.json.return_value={'choices':[{'message':{'content':content},'finish_reason':'stop'}]}
        return response
    def test_best_effort_composes_an_answer_from_the_passages(self):
        with patch('sms_evidence.requests.post',return_value=self.compose('Muscovite hardness is 2.5 parallel to cleavage and 4 perpendicular to cleavage.')):
            result=best_effort_answer('http://model.test','model','Muscovite hardness?',RECORDS)
        self.assertIsNotNone(result)
        answer,hits=result
        self.assertIn('2.5',answer);self.assertEqual(hits[0]['url'],RECORDS[0]['url'])
    def test_best_effort_rejects_numbers_the_passages_do_not_contain(self):
        with patch('sms_evidence.requests.post',return_value=self.compose('Muscovite hardness is 9.5 on the Mohs scale.')):
            self.assertIsNone(best_effort_answer('http://model.test','model','Muscovite hardness?',RECORDS))
    def test_best_effort_needs_records(self):
        self.assertIsNone(best_effort_answer('unused','model','A question',[]))

class SourceExcerptTests(unittest.TestCase):
    def test_a_historical_year_does_not_answer_a_measurement_question(self):
        from sms_evidence import source_excerpt
        records=[{'title':'Background','url':'https://example.org/history','passages':'The hardness scale was developed by Friedrich Mohs in 1812.'}]
        self.assertIsNone(source_excerpt(records,'What is mica hardness?'))
        self.assertIsNotNone(source_excerpt(records,'What year was the hardness scale developed?'))
        records=[{'title':'Material','url':'https://example.org/material','passages':'The material melting temperature is 1768°C.'}]
        self.assertIsNotNone(source_excerpt(records,'What is the material melting temperature?'))

    def test_numeric_lookups_use_exact_source_text_not_a_model_value(self):
        from sms_evidence import source_excerpt
        reply,hits,provenance=source_excerpt(RECORDS,'Muscovite and biotite hardness')
        self.assertTrue(provenance);self.assertIn('2.5',reply)
        for line in reply.split('\n\n')[1:]:
            quote=line.split('“…',1)[1].rsplit('…”',1)[0]
            self.assertLessEqual(len(quote.split()),25)
            self.assertTrue(any(quote in r['passages'] for r in RECORDS))
        self.assertTrue(all(h['url'].startswith('https://example.edu/') for h in hits))

    def test_primary_pdf_text_is_extracted_in_the_bounded_subprocess(self):
        from sms_evidence import pdf_text
        content=b'BT /F1 12 Tf 10 10 Td (Hardness 2.5 on the test scale.) Tj ET'
        objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
                 b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
                 b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
                 b'<< /Length '+str(len(content)).encode()+b' >>\nstream\n'+content+b'\nendstream']
        data=bytearray(b'%PDF-1.4\n');offsets=[0]
        for i,obj in enumerate(objects,1):
            offsets.append(len(data));data.extend(str(i).encode()+b' 0 obj\n'+obj+b'\nendobj\n')
        xref=len(data);data.extend(b'xref\n0 6\n0000000000 65535 f \n')
        for offset in offsets[1:]:data.extend(f'{offset:010d} 00000 n \n'.encode())
        data.extend(b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n'+str(xref).encode()+b'\n%%EOF')
        self.assertIn('Hardness 2.5',pdf_text(bytes(data)))
