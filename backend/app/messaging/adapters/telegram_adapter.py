import os
import re
from html import escape
from ..base import http

def send(c,msg,d):
    token=os.getenv('TG_BOT_TOKEN')
    if not token:return 'UNCONFIGURED',None
    body = msg['body'].strip()
    if any(label == "Записаться на приём" for label, _ in msg['buttons']):
        cleaned = re.sub(r"(?:^|\n)Записаться онлайн: https?://\S+[ \t]*$", "", body).strip()
        body = cleaned or "Выберите удобное время по кнопке ниже."
    title = '<b>Уведомление клиники «Ильфа»</b>'
    payload = {
        'chat_id': c['id_telegram'],
        'text': f"{title}\n\n{escape(body, quote=False)}",
        'parse_mode': 'HTML',
        'link_preview_options': {'is_disabled': True},
    }
    if msg['buttons']:
        payload['reply_markup'] = {
            'inline_keyboard': [[{'text': label, 'url': url}] for label, url in msg['buttons']]
        }
    data = http(f'https://api.telegram.org/bot{token}/sendMessage', payload, {})
    return 'SENT',str(c['id_telegram'])+':'+str(data['result']['message_id'])
