"""Bounded, anonymous GET checks of public pages. No cookies, logins or private APIs."""
import concurrent.futures,datetime,html,json,pathlib,re,sys,time,urllib.request,urllib.error
from html.parser import HTMLParser
PAGES=[
 ('ctrip_hotels_city','https://hotels.ctrip.com/hotel/chengdu28'),
 ('ctrip_hotel_dates','https://hotels.ctrip.com/hotels/1666127.html?checkIn=2026-12-30&checkOut=2027-01-01&crn=1&adult=2&children=0'),
 ('ctrip_trains_public','https://trains.ctrip.com/TrainBooking/Shanghai-Chengdu/dongche/'),
 ('ctrip_trains_dates','https://trains.ctrip.com/webapp/train/list?ticketType=0&dStation=%E4%B8%8A%E6%B5%B7&aStation=%E6%88%90%E9%83%BD&dDate=2026-12-30&rDate=&trainsType=gaotie-dongche&highSpeedOnly=0'),
 ('meituan_hotel_search','https://i.meituan.com/awp/h5/hotel/search/search.html'),
 ('meituan_hotel_dates','https://i.meituan.com/awp/h5/hotel/list/list.html?cityId=59&accommodationType=1&checkIn=2026-12-30&checkOut=2027-01-01'),
]
class Visible(HTMLParser):
 def __init__(self):super().__init__();self.skip=0;self.parts=[];self.headings=[];self.heading=False;self.hrefs=[]
 def handle_starttag(self,tag,attrs):
  if tag in ('script','style','noscript'):self.skip+=1
  if re.fullmatch('h[1-6]',tag):self.heading=True
  if tag=='a':
   d=dict(attrs);h=d.get('href','')
   if re.fullmatch(r'https://hotels\.ctrip\.com/hotels/\d+\.html',h):self.hrefs.append(h)
 def handle_endtag(self,tag):
  if tag in ('script','style','noscript'):self.skip=max(0,self.skip-1)
  if re.fullmatch('h[1-6]',tag):self.heading=False
 def handle_data(self,t):
  if not self.skip and t.strip():
   self.parts.append(t.strip())
   if self.heading:self.headings.append(t.strip())
def probe(item):
 name,url=item;start=time.monotonic();record={'name':name,'requested_url':url,'checked_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'environment':sys.argv[1] if len(sys.argv)>1 else 'local'}
 try:
  req=urllib.request.Request(url,headers={'User-Agent':'TripAgentPublicPageProbe/0.1','Accept':'text/html'})
  with urllib.request.urlopen(req,timeout=15) as r:
   raw=r.read(4_000_001);record.update(http_status=r.status,content_type=r.headers.get('Content-Type',''),final_url=r.url,body_bytes=len(raw),truncated=len(raw)>4_000_000);encoding=r.headers.get_content_charset() or 'utf-8'
  source=raw.decode(encoding,errors='replace');p=Visible();p.feed(source);text='\n'.join(p.parts)
  title=re.search(r'<title[^>]*>(.*?)</title>',source,re.I|re.S)
  record.update(title=html.unescape(title.group(1)).strip() if title else None,visible_text_chars=len(text),heading_samples=p.headings[:5],hotel_detail_links=len(set(p.hrefs)),price_like_text_count=len(re.findall(r'[¥￥]\s*[\d,]+',text)),login_text=any(x in text for x in ['请输入手机号','登录看低价','登录可查看余票']),captcha_text=any(x in text for x in ['完成验证','滑动验证','验证码验证']),loading_only=len(text)<100 and '加载' in text,has_room_selection='Room selection' in source,has_g706='G706' in text,has_requested_date='2026-12-30' in text)
  if name=='ctrip_hotels_city':record['sample_hotel_names']=[x for x in p.headings if '酒店' in x][:4]
  # Raw response and extracted text remain temporary, not source-tree data.
  out=pathlib.Path('/tmp/trip-agent-web-probe');out.mkdir(exist_ok=True);(out/(name+'.html')).write_text(source);(out/(name+'.txt')).write_text(text)
 except urllib.error.HTTPError as e:record.update(http_status=e.code,error=e.reason)
 except Exception as e:record.update(error=type(e).__name__+': '+str(e)[:250])
 record['elapsed_s']=round(time.monotonic()-start,3);return record
if __name__=='__main__':
 with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:results=list(ex.map(probe,PAGES))
 output={'method':'anonymous Python urllib GET; maximum 2 simultaneous requests; no retries; 15s timeout; 4MB response cap; no cookie jar','results':results}
 print(json.dumps(output,ensure_ascii=False,indent=2))
