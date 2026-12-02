from typing import Protocol
import json
from urllib.request import Request,urlopen

class BaseChannelAdapter(Protocol):
    def __call__(self,c:dict,msg:dict,d:dict)->tuple[str,str|None]: ...

def http(url,payload,headers):
    req=Request(url,json.dumps(payload).encode(),{'Content-Type':'application/json',**headers},method='POST')
    with urlopen(req,timeout=10) as res:
        return json.load(res)
