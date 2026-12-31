import logging
import re
import time
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)
BASE_URL = "https://k7.p-kashikan.jp/kasugai-city"
TOP_URL = f"{BASE_URL}/Top"
SEARCH_URL = f"{BASE_URL}/SrchMkt"
HTTP_TIMEOUT = 60
SAVE_HTML_RESPONSES = False
OUTPUT_DIR = Path("html_responses")
TARGET_CITY = "KASUGAI"
CITY_SETTINGS = {"KASUGAI": {"name": "春日井市"}}
PURPOSE_TYPE = "6"
PURPOSE_CODE = "024"
SEARCH_DAYS = 7
MIN_CONTINUOUS_MINUTES = 0
REQUEST_INTERVAL = 1.0


def create_session():
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (compatible; GymAvailabilityChecker/1.0)",
        "Accept-Language": "ja-JP,ja;q=0.9",
    })
    return session


def save_response(response, filename):
    if not SAVE_HTML_RESPONSES:
        return None
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / filename
    path.write_text(response.text, encoding="utf-8")
    return path


def search_one_day(session, target_date):
    payload = {
        "op": "SrchMkt",
        "UseYM": target_date.strftime("%Y%m"),
        "UseDay": str(target_date.day),
        "Type": PURPOSE_TYPE,
        "MokutekiCode": PURPOSE_CODE,
        "searchBtn": "",
    }
    response = session.post(SEARCH_URL, data=payload, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    response.encoding = "utf-8"
    save_response(response, f"kasugai_{target_date:%Y%m%d}.html")
    return response.text


def extract_time_from_cell(td):
    js = td.get("onmousedown", "")
    match = re.search(r"['\"]([0-9]{8})['\"]", js)
    if not match:
        return None
    raw = match.group(1)
    start = f"{raw[:2]}:{raw[2:4]}"
    end = f"{raw[4:6]}:{raw[6:8]}"
    try:
        start_dt = datetime.strptime(start, "%H:%M")
        end_dt = datetime.strptime(end, "%H:%M")
    except ValueError:
        return None
    if end_dt <= start_dt:
        return None
    return start, end


def is_target_room(facility_name, room_name):
    """全施設の全面、および指定した2施設の1/2面だけを対象にする。"""
    facility = unicodedata.normalize("NFKC", facility_name).replace(" ", "")
    room = unicodedata.normalize("NFKC", room_name).replace(" ", "")

    if "全面" in room and "卓球" not in room:
        return True

    half_court_facilities = {
        "春日井市福祉文化体育館",
        "落合公園体育館",
    }
    if facility in half_court_facilities and "1/2" in room and "卓球" not in room:
        return True

    return False


def parse_vacant_result(html, target_date):
    soup = BeautifulSoup(html, "html.parser")
    result_area = soup.select_one("#kensaku_result")
    if result_area is None:
        raise RuntimeError("検索結果領域がありません。POSTまたはセッションを確認してください。")
    heading = result_area.find("h3")
    if heading:
        match = re.search(r"(\d{4})\s*\([^)]*\)\s*年\s*(\d{1,2})月\s*(\d{1,2})日", heading.get_text(" ", strip=True))
        if match:
            actual = date(*map(int, match.groups()))
            if actual != target_date:
                raise RuntimeError(f"検索日不一致: 指定={target_date}, 結果={actual}")
        else:
            raise RuntimeError("検索結果の日付を確認できません。")
    else:
        raise RuntimeError("検索結果の見出しがありません。")
    areas = result_area.select("div.koma-area")
    if not areas:
        raise RuntimeError("施設一覧が見つかりません。")
    slots = []
    for area in areas:
        title = area.find("h3")
        if not title:
            continue
        facility = title.get_text(" ", strip=True)
        for row in area.select("table.koma-table tr"):
            room_cell = row.find("td", class_="name")
            if room_cell is None:
                continue
            room = room_cell.get_text(" ", strip=True)
            if not is_target_room(facility, room):
                continue
            for td in row.find_all("td"):
                if td.get_text(strip=True) not in ("○", "〇", "●"):
                    continue
                period = extract_time_from_cell(td)
                if period is None:
                    logger.warning("空きセルの時刻を取得できません: %s / %s", facility, room)
                    continue
                start, end = period
                slots.append({
                    "facility": facility, "room": room,
                    "date": target_date.isoformat(),
                    "time": f"{start}-{end}", "start": start, "end": end,
                    "status": "空き", "cell_id": td.get("id"),
                })
    return {"date": target_date.isoformat(), "results": slots, "facility_count": len(areas)}


def time_to_minutes(text):
    hours, minutes = map(int, text.split(":"))
    return hours * 60 + minutes


def minutes_to_time(value):
    return f"{value // 60:02d}:{value % 60:02d}"


def merge_continuous_ranges(available_slots):
    grouped = defaultdict(list)
    for slot in available_slots:
        key = (slot["facility"], slot["room"], slot["date"])
        grouped[key].append((time_to_minutes(slot["start"]), time_to_minutes(slot["end"])))
    result = []
    for (facility, room, day), ranges in grouped.items():
        merged = []
        for start, end in sorted(ranges):
            if merged and start <= merged[-1][1]:
                previous_start, previous_end = merged[-1]
                merged[-1] = (previous_start, max(previous_end, end))
            else:
                merged.append((start, end))
        for start, end in merged:
            result.append({
                "facility": facility, "room": room, "date": day,
                "start": minutes_to_time(start), "end": minutes_to_time(end),
                "time": f"{minutes_to_time(start)}-{minutes_to_time(end)}",
                "minutes": end - start, "status": "空き",
            })
    return sorted(result, key=lambda x: (x["date"], x["facility"], x["room"], x["start"]))


def get_available_slots(result):
    return [slot for slot in result.get("results", []) if slot.get("status") == "空き"]


def get_continuous_available_slots(available_slots, min_minutes):
    return [slot for slot in merge_continuous_ranges(available_slots) if slot["minutes"] >= min_minutes]


def get_max_continuous_minutes(available_slots):
    return max((x["minutes"] for x in merge_continuous_ranges(available_slots)), default=0)


def has_continuous_availability(available_slots, min_minutes):
    return min_minutes <= 0 or get_max_continuous_minutes(available_slots) >= min_minutes


def get_weekday_text(day):
    return "月火水木金土日"[date.fromisoformat(day).weekday()]


def print_available_summary(city_name, slots):
    logger.info("=== 空き時間一覧 (%s) ===", city_name)
    if not slots:
        logger.info("条件に合う空き時間なし")
    for slot in slots:
        logger.info("%s / %s / %s(%s) %s (%s分)", slot["facility"], slot["room"], slot["date"], get_weekday_text(slot["date"]), slot["time"], slot["minutes"])
    logger.info("連続空き区間数: %s", len(slots))


def main(city_key=None, search_date=None, selected_week=None, min_continuous_minutes=None, search_days=None):
    city_key = city_key or TARGET_CITY
    if city_key not in CITY_SETTINGS:
        raise ValueError(f"未対応の自治体: {city_key}")
    if search_date is None:
        search_date = date.today()
    elif isinstance(search_date, datetime):
        search_date = search_date.date()
    elif isinstance(search_date, str):
        search_date = date.fromisoformat(search_date)
    if not isinstance(search_date, date):
        raise TypeError("search_dateはdateまたはYYYY-MM-DD形式で指定してください")
    if selected_week is not None and len(selected_week) != 8:
        raise ValueError("selected_weekは8要素必要です")
    min_minutes = MIN_CONTINUOUS_MINUTES if min_continuous_minutes is None else int(min_continuous_minutes)
    if min_minutes < 0:
        raise ValueError("min_continuous_minutesは0以上にしてください")
    days = SEARCH_DAYS if search_days is None else int(search_days)
    if days not in (7, 14, 30, 60):
        raise ValueError("search_daysは7、14、30、60から選択してください")
    all_slots = []
    with create_session() as session:
        response = session.get(TOP_URL, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        for offset in range(days):
            target_date = search_date + timedelta(days=offset)
            # 旧コードの配列順序を踏襲: [未使用, 日, 月, 火, 水, 木, 金, 土]
            if selected_week is not None:
                weekday_index = ((target_date.weekday() + 1) % 7) + 1
                if not selected_week[weekday_index]:
                    continue
            html = search_one_day(session, target_date)
            parsed = parse_vacant_result(html, target_date)
            logger.info("%s: %s施設 / 空き%sコマ", target_date, parsed["facility_count"], len(parsed["results"]))
            all_slots.extend(parsed["results"])
            if offset < days - 1:
                time.sleep(REQUEST_INTERVAL)
    continuous = get_continuous_available_slots(all_slots, min_minutes)
    print_available_summary(CITY_SETTINGS[city_key]["name"], continuous)
    by_room = defaultdict(list)
    for slot in all_slots:
        by_room[(slot["facility"], slot["room"])].append(slot)
    facilities = []
    for index, ((facility, room), slots) in enumerate(by_room.items()):
        facilities.append({
            "index": index,
            "result": {"facility": facility, "room": room, "results": slots},
            "available_slots": slots,
            "continuous_slots": [x for x in continuous if x["facility"] == facility and x["room"] == room],
        })
    return facilities


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    main(city_key="KASUGAI", search_date=date(2027, 1, 6), min_continuous_minutes=120)
