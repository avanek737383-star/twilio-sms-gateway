import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from sms_media import download_image, image_data_uri, remove_image, MAX_BYTES


class Reply:
    status_code=200
    headers={}
    def __init__(self,body=b'',headers=None,status=200):
        self.body=body;self.headers=headers or {};self.status_code=status
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def raise_for_status(self):pass
    def iter_content(self,size):yield self.body


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'sms-media'
        self.account='AC'+'1'*32;self.sid='MM'+'a'*32
        self.url=f'https://api.twilio.com/2010-04-01/Accounts/{self.account}/Messages/{self.sid}/Media/ME'+ 'f'*32
    def tearDown(self):self.tmp.cleanup()
    def image(self):
        b=io.BytesIO();Image.new('RGB',(20,20),'red').save(b,format='PNG');return b.getvalue()
    def test_authenticated_download_private_file_and_redirect_credentials(self):
        redirect=Reply(headers={'Location':'https://mms.twiliocdn.com/content/image'},status=302)
        with patch('sms_media.requests.get',side_effect=[redirect,Reply(self.image())]) as get:
            path=download_image(self.url,self.account,'secret',self.sid,self.root)
        self.assertEqual(get.call_args_list[0].kwargs['auth'],(self.account,'secret'))
        self.assertIsNone(get.call_args_list[1].kwargs['auth'])
        self.assertEqual(os.stat(path).st_mode&0o777,0o600)
        self.assertTrue(image_data_uri(path,self.root).startswith('data:image/jpeg;base64,'))
        remove_image(path,self.root)
        self.assertFalse(Path(path).exists())

    def test_sms_and_mms_cache_paths_both_work_and_other_sids_do_not(self):
        for prefix in ['SM','MM']:
            sid=prefix+'a'*32
            url=self.url.replace(self.sid,sid)
            with patch('sms_media.requests.get',return_value=Reply(self.image())):
                path=download_image(url,self.account,'secret',sid,self.root)
            self.assertTrue(image_data_uri(path,self.root).startswith('data:image/jpeg;base64,'))
            remove_image(path,self.root)
            self.assertFalse(Path(path).exists())
        with patch('sms_media.requests.get') as get:
            with self.assertRaises(ValueError):download_image(self.url,self.account,'secret','../escape',self.root)
            get.assert_not_called()

    def test_iphone_mpo_jpeg_primary_frame_is_normalized(self):
        primary=Image.new('RGB',(40,30),'red')
        secondary=Image.new('RGB',(10,10),'blue')
        output=io.BytesIO()
        primary.save(output,format='MPO',save_all=True,append_images=[secondary])
        with Image.open(io.BytesIO(output.getvalue())) as source:
            self.assertEqual(source.format,'MPO')
            self.assertEqual(source.n_frames,2)
        with patch('sms_media.requests.get',return_value=Reply(output.getvalue())):
            path=download_image(self.url,self.account,'secret',self.sid,self.root)
        with Image.open(path) as normalized:
            self.assertEqual(normalized.format,'JPEG')
            self.assertEqual(normalized.size,(40,30))
            red,green,blue=normalized.getpixel((20,15))
            self.assertGreater(red,200)
            self.assertLess(blue,30)
        self.assertTrue(image_data_uri(path,self.root).startswith('data:image/jpeg;base64,'))
        remove_image(path,self.root)
        self.assertFalse(Path(path).exists())
    def test_ssrf_bad_redirects_size_and_invalid_image(self):
        with patch('sms_media.requests.get') as get:
            for url in ['http://127.0.0.1','https://example.com/picture',self.url.replace(self.account,'AC'+'2'*32)]:
                with self.assertRaises(ValueError):download_image(url,self.account,'secret',self.sid,self.root)
            get.assert_not_called()
        with patch('sms_media.requests.get',return_value=Reply(headers={'Location':'http://127.0.0.1:8000/private'},status=302)):
            with self.assertRaises(ValueError):download_image(self.url,self.account,'secret',self.sid,self.root)
        with patch('sms_media.requests.get',return_value=Reply(headers={'Content-Length':str(MAX_BYTES+1)})):
            with self.assertRaises(ValueError):download_image(self.url,self.account,'secret',self.sid,self.root)
        with patch('sms_media.requests.get',return_value=Reply(b'not an image')):
            with self.assertRaises(Exception):download_image(self.url,self.account,'secret',self.sid,self.root)
        with self.assertRaises(ValueError):image_data_uri('/etc/passwd',self.root)
