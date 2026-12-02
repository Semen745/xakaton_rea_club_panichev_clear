import os
from ..base import http

def send(c,msg,d):
    token=os.getenv('TG_BOT_TOKEN')
    if not token:return 'UNCONFIGURED',None
    payload = dict(chat_id=c['id_telegram'], text=msg['body'])
    if msg['buttons']:
        payload['reply_markup'] = {
            'inline_keyboard': [[{'text': label, 'url': url}] for label, url in msg['buttons']]
        }
    data = http(f'https://api.telegram.org/bot{token}/sendMessage', payload, {})
    return 'SENT',str(c['id_telegram'])+':'+str(data['result']['message_id'])
