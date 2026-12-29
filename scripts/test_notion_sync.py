import unittest
import os, tempfile, subprocess, json, io
from pathlib import Path
from unittest.mock import patch
import notion_sync as ns
from notion_sync import completion_updates, next_review

def old(date=None, status="학습 예정", review=None):
    return {"풀이일":{"date":{"start":date} if date else None},
            "상태":{"select":{"name":status}},
            "복습일":{"date":{"start":review} if review else None}}

class StudyTest(unittest.TestCase):
    def test_first(self):
        r=completion_updates(old(),"2026-12-28")
        self.assertEqual(r["상태"]["select"]["name"],"완료")
        self.assertEqual(r["복습일"]["date"]["start"],"2026-12-29")
    def test_repeat(self):
        self.assertEqual(completion_updates(old("2026-12-28"),"2026-12-28"),{})
    def test_manual_review(self):
        r=completion_updates(old("2026-12-27","복습 필요","2027-01-05"),"2026-12-28")
        self.assertNotIn("상태",r)
        self.assertNotIn("복습일",r)
    def test_year(self):
        self.assertEqual(next_review("2026-12-31"),"2027-01-01")
    def test_old(self):
        self.assertEqual(completion_updates(old("2026-12-28"),"2026-12-27"),{})

RECORD = ("백준", "2557", "Hello World", "Bronze V", "2026-12-29",
          "https://www.acmicpc.net/problem/2557", "https://github.com/example/code")
KEY = RECORD[:2]


def page(date=None, status="학습 예정", review=None):
    props = old(date, status, review)
    props.update({"문제 번호": ns.rich("2557"), "플랫폼": {"select": {"name": "백준"}},
                  "코드 링크": {"url": RECORD[6]}, "문제 링크": {"url": RECORD[5]},
                  "동기화 키": ns.rich("백준:2557"), "난이도": ns.rich("Bronze V"),
                  "예정일": {"date": {"start": "2026-12-28"}}})
    return {"id": "existing", "properties": props}


def response(*pages, cursor=None):
    return {"results": list(pages), "has_more": cursor is not None, "next_cursor": cursor}


class IncrementalTest(unittest.TestCase):
    def test_no_candidates_no_api(self):
        with patch.object(ns, "api") as api:
            self.assertEqual(ns.sync("source", {})["queries"], 0)
            api.assert_not_called()

    def test_real_submission_updates_existing_without_schedule(self):
        with patch.object(ns, "api", side_effect=[response(page()), {}]) as api:
            stats = ns.sync("source", {KEY: RECORD})
        self.assertEqual(stats, {"queries": 1, "updated": 1, "created": 0, "unchanged": 0})
        self.assertEqual(api.call_args_list[0].args[2]["filter"], ns.problem_filter([KEY]))
        method, url, body = api.call_args_list[1].args
        self.assertEqual((method, url), ("PATCH", "pages/existing"))
        self.assertEqual(set(body["properties"]), {"풀이일", "복습일", "상태"})
        self.assertEqual(body["properties"]["복습일"]["date"]["start"], "2026-12-30")

    def test_idempotent_replay_preserves_manual_status_and_review(self):
        with patch.object(ns, "api", return_value=response(page("2026-12-29", "복습 필요", "2027-01-05"))) as api:
            result = ns.sync("source", {KEY: RECORD})
        self.assertEqual(result["unchanged"], 1)
        self.assertEqual(api.call_count, 1)

    def test_new_problem_creates_one_with_headings(self):
        with patch.object(ns, "api", side_effect=[response(), {}]) as api:
            result = ns.sync("source", {KEY: RECORD})
        self.assertEqual(result["created"], 1)
        method, path, body = api.call_args.args
        self.assertEqual((method, path), ("POST", "pages"))
        self.assertEqual(len(body["children"]), 6)
        self.assertEqual(body["properties"]["상태"]["select"]["name"], "완료")

    def test_full_reconciliation_paginates_and_skips_unchanged(self):
        with patch.object(ns, "api", side_effect=[response(cursor="next"), response(page("2026-12-29"))]) as api:
            result = ns.sync("source", {KEY: RECORD}, full=True)
        self.assertEqual(result["queries"], 2)
        self.assertEqual(result["unchanged"], 1)
        self.assertNotIn("filter", api.call_args_list[0].args[2])
        self.assertEqual(api.call_args_list[1].args[2]["start_cursor"], "next")

    def test_duplicate_stops_before_writes(self):
        with patch.object(ns, "api", return_value=response(page(), page())) as api:
            with self.assertRaises(RuntimeError):
                ns.sync("source", {KEY: RECORD})
        self.assertEqual(api.call_count, 1)

    def test_filter_batches(self):
        keys = [("백준", str(i)) for i in range(21)]
        with patch.object(ns, "api", return_value=response()) as api:
            found, queries = ns.existing_pages("source", keys)
        self.assertEqual((found, queries), ({}, 2))
        self.assertEqual(len(api.call_args_list[0].args[2]["filter"]["or"]), 20)

    def test_checkpoint_ignores_failed_cancelled_and_current(self):
        sha = "a"*40
        runs = [{"id": i, "head_branch": "main", "head_sha": sha, "event": "push", "conclusion": c}
                for i, c in [(1, "failure"), (2, "cancelled"), (3, "success"), (4, "success")]]
        env = {"GITHUB_API_URL": "https://example.test", "GITHUB_REPOSITORY": "x/y",
               "GH_TOKEN": "test", "GITHUB_RUN_ID": "3"}
        with patch.dict(os.environ, env), patch.object(ns, "urlopen", return_value=io.BytesIO(json.dumps({"workflow_runs": runs}).encode())), patch.object(ns, "ancestor", return_value=True) as ancestor:
            self.assertEqual(ns.success_base("head"), sha)
        ancestor.assert_called_once_with(sha, "head")

    def test_missing_checkpoint_full_fallback(self):
        with patch.dict(os.environ, {"SYNC_MODE": "incremental", "DRY_RUN": "1", "REPLAY_FROM": ""}), patch.object(ns, "git", return_value=b"head"), patch.object(ns, "success_base", return_value=None), patch.object(ns, "selected_records", return_value={}) as collect:
            ns.main()
        collect.assert_called_once_with(None)

    def test_deployment_reconciles_and_replays_real_record(self):
        env = {"SYNC_MODE": "incremental", "DRY_RUN": "0", "REPLAY_FROM": "",
               "NOTION_DATA_SOURCE_ID": "source"}
        stats = {"queries": 1, "updated": 0, "created": 0, "unchanged": 1}
        with patch.dict(os.environ, env), patch.object(ns, "git", side_effect=[b"head", b"scripts/notion_sync.py"]), patch.object(ns, "success_base", return_value="base"), patch.object(ns, "changed_dirs", return_value=set()), patch.object(ns, "selected_records", return_value={KEY: RECORD}) as collect, patch.object(ns, "sync", return_value=stats) as sync:
            ns.main()
        collect.assert_called_once_with(None)
        self.assertEqual(sync.call_args_list[0].kwargs, {"full": True})
        self.assertEqual(sync.call_args_list[1].args, ("source", {KEY: RECORD}))

    def test_normal_incremental_does_not_run_full(self):
        env = {"SYNC_MODE": "incremental", "DRY_RUN": "0", "REPLAY_FROM": "",
               "NOTION_DATA_SOURCE_ID": "source"}
        stats = {"queries": 1, "updated": 0, "created": 0, "unchanged": 1}
        with patch.dict(os.environ, env), patch.object(ns, "git", side_effect=[b"head", b""]), patch.object(ns, "success_base", return_value="base"), patch.object(ns, "changed_dirs", return_value={Path("백준/2557")}), patch.object(ns, "selected_records", return_value={KEY: RECORD}), patch.object(ns, "sync", return_value=stats) as sync:
            ns.main()
        sync.assert_called_once_with("source", {KEY: RECORD}, full=False)

    def test_git_diff_catches_multiple_pushes_and_unicode_paths(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                def git(*args):
                    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL).decode().strip()
                git("init")
                git("config", "user.email", "test@example.test")
                git("config", "user.name", "test")
                git("commit", "--allow-empty", "-m", "base")
                base = git("rev-parse", "HEAD")
                for number in (2557, 1000):
                    folder = Path(f"백준/Bronze/{number}. 문제")
                    folder.mkdir(parents=True)
                    (folder / "README.md").write_text(f"# [Bronze V] 문제 - {number}\n2026년 12월 29일", encoding="utf-8")
                    git("add", ".")
                    git("commit", "-m", str(number))
                head = git("rev-parse", "HEAD")
                dirs = ns.changed_dirs(base, head)
                self.assertEqual(len(dirs), 2)
                self.assertEqual(set(ns.selected_records(dirs)), {("백준", "2557"), ("백준", "1000")})
                self.assertEqual(ns.selected_records(ns.changed_dirs(head, head)), {})
                self.assertFalse(ns.ancestor("0"*40, head))
            finally:
                os.chdir(cwd)

    def test_programmers_requires_full_score(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                p = Path("프로그래머스/lv1/123. 문제/README.md")
                p.parent.mkdir(parents=True)
                p.write_text("# [level 1] 문제 - 123\n2026년 12월 29일\n합계: 90 / 100", encoding="utf-8")
                self.assertIsNone(ns.parse(p))
                p.write_text("# [level 1] 문제 - 123\n2026년 12월 29일\n합계: 100 / 100", encoding="utf-8")
                self.assertIsNotNone(ns.parse(p))
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
