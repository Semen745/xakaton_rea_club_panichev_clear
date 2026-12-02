import os
from ..base import http

def send(c,msg,d):
    token=os.getenv('MAX_BOT_TOKEN')
    if not token:return 'SANDBOX_NO_TOKEN',None
    from urllib.parse import urlencode
    data=http('https://platform-api2.max.ru/messages?'+urlencode({'user_id':c['max_contact']}),
        dict(text=msg['body'],attachments=[{'type':'inline_keyboard','payload':{'buttons':[[{'type':'link','text':a,'url':b}] for a,b in msg['buttons']]}}]),{'Authorization':token})
    return 'SENT',str(data['message']['body']['mid'])
