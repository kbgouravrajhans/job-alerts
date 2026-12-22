import copy, datetime as dt, unittest, urllib.error
import watch as w
NOW = dt.datetime(2026, 1, 5, 6, 0, tzinfo=w.UTC)
def job(i, title="Business Analyst", **k):
    return dict(dict(id=f"li:{i}", title=title, company="Acme", loc="Pune, India", age="3 minutes ago", posted="", src="LinkedIn", url=f"https://x/{i}"), **k)
def det(n=5, yrs=()):
    def f(j): j.update(applicants_n=n, applicants=str(n), years=list(yrs))
    return f
def run(state, found=(), details=det(), boards=(), now=NOW, muted=()):
    return w.check(state, list(boards), muted, now, lambda s: None, lambda q: copy.deepcopy(list(found)), details,
                   lambda b: (b["name"], copy.deepcopy(b["jobs"]), b.get("err")))
class T(unittest.TestCase):
    def test_titles(self):
        for t, k in {"Forward Deployed Engineer": "deploy", "AI Deployment Strategist": "deploy", "Supply Planner": "supply",
                     "Associate Analyst, Supply Chain": "supply", "Assistant Manager - Material Planning & Procurement": "supply",
                     "Founder’s Office Associate": "office", "Program Management Associate": "office", "Business Analyst": "analyst",
                     "Business Intelligence Analyst": "analyst", "Senior Business Analyst": None, "SAP Business Analyst": None,
                     "DATA ANALYST L3": None, "Category Manager - Business Operations": "category", "Senior Category Manager": "category",
                     "Category Operations Manager": "category", "Associate Category Manager": "category", "General Manager - Business": "category",
                     "General Manager - Business Development": None, "General Manager": None, "Visual Merchandiser": None, "Operations Manager": "supply",
                     "Category Sales Manager": None, "Associate Product Manager - Supply Chain (Logistics B2B)": "product", "Software Engineer": None, "HR Operations Executive": None, "Data Analyst Intern": None}.items():
            self.assertEqual(w.classify(t), k, t)
    def test_years(self):
        self.assertEqual(w.years_asked("1–2 years of experience in analytics"), [(1, 2)])
        self.assertEqual(w.years_asked("Minimum work experience of 3 to 5 years."), [(3, 5)])
        self.assertEqual(w.years_asked("For 90 years we have built trust"), [])
        for r, skip in (([(3, 5)], 1), ([(3, None)], 1), ([(2, 5)], 0), ([(1, 4)], 0), ([(4, None)], 1), ([(7, None), (1, None)], 1), ([], 0)):
            self.assertEqual(w.too_senior(r), bool(skip), r)
        for t, y in {"looking for 3 to 6 yrs as an FDE": [(3, 6)], "2–4 years at a high-growth startup": [(2, 4)], "Minimum 4 years in planning": [(4, None)],
                     "Our founders have 10+ years of experience": [], "for users above 11 years old, great experience": [], "3 years ago": [], "2.5 to 4 years of experience": [(2, 4)], "0.5-1.5 years experience": [(0, 1)]}.items():
            self.assertEqual(w.years_asked(t), y, t)
        self.assertEqual(w.years_asked("Nice team", "Data Analyst (5-8 yrs)"), [(5, 8)])
    def test_fit(self):
        for r, s in (([(0, 2)], "Good fit"), ([(1, 3)], "Good fit"), ([(1, None)], "Good fit"), ([(2, 5)], "Stretch"), ([(2, None), (1, None)], "Stretch")):
            m = w.message(dict(job(1), kind="analyst", years=r)); self.assertIn(s, m, r); self.assertEqual(("Good fit" in m) + ("Stretch" in m), 1)
        self.assertNotIn("(", w.message(dict(job(1), kind="analyst", years=[])).split("Experience:")[1])
    def test_applicants(self):
        self.assertEqual(w.applicants("Be among the first 25 applicants")[0], 0)
        self.assertEqual(w.applicants("Over 200 applicants")[0], 201)
        self.assertEqual(w.applicants("47 applicants"), (47, "47")); self.assertIsNone(w.applicants("nothing")[0])
    def test_alert_once(self):
        s = w.new_state(); self.assertEqual(len(run(s, [job(1)])[0]), 1); self.assertEqual(run(s, [job(1)])[0], [])
    def test_count_and_years_rules(self):
        self.assertEqual(len(run(w.new_state(), [job(1)], det(201))[0]), 1)
        self.assertEqual(run(w.new_state(), [job(1)], det(5, [(3, None)]))[0], [])
        a, i = run(w.new_state(), [job(1)], det(5, [(4, None)])); self.assertEqual((a, len(i["skipped"])), ([], 1))
        self.assertIn("Location: Pune, India", w.message(dict(job(1), kind="analyst"))); self.assertIn("city not given", w.message(dict(job(1, loc="India"), kind="analyst")))
        self.assertEqual(len(run(w.new_state(), [job(1)], det(5, [(1, 3)]))[0]), 1)
    def test_groups(self):
        for n, s in {0: "Under 25", 24: "Under 25", 25: "25 to 50", 50: "25 to 50", 51: "50 to 100", 100: "50 to 100", 101: "100 to 200",
                     200: "100 to 200 applicants (200)", 201: "could be 500+", 501: "Over 500 applicants", None: "not shown"}.items():
            self.assertIn(s, w.applicant_group(job(1, applicants_n=n)), n)
        self.assertIn("company site", w.applicant_group(dict(job(1), src="Company site")))
    def test_posted(self):
        self.assertEqual(w.posted_label(dict(posted="2026-12-22", age="3 minutes ago")), "Tue 22 Dec 2026 (3 minutes ago)")
        self.assertEqual(w.posted_label(dict(posted="2026-12-21T20:00:00+00:00")), "Tue 22 Dec 2026"); self.assertEqual(w.posted_label({}), "not shown")
    def test_skips(self):
        self.assertEqual(run(w.new_state(), [job(1, loc="London")])[0], []); self.assertEqual(run(w.new_state(), [job(1)], muted=["acme"])[0], [])
    def test_block_keeps_job_then_alerts(self):
        s = w.new_state()
        def blocked(j): raise urllib.error.HTTPError("u", 429, "slow", {}, None)
        a, i = run(s, [job(1)], blocked); self.assertEqual((a, i["linkedin"], len(s["pending"])), ([], "blocked", 1))
        a, i = run(s, [job(2)], now=NOW + dt.timedelta(minutes=5)); self.assertEqual((a, i["linkedin"]), ([], "paused"))
        a, i = run(s, [], now=NOW + dt.timedelta(minutes=11)); self.assertEqual([x["id"] for x in a], ["li:1"])
    def test_waits_only_so_long(self):
        s = w.new_state()
        def bad(j): raise TimeoutError
        run(s, [job(1)], bad); a, _ = run(s, [], bad, now=NOW + dt.timedelta(minutes=30))
        self.assertEqual(a[0]["applicants"], "couldn't check"); self.assertIn("not shown", w.message(a[0])); self.assertIn("couldn't check, open the post", w.message(a[0]))
    def test_boards_baseline(self):
        s = w.new_state(); j = lambda i: job(i, id=f"as:{i}", src="Company site", text="0-2 years experience")
        self.assertEqual(run(s, boards=[dict(name="A", jobs=[], err="Timeout")])[0], []); self.assertEqual(s["boards"], [])
        self.assertEqual(run(s, boards=[dict(name="A", jobs=[j(1)])])[0], [])
        a, _ = run(s, boards=[dict(name="A", jobs=[j(1), j(2)])]); self.assertEqual([x["id"] for x in a], ["as:2"])
    def test_outbox(self):
        s = w.new_state(); a = [dict(job(i), kind="analyst", years=[], applicants="3") for i in (1, 2)]
        self.assertEqual(w.send_all(s, a, "t", "c", {}, lambda *x: False, lambda n: None), 0); self.assertEqual(len(s["outbox"]), 2)
        self.assertEqual(w.send_all(s, [], "t", "c", {}, lambda *x: True, lambda n: None), 2); self.assertEqual(s["outbox"], [])
    def test_message_escapes(self):
        self.assertIn("R&amp;D &lt;b&gt;", w.message(dict(job(1, "R&D <b>"), kind="analyst")))
    def test_buttons(self):
        b = w.buttons_for(dict(job(1), kind="analyst"), {"analyst": "https://r"})
        self.assertEqual([x["text"] for x in b], ["Apply", "Open job", "Get resume"]); self.assertEqual(b[0]["callback_data"], "apply:li:1")
        self.assertEqual([x["text"] for x in w.buttons_for(dict(job(1), id="as:" + "x" * 70, kind="analyst"), {})], ["Open job"])
    def test_daily(self):
        s = w.new_state(); self.assertIsNone(w.daily_note(s, NOW, True, 1)); self.assertIsNone(w.daily_note(s, NOW, True, 1))
        self.assertIn("2 checks", w.daily_note(s, NOW + dt.timedelta(days=1), True, 0))
if __name__ == "__main__": unittest.main()
