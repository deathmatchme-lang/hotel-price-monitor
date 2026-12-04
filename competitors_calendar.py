import json, os, re, time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

HOTELS = {
    'regina': ('https://familinn.ru/reservation/', {'hotel_id':'177'}, ['Стандарт с видом в арку','Стандарт','Комфорт','Комфорт улучшенный','Студия']),
    'miris': ('https://miris-hotel.ru/booking/', {}, ['Стандартный номер с одной большой кроватью','Стандартный номер с двумя раздельными кроватями','Улучшенный стандартный номер','Номер Комфорт','Номер Делюкс']),
    'tradition': ('https://www.traditionhotel.ru/booking/', {}, ['Стандартный номер','Улучшенный номер','Делюкс','Полулюкс','Семейный номер']),
}
MONTHS = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
def norm(s): return ' '.join(s.replace('\u200b','').split())
def day(d): return rf'(?<!\d)0?{d.day}\s+{MONTHS[d.month-1]}'
def booking_url(hotel, arrival):
    base, extra, _ = HOTELS[hotel]
    return base+'?'+urlencode({**extra,'date':str(arrival),'nights':1,'adults':2})

def parse(hotel, text, arrival):
    rooms=HOTELS[hotel][2]
    names={r.casefold():r for r in rooms}
    lines=[norm(l) for l in text.splitlines() if norm(l)]
    for i, line in enumerate(lines):
        if not re.fullmatch(r'Заезд\s*[—–-]\s*Выезд',line,re.I): continue
        header=' '.join(lines[i+1:i+9])
        if not re.search(day(arrival)+r'\s*[—–-]\s*'+day(arrival+timedelta(days=1))+r'(?!\w)',header,re.I): continue
        if not re.search(r'Гости\s+2\s+взрослых',header,re.I): continue
        if 'RUB' not in header: continue
        try: start=lines.index('Выберите номер',i+1)
        except ValueError: continue
        end=next((j for j in range(start+1,len(lines)) if 'Booking Engine' in lines[j]),len(lines))
        section=lines[start:end]
        positions=[(j,names[l.casefold()]) for j,l in enumerate(section) if l.casefold() in names]
        if not positions: continue
        found={}
        for k,(j,room) in enumerate(positions):
            stop=positions[k+1][0] if k+1<len(positions) else len(section)
            block=section[j+1:min(stop,j+35)]
            value='Не найдено'
            if any(l.casefold()=='распродано' for l in block): value='Распродано'
            else:
                for n,l in enumerate(block):
                    m=re.fullmatch(r'от\s+(\d[\d ]*(?:[,.]\d{1,2})?)\s*₽',l,re.I)
                    if not m: continue
                    following=' '.join(block[n+1:n+4])
                    if not re.search(r'1\s+ночь\s*/\s*2\s+гостя',following,re.I): continue
                    price=float(m.group(1).replace(' ','').replace(',','.'))
                    if 0<price<=10000000: value=int(price) if price.is_integer() else price; break
            if room in found and found[room]!=value: value='Не найдено'
            found[room]=value
        prices=[found.get(r,'Не найдено') for r in rooms]
        status='Распродано' if all(v=='Распродано' for v in prices) else ('Частично' if 'Не найдено' in prices else 'OK')
        return {'date':str(arrival),'prices':prices,'status':status}
    return None

def collect(browser,hotel,arrival,debug,out):
    url=booking_url(hotel,arrival)
    best=None
    def quality(r): return sum(isinstance(v,(int,float)) or v=='Распродано' for v in r['prices']) if r else 0
    for retry in range(2):
        page=browser.new_page(locale='ru-RU',timezone_id='Europe/Moscow',viewport={'width':1440,'height':1000})
        text=''
        try:
            response=page.goto(url,wait_until='domcontentloaded',timeout=45000)
            if response and response.status>=400: raise RuntimeError(f'HTTP {response.status}')
            for _ in range(5):
                page.wait_for_timeout(4000)
                pieces=[]
                for frame in page.frames:
                    try: pieces.append(frame.locator('body').inner_text(timeout=2000))
                    except Exception: pass
                text='\n\n'.join(pieces)
                result=parse(hotel,text,arrival)
                if quality(result)>quality(best): best=result
                if best and best['status'] in ('OK','Распродано'): break
            if debug or not best or best['status']=='Частично':
                (out/f'{hotel}-{arrival}-{retry}.txt').write_text(text,encoding='utf-8')
                if debug or retry==1:
                    try: page.screenshot(path=str(out/f'{hotel}-{arrival}-{retry}.png'),full_page=True,timeout=10000)
                    except Exception: pass
        except Exception as exc:
            print(f'{hotel} {arrival} attempt {retry+1}: {type(exc).__name__}',flush=True)
        finally: page.close()
        if best and best['status'] in ('OK','Распродано'): break
        if retry==0: time.sleep(3)
    return best or {'date':str(arrival),'prices':['Ошибка']*5,'status':'Ошибка'}

def main():
    from playwright.sync_api import sync_playwright
    hotel=os.environ['MONITOR_HOTEL']
    days=int(os.environ.get('MONITOR_DAYS','2'))
    if hotel not in HOTELS or days not in (2,30): raise SystemExit('Invalid hotel/days')
    endpoint=os.environ.get('VEDENSKY_WEBAPP_URL','').strip(); secret=os.environ.get('VEDENSKY_SECRET','').strip()
    if not endpoint.startswith('https://script.google.com/macros/s/') or not endpoint.endswith('/exec') or not secret: raise SystemExit('Проверьте существующие GitHub Secrets')
    out=Path('results'); out.mkdir(exist_ok=True)
    today=datetime.now(ZoneInfo('Europe/Moscow')).date()
    offsets=[1,7] if days==2 else list(range(30))
    rows=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        for offset in offsets:
            row=collect(browser,hotel,today+timedelta(days=offset),days==2,out)
            rows.append(row); print(json.dumps(row,ensure_ascii=False),flush=True); time.sleep(1)
        browser.close()
    (out/f'{hotel}-prices.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
    if not any(any(isinstance(v,(int,float)) or v=='Распродано' for v in r['prices']) for r in rows): raise SystemExit('Ни одной подтверждённой даты; таблица не изменена')
    body=json.dumps({'secret':secret,'hotel':hotel,'rows':rows},ensure_ascii=False).encode('utf-8')
    req=Request(endpoint,data=body,headers={'Content-Type':'application/json'},method='POST')
    try:
        with urlopen(req,timeout=120) as r: reply=json.loads(r.read())
    except Exception as exc: raise SystemExit('Ошибка передачи в Sheets: '+type(exc).__name__)
    if reply.get('ok') is not True: raise SystemExit('Apps Script не подтвердил запись; проверьте новую версию развёртывания, ключ и журнал')
    print('Google Sheets:',hotel,'записано дат',reply.get('rows'),flush=True)
if __name__=='__main__': main()
