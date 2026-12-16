import os
import unittest
import unittest.mock
from unittest.mock import patch

import yaml

from tracker import fetchers, gcc, notify

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCREENSHOT_COMPANIES = {
    # new centres
    "SEI", "Truist", "AssetMark", "Billtrust", "Charles Schwab", "Nationwide", "CIBC", "LPL Financial",
    "Zurich Insurance", "Western Union", "DoorDash", "Acumatica", "Proofpoint", "Theom", "Redwood Software",
    "Visualfabriq", "Itineris", "Regeneron", "Lonza", "Cohere Health", "Mars", "HEINEKEN", "L'Oreal",
    "ArcelorMittal", "BASF", "Southwest Airlines",
    # expanding
    "SplashBI", "RSM US", "Backbase", "InvoiceCloud", "Syneos Health", "MSD", "Amgen", "Blackbaud",
    "Octave Intelligence", "HSBC", "Voya Financial", "T-Mobile", "isolved", "Candescent", "Vanguard",
    "Sanofi", "UBS", "Nasuni",
    # notable developments
    "JLL",
}


class TrackerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as stream:
            cls.g = yaml.safe_load(stream)["gcc"]

    def test_companies_are_exactly_those_in_the_screenshot(self):
        names = [c["name"] for c in self.g["companies"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), SCREENSHOT_COMPANIES)

    def test_every_company_has_a_supported_source(self):
        required = {"workday": {"tenant", "wd", "site"}, "greenhouse": {"id"}, "smartrecruiters": {"id"},
                    "talentbrew": {"base", "org"}, "workable": {"id"}, "recruitee": {"id"}, "manual": set()}
        for c in self.g["companies"]:
            with self.subTest(company=c["name"]):
                self.assertIn(c["source"], required)
                self.assertTrue(required[c["source"]] <= set(c))

    def test_experience_reads_main_requirement_from_real_posting_phrasing(self):
        cases = [
            ("8+ years of experience in data engineering. After 50 years in business, SEI", "near"),
            ("established the industry more than 40 years ago. Bachelor's degree and 5 to 8 years of IT", None),
            ("Certifications 9 to 12 years of Computer Science, IT or related field", "senior"),
            ("Master's degree and 11+ years' experience Or Bachelor's degree and 12+ years' experience", "senior"),
            ("Diploma and 10 to 12 years of experience OR Bachelor's and 6 to 8 years of experience", None),
            ("Minimum 8 years of relevant work experience, with at least 4 years in design", "near"),
            ("5+ years overall; 3+ years with SQL. Over the past 5 years, we have worked", None),
            ("10 Predefined Holidays and 2 Floating Holidays in a year", None),
            ("12 to 17 years of work experience", "senior"),
        ]
        for text, level in cases:
            with self.subTest(text=text):
                self.assertEqual(gcc.seniority(gcc.experience(text), self.g), level)

    def test_titles_cover_analytics_but_not_unrelated_data_roles(self):
        self.assertTrue(gcc.title_ok("Associate Director, Data Strategy and Governance", self.g))
        self.assertTrue(gcc.title_ok("Specialist-BI Architect", self.g))
        self.assertFalse(gcc.title_ok("Safety Data Coordinator", self.g))
        self.assertFalse(gcc.title_ok("Career Opportunities - Data Centre Projects", self.g))

    def test_run_reports_new_senior_roles_and_skips_manual_companies(self):
        cfg = {"gcc": {**self.g, "companies": [
            {"name": "Acme", "source": "workday"}, {"name": "Manual Co", "source": "manual"}]}}

        def fake_scan(c, g, known):
            return [dict(company="Acme", id="a1", title="Data Engineering Lead", location="Hyderabad",
                         url="https://x/a1", years=(12, None)),
                    dict(company="Acme", id="a2", title="Data Engineer", location="Hyderabad",
                         url="https://x/a2", years=(3, 5))], 5

        with patch.object(gcc, "load_json", return_value={}):
            open_jobs, errors, manual, summary, known = gcc.run(cfg, scan=fake_scan)
        self.assertEqual([j["id"] for j in open_jobs], ["a1"])
        self.assertEqual(manual, ["Manual Co"])
        self.assertEqual(summary, [("Acme", 5, 2, 1)])
        text, total, new = gcc.report(open_jobs, errors, manual, summary, self.g)
        self.assertEqual((total, new), (1, 1))
        self.assertIn("NEW Data Engineering Lead - Acme", text)
        self.assertIn("12+ yrs", text)

    def test_workday_details_reads_all_locations_and_description(self):
        url = "https://amgen.wd1.myworkdayjobs.com/Careers/job/India---Hyderabad/Data-Engineer_R-1"
        payload = {"jobPostingInfo": {"location": "India - Hyderabad", "additionalLocations": ["India - Pune"],
                                      "jobDescription": "<p>10+ years of experience</p>"}}
        with patch.object(fetchers, "_get", return_value=payload) as get:
            location, description = fetchers.workday_details(url)
        get.assert_called_once_with("https://amgen.wd1.myworkdayjobs.com/wday/cxs/amgen/Careers"
                                    "/job/India---Hyderabad/Data-Engineer_R-1")
        self.assertEqual(location, "India - Hyderabad; India - Pune")
        self.assertEqual(description, "10+ years of experience")

    def test_requests_retry_after_rate_limit_then_succeed(self):
        limited, ok = unittest.mock.Mock(status_code=429, headers={"Retry-After": "7"}), \
            unittest.mock.Mock(status_code=200, headers={})
        ok.json.return_value = {"total": 1}
        sleeps = []
        with patch.object(fetchers.requests, "request", side_effect=[limited, limited, ok]) as req:
            r = fetchers._request("POST", "https://acme.wd1.myworkdayjobs.com/x", sleep=sleeps.append)
        self.assertEqual(r.json(), {"total": 1})
        self.assertEqual(req.call_count, 3)
        self.assertEqual(sleeps, [7, 7])

    def test_requests_give_up_after_max_attempts(self):
        limited = unittest.mock.Mock(status_code=429, headers={})
        limited.raise_for_status.side_effect = fetchers.requests.HTTPError("429")
        with patch.object(fetchers.requests, "request", return_value=limited) as req:
            with self.assertRaises(fetchers.requests.HTTPError):
                fetchers._request("GET", "https://example.test", sleep=lambda s: None)
        self.assertEqual(req.call_count, fetchers.MAX_ATTEMPTS)

    def test_run_keeps_config_order_and_does_not_cache_unread_descriptions(self):
        cfg = {"gcc": {**self.g, "companies": [
            {"name": "W1", "source": "workday"}, {"name": "G1", "source": "greenhouse"},
            {"name": "W2", "source": "workday"}]}}

        def fake_scan(c, g, known):
            job = dict(company=c["name"], id=f"{c['name']}-1", title="Data Lead", location="Hyderabad",
                       url="https://x", years=None)
            if c["name"] == "W2":
                job["detail_failed"] = True
            return [job], 1

        with patch.object(gcc, "load_json", return_value={}):
            _, errors, _, summary, known = gcc.run(cfg, scan=fake_scan)
        self.assertEqual([s[0] for s in summary], ["W1", "G1", "W2"])
        self.assertIn("years", known["W1-1"])
        self.assertNotIn("years", known["W2-1"])
        self.assertTrue(any("W2: 1 job descriptions" in e for e in errors))

    def test_refused_workday_companies_get_a_pause_and_a_second_try(self):
        cfg = {"gcc": {**self.g, "workday_max_pauses": 1, "workday_cooldown_minutes": 10,
                       "companies": [{"name": f"W{i}", "source": "workday"} for i in range(5)]}}
        calls, pauses = [], []

        def limited_scan(c, g, known):
            calls.append(c["name"])
            raise fetchers.requests.HTTPError("429 Client Error: Too Many Requests")

        with patch.object(gcc, "load_json", return_value={}), patch.object(gcc, "PAUSE", pauses.append):
            _, errors, _, _, _ = gcc.run(cfg, scan=limited_scan)
        # 3 refusals -> one 10-minute pause; 3 more -> pauses used up, Workday left alone.
        self.assertEqual(calls, ["W0", "W1", "W2", "W3", "W4", "W0"])
        self.assertEqual(pauses, [600])
        self.assertEqual(len(errors), 5)
        self.assertTrue(all("429" in e for e in errors))

    def test_workday_company_that_recovers_on_second_try_is_reported(self):
        cfg = {"gcc": {**self.g, "companies": [{"name": "W0", "source": "workday"},
                                               {"name": "W1", "source": "workday"}]}}
        tries = []

        def flaky_scan(c, g, known):
            tries.append(c["name"])
            if tries.count("W0") == 1 and c["name"] == "W0":
                raise fetchers.requests.HTTPError("429 Client Error: Too Many Requests")
            return [], 3

        with patch.object(gcc, "load_json", return_value={}), patch.object(gcc, "PAUSE", lambda s: None):
            _, errors, _, summary, _ = gcc.run(cfg, scan=flaky_scan)
        self.assertEqual(tries, ["W0", "W1", "W0"])
        self.assertEqual(errors, [])
        self.assertEqual([s[0] for s in summary], ["W0", "W1"])

    def test_email_lists_every_open_role_with_new_ones_first(self):
        jobs = [dict(company="B", title="Old Lead", years=(10, None), location="Hyderabad",
                     url="u1", first_seen="2026-01-01", level="senior"),
                dict(company="A", title="New Lead", years=(12, None), location="Hyderabad",
                     url="u2", first_seen=gcc.TODAY, level="senior")]
        text, total, new = gcc.report(jobs, [], [], [], self.g)
        self.assertEqual((total, new), (2, 1))
        self.assertIn("complete list", text)
        self.assertLess(text.index("1. NEW New Lead - A"), text.index("2. Old Lead - B"))

    def test_companies_are_skipped_once_the_time_budget_is_used(self):
        cfg = {"gcc": {**self.g, "companies": [{"name": "W0", "source": "workday"}]}}
        with patch.object(gcc, "load_json", return_value={}), \
                patch.object(gcc, "out_of_time", return_value=True):
            _, errors, _, _, _ = gcc.run(cfg, scan=lambda c, g, k: self.fail("should not scan"))
        self.assertTrue(any("time limit" in e for e in errors))

    def test_email_goes_to_configured_recipient(self):
        env = {"EMAIL_USER": "sender@example.test", "EMAIL_APP_PASSWORD": "x", "EMAIL_TO": "me@example.test"}
        with patch.dict(os.environ, env, clear=True), patch.object(notify.smtplib, "SMTP_SSL") as smtp:
            notify.send_email("subject", "body")
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["To"], "me@example.test")

    def test_email_fails_clearly_when_configuration_is_missing(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "EMAIL_USER"):
                notify.send_email("subject", "body")


if __name__ == "__main__":
    unittest.main()
