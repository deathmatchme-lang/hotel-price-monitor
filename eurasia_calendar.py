"""Collect verified, public one-night/two-adult Eurasia rates."""
import json
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

OUT = Path("results")
SITE = "https://veronahotel-spb.ru/eurasiaspb"
# providerId=178 was observed in the actual official Eurasia page's booking iframe.
PROVIDER = "178"
FRAME = "https://ru-ibe.tlintegration.ru/booking2/hotel/index.gc.html"
ROOT = "https://ru-ibe.tlintegration.ru/"
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()

def day(d):
    return rf"(?<!\d)0?{d.day}\s+{MONTHS[d.month-1]}"

def candidates(d):
    q = {"date": str(d), "nights": 1, "adults": 2, "language": "ru"}
    return [
        (FRAME + "?" + urlencode({"providerId": PROVIDER, **q}), True),
        (ROOT + "?" + urlencode({"hotel": PROVIDER, **q}), False),
        (SITE + "?" + urlencode(q), True),
    ]

def parse(text, arrival):
    lines = [" ".join(s.replace("\u200b", "").split()) for s in text.splitlines()]
    lines = [s for s in lines if s]
    for i, line in enumerate(lines):
        if not re.fullmatch(r"Заезд\s*[—–-]\s*Выезд", line, re.I):
            continue
        header = " ".join(lines[i+1:i+9])
        if not re.search(day(arrival)+r"\s*[—–-]\s*"+day(arrival+timedelta(days=1))+r"(?!\w)", header, re.I):
            continue
        if not re.search(r"Гости\s+2\s+взрослых", header, re.I) or "RUB" not in header:
            continue
        try:
            start = lines.index("Выберите номер", i+1)
        except ValueError:
            continue
        end = next((j for j in range(start+1, len(lines)) if "Booking Engine" in lines[j]), len(lines))
        section = lines[start:end]
        prices = []
        for n, line in enumerate(section):
            match = re.fullmatch(r"от\s+(\d[\d ]*(?:[,.]\d{1,2})?)\s*₽", line, re.I)
            if not match:
                continue
            if not re.search(r"1\s+ночь\s*/\s*2\s+гостя", " ".join(section[n+1:n+4]), re.I):
                continue
            price = float(match.group(1).replace(" ", "").replace(",", "."))
            if 0 < price <= 10000000:
                prices.append(int(price) if price.is_integer() else price)
        if prices:
            return min(prices)
    return None

def identity(frame, page, url, direct_verified, text):
    # Accept only the known provider iframe or a direct hotel page that
    # identifies Eurasia; never take prices from another hotel's search results.
    loc = urlsplit(frame.url)
    q = parse_qs(loc.query)
    host = loc.hostname or ""
    if host == "ru-ibe.tlintegration.ru" and q.get("providerId") == [PROVIDER]:
        return True
    if direct_verified and url.startswith(FRAME+"?") and frame == page.main_frame and loc.path == urlsplit(FRAME).path and q.get("providerId") == [PROVIDER]:
        return True
    if url.startswith(ROOT+"?") and host.endswith("tlintegration.ru"):
        try:
            title = frame.title()
        except Exception:
            title = ""
        identity_text = title + "\n" + text[:4000]
        if re.search(r"Евразия|Eurasia|Гатчинская", identity_text, re.I) and not re.search(r"Верона|Verona", identity_text, re.I):
            return True
    return False

def collect(browser, arrival, debug=False, preferred=None):
    urls = candidates(arrival)
    if preferred is not None:
        urls = [urls[preferred]] + [x for i,x in enumerate(urls) if i!=preferred]
    last_url = urls[0][0]
    for attempt in range(2):
        for url, verified in urls:
            last_url = url
            page = browser.new_page(locale="ru-RU", timezone_id="Europe/Moscow", viewport={"width":1440,"height":1000})
            chunks=[]
            try:
                def route(r):
                    host=urlsplit(r.request.url).hostname or ""
                    if r.request.resource_type in ("image","media","font") or host.endswith("yandex.ru") or host.endswith("yastatic.net") or host.endswith("hotjar.com"):
                        r.abort()
                    else:
                        r.continue_()
                page.route("**/*",route)
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=35000)
                except Exception:
                    pass
                for _ in range(7):
                    page.wait_for_timeout(3000)
                    chunks=[]
                    for f in page.frames:
                        if f!=page.main_frame and urlsplit(f.url).hostname!="ru-ibe.tlintegration.ru":
                            continue
                        try:
                            t=f.locator("body").inner_text(timeout=2000)
                        except Exception:
                            continue
                        chunks.append(t[:24000])
                        if not identity(f,page,url,verified,t):
                            continue
                        price=parse(t,arrival)
                        if price is not None:
                            row={"date":str(arrival),"price":price,"status":"OK","source":url}
                            if debug:
                                (OUT/f"eurasia-{arrival}.txt").write_text(t[:50000],encoding="utf-8")
                            index=next(i for i,x in enumerate(candidates(arrival)) if x[0]==url)
                            return row,index
                if debug or attempt==1:
                    (OUT/f"eurasia-{arrival}-{attempt}-{urls.index((url,verified))}.txt").write_text("\n\n".join(chunks),encoding="utf-8")
            except Exception as exc:
                print(f"{arrival}: {type(exc).__name__}",flush=True)
            finally:
                page.close()
        if attempt==0:
            time.sleep(2)
    return {"date":str(arrival),"price":None,"status":"Ошибка","source":last_url},preferred

def main():
    from playwright.sync_api import sync_playwright
    days=int(os.environ.get("MONITOR_DAYS","2"))
    if days not in (2,30):
        raise SystemExit("Invalid MONITOR_DAYS")
    write=os.environ.get("MONITOR_WRITE","false").lower()=="true"
    today=datetime.now(ZoneInfo("Europe/Moscow")).date()
    OUT.mkdir(exist_ok=True)
    offsets=[1,7] if days==2 else range(30)
    rows=[]
    preferred=None
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        for offset in offsets:
            row,preferred=collect(browser,today+timedelta(days=offset),days==2,preferred)
            rows.append(row)
            print("EURASIA_PRICE "+json.dumps(row,ensure_ascii=False),flush=True)
            time.sleep(1)
            # If none of the first three dates works, stop instead of
            # hammering an unavailable booking module for the full calendar.
            if len(rows)>=3 and not any(r["status"]=="OK" for r in rows):
                break
        browser.close()
    (OUT/"eurasia-prices.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    good=sum(r["status"]=="OK" for r in rows)
    print(f"Verified rates: {good}/{len(rows)}",flush=True)
    if len(rows)!=days or not good or (days==2 and good!=2):
        raise SystemExit("Insufficient verified Eurasia rates; Sheets not changed")
    if not write:
        print("Read-only verification; Sheets not changed",flush=True)
        return
    endpoint=os.environ.get("VEDENSKY_WEBAPP_URL","").strip()
    secret=os.environ.get("VEDENSKY_SECRET","").strip()
    if not endpoint.startswith("https://script.google.com/macros/s/") or not endpoint.endswith("/exec") or not secret:
        raise SystemExit("Existing GitHub secrets missing")
    body=json.dumps({"secret":secret,"hotel":"eurasia","rows":rows},ensure_ascii=False).encode("utf-8")
    try:
        req=Request(endpoint,data=body,headers={"Content-Type":"application/json"},method="POST")
        with urlopen(req,timeout=120) as r:
            reply=json.loads(r.read())
    except Exception as exc:
        raise SystemExit("Google Sheets transmission failed: "+type(exc).__name__)
    if reply.get("ok") is not True or reply.get("hotel")!="eurasia" or reply.get("rows")!=len(rows):
        raise SystemExit("Apps Script did not confirm Eurasia write; deploy Eurasia-compatible receiver")
    print("Google Sheets: Eurasia dates written:",reply["rows"],flush=True)

if __name__=="__main__":
    main()
