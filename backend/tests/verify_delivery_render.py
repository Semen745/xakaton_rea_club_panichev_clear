"""Provider formats and privacy checks. All network calls are replaced locally."""
from io import BytesIO
from unittest import TestCase,main
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import json,os,uuid
from backend.app.llm.generator import _call_openai_compatible_llm, format_reminder
from backend.app.messaging.renderer import append_clinic_cta
from backend.app.messaging.adapters import deliver,telegram_adapter,max_adapter

class Checks(TestCase):
    def test_message(self):
        d=dict(delivery_id=uuid.uuid4(),tracking_uuid=uuid.uuid4(),unsubscribe_token=uuid.uuid4(),is_dry_run=False)
        c=dict(id_telegram=654321,max_contact='987654',email='test@example.invalid',phone='+70000000001')
        clinic=dict(booking_url='https://example.invalid/book',telegram_channel_url='https://t.me/example')
        body='Напоминаем о визите.'
        text=format_reminder(body)
        with patch.dict(os.environ,{'LLM_BASE_URL':'http://localhost:1','LLM_ALLOW_EXTERNAL_OPENAI':'false','TG_BOT_TOKEN':'fake','MAX_BOT_TOKEN':'fake'}),patch('urllib.request.OpenerDirector.open',return_value=BytesIO(json.dumps({'choices':[{'message':{'content':body}}]}).encode())) as mock:
            result=_call_openai_compatible_llm('TEST','care_neutral',None,[])
            self.assertEqual(result,text)
            prompt=mock.call_args.args[0].data.decode()
            for secret in [*map(str,c.values()),str(d['tracking_uuid']),clinic['telegram_channel_url']]:
                self.assertNotIn(secret,prompt)
            msg=append_clinic_cta(text.replace('[ИМЯ]','Демо'),clinic,d)
            self.assertTrue(msg['plain'].endswith(clinic['booking_url']))
            self.assertEqual(msg['plain'].count(clinic['booking_url']), 1)
            self.assertIn(str(d['tracking_uuid']),msg['html'])
            self.assertIn(('Telegram-канал клиники', clinic['telegram_channel_url']),msg['buttons'])
            self.assertTrue(msg['sms'].endswith(clinic['booking_url']))
            with patch.object(telegram_adapter,'http',return_value={'result':{'message_id':1}}) as tg:
                self.assertEqual(deliver('telegram',c,msg,d)[0],'SENT')
                payload = tg.call_args.args[1]
                self.assertEqual(len(payload['reply_markup']['inline_keyboard']), 3)
                self.assertEqual(payload['parse_mode'], 'HTML')
                self.assertTrue(payload['text'].startswith('<b>'))
                self.assertNotIn('Записаться онлайн:', payload['text'])
            with patch.object(max_adapter,'http',return_value={'message':{'body':{'mid':'mock'}}}) as mx:
                self.assertEqual(deliver('max',c,msg,d)[0],'SENT')
                self.assertTrue(mx.call_args.args[1]['attachments'])
    def test_telegram_text_escaped_and_link_kept_without_button(self):
        message = {"body": "Вариант <А> & Б\nЗаписаться онлайн: https://example.invalid/book", "buttons": []}
        with patch.dict(os.environ, {"TG_BOT_TOKEN": "fake"}), patch.object(
            telegram_adapter, "http", return_value={"result": {"message_id": 1}}
        ) as transport:
            telegram_adapter.send({"id_telegram": 1}, message, {})
            payload = transport.call_args.args[1]
        self.assertIn("Вариант &lt;А&gt; &amp; Б", payload["text"])
        self.assertIn("https://example.invalid/book", payload["text"])
        self.assertNotIn("reply_markup", payload)

if __name__=='__main__':main()
