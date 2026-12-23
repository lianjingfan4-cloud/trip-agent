import datetime,html,json,re,sys,urllib.parse,urllib.request
from html.parser import HTMLParser
class Text(HTMLParser):
 def __init__(self):super().__init__();self.skip=0;self.parts=[]
 def handle_starttag(self,t,a):
  if t in ('script','style','noscript'):self.skip+=1
 def handle_endtag(self,t):
  if t in ('script','style','noscript'):self.skip=max(0,self.skip-1)
 def handle_data(self,t):
  if not self.skip and t.strip():self.parts.append(t.strip())
results=[]
for date in ['2026-12-30','2026-12-31']:
 url='https://trains.ctrip.com/webapp/train/list?'+urllib.parse.urlencode({'ticketType':'0','dStation':'上海','aStation':'成都','dDate':date,'trainsType':'gaotie-dongche','highSpeedOnly':'0'})
 r=urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'TripAgentPublicPageProbe/0.1','Accept':'text/html'}),timeout=15);source=r.read(4_000_000).decode('utf-8','replace');p=Text();p.feed(source);t='\n'.join(p.parts)
 count=re.search(r'单程\n'+date+r'\n\(共\n(\d+)\n车次\)',t)
 sample=re.search(r'(\d{2}:\d{2})\n(上海[^\n]*)\n([^\n]*时[^\n]*)\n(G706)\n(\d{2}:\d{2})\n(成都[^\n]*)\n登录可查看余票/票价\n去登录\n二等座\n([\d.]+)',t)
 results.append({'checked_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'requested_date':date,'url':url,'http_status':r.status,'returned_expected_date':date in t,'displayed_train_count':int(count[1]) if count else None,'verification_page':'携程旅行验证' in source[:10000],'sample':dict(zip(['depart_time','depart_station','duration','train_number','arrive_time','arrive_station','displayed_second_class_price_cny'],sample.groups())) if sample else None,'inventory_verified':False,'payment_price_verified':False})
print(json.dumps(results,ensure_ascii=False,indent=2))
