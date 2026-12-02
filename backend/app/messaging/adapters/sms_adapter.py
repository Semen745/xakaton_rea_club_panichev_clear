import json,os
from urllib.request import Request,urlopen

def send(c,msg,d):
    api_key=os.getenv('SMS_RU_API_ID')
    if not api_key or len(msg['sms'].encode('utf-16-be'))//2>134:
        return 'MANUAL',None
    from urllib.parse import urlencode
    body=urlencode(dict(api_id=api_key,to=c['phone'],msg=msg['sms'],json=1)).encode()
    with urlopen(Request('https://sms.ru/sms/send',data=body),timeout=10) as res:
        response=json.load(res)
    result=next(iter(response.get('sms',{}).values()),{})
    if result.get('status')=='OK':
        return 'SENT',str(result['sms_id'])
    return 'FAILED',None
