import re, json, os, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.request import Request, urlopen

ROOMS = ['СТАНДАРТНЫЙ НОМЕР','СТАНДАРТ КОМФОРТ','УЛУЧШЕННЫЙ','ДЕЛЮКС','ЛЮКС','ЛЮКС YAMAGUCHI','БИЗНЕС СЬЮТ YAMAGUCHI','ПРЕМИУМ СЬЮТ YAMAGUCHI']
MONTHS = ['января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря']
def norm(s):
    return ' '.join(s.split())
def date_pattern(d):
    month=MONTHS[d.month-1]
    return rf'0?{d.day}\s+{month}'
def parse(text, arrival):
    lines=[norm(l) for l in text.splitlines() if norm(l)]
    # Проверяем даты и гостей именно в интерфейсе бронирования.
    departure=arrival+timedelta(days=1)
    headers=[i for i,l in enumerate(lines) if re.fullmatch(r'Заезд\s*[—–-]\s*Выезд',l,re.I)]
    for i in headers:
        h=' '.join(lines[i+1:i+8])
        if not re.search(date_pattern(arrival)+r'\s*[—–-]\s*'+date_pattern(departure)+r'(?!\w)',h,re.I): continue
        if not re.search(r'Гости\s+2\s+взрослых',h,re.I): continue
        try: start=lines.index('Выберите номер',i+1)
        except ValueError: continue
        end=next((j for j in range(start+1,len(lines)) if 'Booking Engine' in lines[j]),len(lines))
        section=lines[start:end]
        positions=[(j,l.upper()) for j,l in enumerate(section) if l.upper() in ROOMS]
        if not positions: continue
        found={}
        for k,(j,room) in enumerate(positions):
            stop=positions[k+1][0] if k+1<len(positions) else len(section)
            block=section[j+1:min(stop,j+24)]
            if 'РАСПРОДАНО' in block:
                value='Распродано'
            else:
                # Только цена карточки с подтверждением 1 ночь / 2 гостя.
                value='Не найдено'
                for n,line in enumerate(block):
                    m=re.fullmatch(r'от\s+([\d ]+)\s*₽',line,re.I)
                    if not m: continue
                    number=int(m.group(1).replace(' ',''))
                    following=' '.join(block[n+1:n+4])
                    if re.search(r'1\s+ночь\s*/\s*2\s+гостя',following,re.I) and number>0:
                        value=number; break
            if room in found and found[room]!=value: value='Не найдено'
            found[room]=value
        prices=[found.get(r,'Не найдено') for r in ROOMS]
        status='Распродано' if all(v=='Распродано' for v in prices) else ('Частично' if 'Не найдено' in prices else 'OK')
        return {'date':arrival.isoformat(),'prices':prices,'status':status}
    return None

def main():
    from playwright.sync_api import sync_playwright
    out=Path('results'); out.mkdir(exist_ok=True)
    today=datetime.now(ZoneInfo('Europe/Moscow')).date()
    days=int(os.environ.get('MONITOR_DAYS','2'))
    offsets=[1,7] if days==2 else list(range(30))
    rows=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        for offset in offsets:
            arrival=today+timedelta(days=offset)
            url=f'https://vedenskyhotel.ru/booking?date={arrival}&nights=1&adults=2'
            page=browser.new_page(locale='ru-RU',timezone_id='Europe/Moscow',viewport={'width':1440,'height':1000})
            result=None; text=''
            try:
                response=page.goto(url,wait_until='domcontentloaded',timeout=60000)
                if response and response.status>=400: raise RuntimeError(f'HTTP {response.status}')
                for attempt in range(6):
                    page.wait_for_timeout(5000)
                    texts=[]
                    for frame in page.frames:
                        try: texts.append(frame.locator('body').inner_text(timeout=3000))
                        except Exception: pass
                    text='\n\n'.join(texts)
                    result=parse(text,arrival)
                    if result and result['status'] in ('OK','Распродано'): break
                if days==2 or result is None or result['status']=='Частично':
                    (out/f'{arrival}.txt').write_text(text,encoding='utf-8')
                    try: page.screenshot(path=str(out/f'{arrival}.png'),full_page=True,timeout=10000)
                    except Exception: pass
            except Exception as exc:
                print(f'{arrival}: {type(exc).__name__}')
            finally: page.close()
            if not result: result={'date':arrival.isoformat(),'prices':['Ошибка']*8,'status':'Ошибка'}
            rows.append(result); print(json.dumps(result,ensure_ascii=False),flush=True)
            time.sleep(2)
        browser.close()
    (out/'prices.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
    if not any(r['status'] in ('OK','Распродано','Частично') and any(isinstance(v,int) or v=='Распродано' for v in r['prices']) for r in rows):
        raise SystemExit('Ни одна дата не подтверждена; таблица не изменена')
    endpoint=os.environ.get('VEDENSKY_WEBAPP_URL',''); secret=os.environ.get('VEDENSKY_SECRET','')
    if not endpoint or not secret: raise SystemExit('Не заданы GitHub Secrets VEDENSKY_WEBAPP_URL и VEDENSKY_SECRET')
    if not endpoint.startswith('https://script.google.com/macros/s/') or not endpoint.endswith('/exec'): raise SystemExit('Нужен URL веб-приложения Apps Script /exec')
    payload=json.dumps({'secret':secret,'rows':rows},ensure_ascii=False).encode('utf-8')
    req=Request(endpoint,data=payload,headers={'Content-Type':'application/json'},method='POST')
    try:
        with urlopen(req,timeout=90) as r: reply=json.loads(r.read())
    except Exception as exc: raise SystemExit('Ошибка передачи в Sheets: '+type(exc).__name__)
    if reply.get('ok') is not True: raise SystemExit('Apps Script не подтвердил запись; проверьте секрет и журнал выполнения')
    print('Google Sheets: записано дат',reply.get('rows'))
if __name__=='__main__': main()
