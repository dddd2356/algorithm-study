"""Sync BaekjoonHub records without overwriting study notes."""
import os, re, json, time
from pathlib import Path
from datetime import date as Date, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote

def api(method, path, data=None):
    req = Request("https://api.notion.com/v1/" + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": "Bearer " + os.environ["NOTION_TOKEN"],
                 "Notion-Version": "2025-09-03", "Content-Type": "application/json"},
        method=method)
    for attempt in range(5):
        try:
            with urlopen(req, timeout=30) as response:
                result = json.load(response)
            time.sleep(.36)
            return result
        except HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 4:
                raise RuntimeError(f"Notion API {method} {path}: HTTP {e.code}") from None
            time.sleep(max(2**attempt, int(e.headers.get("Retry-After", "1"))))

def rich(s):
    return {"rich_text": [{"text": {"content": s}}]}

def parse(p):
    platform = p.parts[0]
    s = p.read_text(encoding="utf-8")
    m = re.search(r"^# \[([^\]]+)\] (.+?) - (\d+)\s*$", s, re.M)
    if not m:
        return None
    level, title, number = m.groups()
    if platform == "프로그래머스" and not re.search(r"합계:\s*100(?:\.0+)?\s*/\s*100(?:\.0+)?", s):
        return None
    d = re.search(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", s)
    if not d:
        return None
    date = "%04d-%02d-%02d" % tuple(map(int,d.groups()))
    url = ("https://www.acmicpc.net/problem/" if platform == "백준" else
           "https://school.programmers.co.kr/learn/courses/30/lessons/") + number
    code = "https://github.com/dddd2356/algorithm-study/tree/main/" + quote(p.parent.as_posix())
    return platform, number, title, level, date, url, code

def completion_updates(old, submitted):
    # Only a newly recorded or newer submission changes study state.
    previous = old["풀이일"]["date"]
    fresh = not previous or submitted > previous["start"][:10]
    if not fresh:
        return {}
    updates = {"풀이일": {"date": {"start": submitted}}}
    status = (old["상태"]["select"] or {}).get("name")
    if status != "복습 필요":
        updates["상태"] = {"select": {"name": "완료"}}
    if not old["복습일"]["date"]:
        updates["복습일"] = {"date": {"start": next_review(submitted)}}
    return updates

def next_review(submitted):
    return (Date.fromisoformat(submitted) + timedelta(days=1)).isoformat()

def main():
    records = {}
    for platform in ("백준", "프로그래머스"):
        for p in sorted(Path(platform).rglob("README.md")):
            r = parse(p)
            if r:
                key = r[:2]
                if key not in records or records[key][4] < r[4]:
                    records[key] = r
    print(f"Parsed {len(records)} unique records")
    if os.getenv("DRY_RUN") == "1":
        return
    source = os.environ["NOTION_DATA_SOURCE_ID"]
    existing = {}
    cursor = None
    while True:
        query = {"page_size":100}
        if cursor:
            query["start_cursor"] = cursor
        response = api("POST", f"data_sources/{source}/query", query)
        for page in response["results"]:
            props = page["properties"]
            number = "".join(t["plain_text"] for t in props["문제 번호"]["rich_text"])
            platform = props["플랫폼"]["select"]
            if platform and number:
                key = (platform["name"], number)
                if key in existing:
                    raise RuntimeError("Duplicate Notion problem: " + str(key))
                existing[key] = page
        if not response["has_more"]:
            break
        cursor = response["next_cursor"]
    for key, (platform, number, title, level, date, url, code) in records.items():
        page = existing.get(key)
        props = {"코드 링크":{"url":code}, "문제 링크":{"url":url},
                 "동기화 키":rich(platform+":"+number)}
        if page:
            old = page["properties"]
            props.update(completion_updates(old, date))
            if not old["난이도"]["rich_text"]:
                props["난이도"] = rich(level)
            api("PATCH", "pages/"+page["id"], {"properties":props})
        else:
            props.update({"문제명":{"title":[{"text":{"content":title}}]},
                "문제 번호":rich(number), "플랫폼":{"select":{"name":platform}},
                "난이도":rich(level), "풀이일":{"date":{"start":date}},
                "상태":{"select":{"name":"완료"}},
                "복습일":{"date":{"start":next_review(date)}},
                "독립 풀이":{"select":{"name":"미확인"}}})
            children = [{"object":"block","type":"heading_2","heading_2":{"rich_text":[{"type":"text","text":{"content":heading}}]}} for heading in
                ("문제 이해","나의 접근 방법","제출 코드 (상단 코드 링크 참고)","오답 및 개선","핵심 개념 및 해설","복습 기록")]
            api("POST","pages",{"parent":{"type":"data_source_id","data_source_id":source},"properties":props,"children":children})
    print(f"Synced {len(records)} records")

if __name__ == "__main__":
    main()
