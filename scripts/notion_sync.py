"""Sync BaekjoonHub records without overwriting study notes."""
import os, re, json, time, subprocess
from pathlib import Path
from datetime import date as Date, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote, urlencode

PLATFORMS = ("백준", "프로그래머스")
BATCH_SIZE = 20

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
            # A page creation may already have succeeded on a 5xx.
            # Fail the run and re-query on recovery rather than creating duplicates.
            if (method == "POST" and path == "pages" and e.code != 429
                    or e.code not in (429, 500, 502, 503, 504) or attempt == 4):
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

def git(*args):
    return subprocess.check_output(["git", *args])


def ancestor(base, head):
    return bool(re.fullmatch(r"[0-9a-f]{40}", base or "")) and subprocess.run(
        ["git", "merge-base", "--is-ancestor", base, head],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def success_base(head):
    """Only completed successful main runs can advance the checkpoint.

    The checkout may be newer than the triggering SHA, so that SHA is a
    conservative checkpoint. Failed/cancelled/pending runs never advance it.
    """
    query = urlencode({"branch": "main", "status": "success", "per_page": 30})
    url = (os.environ["GITHUB_API_URL"] + "/repos/" + os.environ["GITHUB_REPOSITORY"]
           + "/actions/workflows/notion-sync.yml/runs?" + query)
    req = Request(url, headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
                                "Accept": "application/vnd.github+json"})
    try:
        with urlopen(req, timeout=15) as response:
            runs = json.load(response)["workflow_runs"]
        for run in runs:
            if (str(run["id"]) != os.environ.get("GITHUB_RUN_ID")
                    and run["conclusion"] == "success" and run["head_branch"] == "main"
                    and run["event"] in ("push", "workflow_dispatch")
                    and ancestor(run["head_sha"], head)):
                return run["head_sha"]
    except (OSError, ValueError, KeyError) as exc:
        print(f"Checkpoint unavailable ({type(exc).__name__}); using full reconciliation")
    return None


def changed_dirs(base, head):
    # NUL separation preserves Unicode, whitespace and unusual filenames.
    paths = git("diff", "--name-only", "-z", "--no-renames", base, head,
                "--", *PLATFORMS).decode("utf-8").split("\0")
    return {Path(p).parent for p in paths if p}


def selected_records(dirs=None):
    records = {}
    affected = set()
    # Reading local README metadata is cheap. Keep the newest submission across
    # duplicate directories (e.g. when a problem's difficulty changes).
    for platform in PLATFORMS:
        for p in sorted(Path(platform).rglob("README.md")):
            r = parse(p)
            if r:
                key = r[:2]
                if dirs is None or p.parent in dirs:
                    affected.add(key)
                if key not in records or records[key][4] < r[4]:
                    records[key] = r
    return {key: records[key] for key in records if key in affected}


def rich_value(prop):
    return "".join(t.get("plain_text", t.get("text", {}).get("content", ""))
                   for t in prop["rich_text"])


def problem_filter(keys):
    pairs = [{"and": [
        {"property": "플랫폼", "select": {"equals": platform}},
        {"property": "문제 번호", "rich_text": {"equals": number}},
    ]} for platform, number in keys]
    return pairs[0] if len(pairs) == 1 else {"or": pairs}


def existing_pages(source, keys=None):
    existing = {}
    queries = 0
    batches = [None] if keys is None else [
        keys[i:i+BATCH_SIZE] for i in range(0, len(keys), BATCH_SIZE)]
    for batch in batches:
        cursor = None
        while True:
            query = {"page_size": 100}
            if batch is not None:
                query["filter"] = problem_filter(batch)
            if cursor:
                query["start_cursor"] = cursor
            response = api("POST", f"data_sources/{source}/query", query)
            queries += 1
            for page in response["results"]:
                props = page["properties"]
                number = rich_value(props["문제 번호"])
                platform = props["플랫폼"]["select"]
                if platform and number:
                    key = (platform["name"], number)
                    if key in existing:
                        raise RuntimeError("Duplicate Notion problem: " + str(key))
                    existing[key] = page
            if not response["has_more"]:
                break
            cursor = response["next_cursor"]
    return existing, queries


def page_updates(old, record):
    platform, number, title, level, date, url, code = record
    props = completion_updates(old, date)
    for name, value in (("코드 링크", code), ("문제 링크", url)):
        if old[name]["url"] != value:
            props[name] = {"url": value}
    if rich_value(old["동기화 키"]) != platform + ":" + number:
        props["동기화 키"] = rich(platform + ":" + number)
    if not old["난이도"]["rich_text"]:
        props["난이도"] = rich(level)
    return props


def create_page(source, record):
    platform, number, title, level, date, url, code = record
    props = {"코드 링크": {"url": code}, "문제 링크": {"url": url},
             "동기화 키": rich(platform + ":" + number),
             "문제명": {"title": [{"text": {"content": title}}]},
             "문제 번호": rich(number), "플랫폼": {"select": {"name": platform}},
             "난이도": rich(level), "풀이일": {"date": {"start": date}},
             "상태": {"select": {"name": "완료"}},
             "복습일": {"date": {"start": next_review(date)}},
             "독립 풀이": {"select": {"name": "미확인"}}}
    children = [{"object":"block","type":"heading_2","heading_2":{"rich_text":[{"type":"text","text":{"content":heading}}]}} for heading in
        ("문제 이해","나의 접근 방법","제출 코드 (상단 코드 링크 참고)","오답 및 개선","핵심 개념 및 해설","복습 기록")]
    api("POST", "pages", {"parent": {"type": "data_source_id", "data_source_id": source},
                         "properties": props, "children": children})


def sync(source, records, full=False):
    if not records:
        return {"queries": 0, "updated": 0, "created": 0, "unchanged": 0}
    existing, queries = existing_pages(source, None if full else list(records))
    stats = {"queries": queries, "updated": 0, "created": 0, "unchanged": 0}
    for key, record in records.items():
        page = existing.get(key)
        if page:
            props = page_updates(page["properties"], record)
            if props:
                api("PATCH", "pages/" + page["id"], {"properties": props})
                stats["updated"] += 1
            else:
                stats["unchanged"] += 1
        else:
            create_page(source, record)
            stats["created"] += 1
    return stats


def main():
    mode = os.getenv("SYNC_MODE", "full")
    if mode not in ("full", "incremental"):
        raise ValueError("Invalid SYNC_MODE")
    dirs = None
    deployment = False
    if mode == "incremental":
        head = git("rev-parse", "HEAD").decode().strip()
        base = success_base(head)
        replay = os.getenv("REPLAY_FROM", "").strip()
        if replay:
            if not ancestor(replay, head):
                raise ValueError("Replay base must be an ancestor commit SHA of main")
            # Replay can widen, never narrow, the normal recovery range.
            if base and ancestor(replay, base):
                base = replay
        if base:
            dirs = changed_dirs(base, head)
            print(f"Incremental range: {base}..{head}; changed directories={len(dirs)}")
            # Changes to the synchronizer itself require a full reconciliation:
            # older records may need repairs under the new rules.
            deployment = bool(git("diff", "--name-only", base, head, "--",
                                  "scripts/notion_sync.py", ".github/workflows/notion-sync.yml"))
            if deployment:
                print("Synchronizer changed; full reconciliation and live targeted replay")
                dirs = None
        else:
            print("No usable successful checkpoint; full reconciliation")
    records = selected_records(dirs)
    print(f"Mode={'full' if dirs is None else 'incremental'}; selected={len(records)}")
    if os.getenv("DRY_RUN") == "1":
        return
    started = time.monotonic()
    source = os.environ["NOTION_DATA_SOURCE_ID"]
    stats = sync(source, records, full=dirs is None)
    print("Sync result:", json.dumps(stats), f"elapsed={time.monotonic()-started:.2f}s")
    if deployment and records:
        # Replay one real, already reconciled submission through the exact
        # incremental path. No synthetic problem or study data is inserted.
        key = max(records, key=lambda item: records[item][4])
        replay_started = time.monotonic()
        replay_stats = sync(source, {key: records[key]})
        print(f"Deployment replay {key[0]}:{key[1]}:", json.dumps(replay_stats),
              f"elapsed={time.monotonic()-replay_started:.2f}s")
        if replay_stats["created"] or replay_stats["updated"] or replay_stats["unchanged"] != 1:
            raise RuntimeError("Deployment replay was not idempotent; inspect Notion data")


if __name__ == "__main__":
    main()
