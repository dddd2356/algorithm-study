import unittest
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

if __name__ == "__main__":
    unittest.main()
