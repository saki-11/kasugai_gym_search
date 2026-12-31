import html
import logging
from collections import defaultdict
from datetime import date
from urllib.parse import urlencode
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse
import search as search_module

logger = logging.getLogger(__name__)
app = FastAPI()
CSS = '''body{font-family:sans-serif;background:#f5f5f5;color:#333;margin:0;padding:15px}main{max-width:760px;margin:auto}h1{text-align:center;font-size:24px}.card{background:white;border:1px solid #ddd;border-radius:12px;padding:20px;margin:15px 0}label{display:block;margin:15px 0 6px;font-weight:bold}input[type=date],select{width:100%;padding:12px;font-size:16px;box-sizing:border-box}.weekdays{display:grid;grid-template-columns:repeat(4,1fr);gap:7px}.weekdays label{padding:10px;border:1px solid #ccc;border-radius:7px;font-weight:normal}.buttons{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}button{padding:10px;border:1px solid #aaa;border-radius:8px;cursor:pointer}.primary{display:block;width:100%;margin-top:20px;background:#1976d2;color:white;font-size:18px}.room{color:#1766ae;font-weight:bold;margin:10px 0}.date{background:#eef4fb;border-left:5px solid #1976d2;padding:10px;font-weight:bold;margin-top:15px}.slot{background:#e7f5e9;border:1px solid #c8e6c9;border-radius:8px;padding:14px;text-align:center;margin:8px 0}.back{display:block;text-align:center;padding:14px}'''

def page(title, body):
    return f'<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title><style>{CSS}</style></head><body><main><h1>{html.escape(title)}</h1>{body}</main></body></html>'

@app.get('/',response_class=HTMLResponse)
def index(search_date: date|None=Query(None),weekday: list[int]|None=Query(None),min_hours: float=Query(0),search_days: int=Query(7)):
    weekdays=''.join(f'<label><input type="checkbox" name="weekday" value="{i}"{" checked" if weekday and i in weekday else ""}>{n}</label>' for i,n in enumerate('月火水木金土日'))
    days_options=''.join(f'<option value="{value}"{" selected" if value==search_days else ""}>{label}</option>' for value,label in ((7,'1週間（7日）'),(14,'2週間（14日）'),(30,'約1か月（30日）'),(60,'約2か月（60日）')))
    hours_options=''.join(f'<option value="{value}"{" selected" if float(value)==min_hours else ""}>{label}</option>' for value,label in (('0','指定なし'),('1','1時間以上'),('1.5','1時間30分以上'),('2','2時間以上'),('2.5','2時間30分以上'),('3','3時間以上')))
    body=f'''<div class="card"><form action="/search" method="get" id="form">
<label>自治体</label><select name="city"><option value="KASUGAI">春日井市</option></select>
<label>検索開始日</label><input type="date" name="search_date" value="{(search_date or date.today()).isoformat()}" required>
<label>検索期間</label><select name="search_days">{days_options}</select>
<label>検索する曜日</label><div class="weekdays">{weekdays}</div><div class="buttons"><button type="button" data-mode="weekday">平日</button><button type="button" data-mode="weekend">土日</button><button type="button" data-mode="all">すべて</button><button type="button" data-mode="clear">クリア</button></div>
<p>曜日未選択なら期間内の全日を検索します。祝日は曜日に従います。</p>
<label>利用目的</label><select name="purpose"><option value="volleyball">バレーボール</option></select>
<label>最低連続空き時間</label><select name="min_hours">{hours_options}</select>
<button class="primary" type="submit" id="submit">検索</button><p id="loading" hidden>検索中...</p></form></div>
<script>const boxes=[...document.querySelectorAll('input[name="weekday"]')];document.querySelectorAll('[data-mode]').forEach(b=>b.addEventListener('click',()=>{{const m=b.dataset.mode;boxes.forEach(x=>{{const n=Number(x.value);x.checked=m==='all'||(m==='weekday'&&n<5)||(m==='weekend'&&n>=5)}})}}));document.getElementById('form').addEventListener('submit',()=>{{document.getElementById('submit').disabled=true;document.getElementById('loading').hidden=false}});</script>'''
    return page('春日井市体育館空き検索',body)

@app.get('/search',response_class=HTMLResponse)
def search(city: str=Query('KASUGAI'),search_date: date|None=Query(None),weekday: list[int]|None=Query(None),min_hours: float=Query(0,ge=0,le=24),search_days: int=Query(7),purpose: str=Query('volleyball')):
    if city not in search_module.CITY_SETTINGS or purpose!='volleyball' or search_days not in (7,14,30,60) or (weekday and any(d not in range(7) for d in weekday)):
        return HTMLResponse(page('入力エラー','<div class="card">検索条件が不正です。</div><a href="/">戻る</a>'),status_code=400)
    selected=None
    if weekday:
        selected=[0]*8
        for d in weekday:
            selected[((d+1)%7)+1]=1
    day=search_date or date.today()
    minutes=round(min_hours*60)
    try:
        data=search_module.main(city_key=city,search_date=day,selected_week=selected,min_continuous_minutes=minutes,search_days=search_days)
    except Exception:
        logger.exception('検索失敗')
        return HTMLResponse(page('検索エラー','<div class="card">空き状況を取得できませんでした。</div><a href="/">戻る</a>'),status_code=502)
    groups=defaultdict(lambda:defaultdict(list))
    for entry in data:
        info=entry.get('result',{})
        for slot in entry.get('continuous_slots',[]):
            groups[info.get('facility','施設名不明')][info.get('room','コート名不明')].append(slot)
    room_count=sum(map(len,groups.values()))
    parts=[f'<div class="card">検索開始日：{day.isoformat()}<br>検索期間：{search_days}日<br>最低連続空き時間：{minutes}分<br><strong>{len(groups)}施設・{room_count}コートで空きあり</strong></div>']
    for facility,rooms in groups.items():
        parts.append(f'<div class="card"><h2>{html.escape(facility)}</h2>')
        for room,slots in rooms.items():
            parts.append(f'<div class="room">{html.escape(room)}</div>')
            previous=None
            for slot in sorted(slots,key=lambda x:(x['date'],x['start'])):
                d=slot['date']
                if d!=previous:
                    weekday_text='月火水木金土日'[date.fromisoformat(d).weekday()]
                    parts.append(f'<div class="date">{d}（{weekday_text}）</div>')
                    previous=d
                parts.append(f'<div class="slot">空き {html.escape(slot["time"])}（{slot["minutes"]}分）</div>')
        parts.append('</div>')
    if not groups:parts.append('<div class="card">条件に合う空き時間はありませんでした。</div>')
    query=urlencode({'city':city,'search_date':day.isoformat(),'search_days':search_days,'weekday':weekday or [],'purpose':purpose,'min_hours':min_hours},doseq=True)
    parts.append(f'<a class="back" href="/?{html.escape(query,quote=True)}">条件を変更して再検索</a>')
    return page('検索結果',''.join(parts))
