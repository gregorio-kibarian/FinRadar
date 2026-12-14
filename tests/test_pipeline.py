"""Offline tests for the FinRadar pipeline (standard library unittest, no network).

Run: python3 -m unittest discover -s tests -v
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import ats  # noqa: E402
import common  # noqa: E402
import roles  # noqa: E402
import sources  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ ATS detection
class DetectTest(unittest.TestCase):
    CASES = {
        "https://job-boards.greenhouse.io/janestreet/jobs/8631912002": ("greenhouse", "janestreet"),
        "https://job-boards.eu.greenhouse.io/mangroup/jobs/4241558101": ("greenhouse", "eu:mangroup"),
        "<script src='https://boards.greenhouse.io/embed/job_board/js?for=acme'></script>": ("greenhouse", "acme"),
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true": ("greenhouse", "acme"),
        "https://jobs.lever.co/wintermute-trading/28c7e15f": ("lever", "wintermute-trading"),
        "https://jobs.eu.lever.co/acme/123": ("lever", "eu:acme"),
        "https://jobs.ashbyhq.com/old-mission-capital/78e4/application?embed=true": ("ashby", "old-mission-capital"),
        "https://apply.workable.com/capula-investment-management-ltd/j/88F2A24444/apply": ("workable", "capula-investment-management-ltd"),
        "https://acme.jobs.personio.de/job/123": ("personio", "acme"),
        "https://acme.recruitee.com/o/trader": ("recruitee", "acme"),
        "https://jobs.smartrecruiters.com/Vitol/744000096849188-early-careers": ("smartrecruiters", "Vitol"),
        "https://connellypartners.bamboohr.com/careers/223/": ("bamboohr", "connellypartners"),
        "https://acme.breezy.hr/p/123": ("breezy", "acme"),
        "https://citi.wd5.myworkdayjobs.com/2/job/London/Trader_26987141": ("workday", "citi.wd5.myworkdayjobs.com|citi|2"),
        "https://osv-cci.wd1.myworkdayjobs.com/en-US/CCICareers/job/Houston-TX/Analyst_R1332-1":
            ("workday", "osv-cci.wd1.myworkdayjobs.com|osv-cci|CCICareers"),
        "https://wd3.myworkdaysite.com/recruiting/brevanhoward/BH_ExternalCareers/job/London/x_R1":
            ("workday", "wd3.myworkdaysite.com|brevanhoward|BH_ExternalCareers"),
        "https://citi.wd5.myworkdayjobs.com/wday/cxs/citi/2/jobs": ("workday", "citi.wd5.myworkdayjobs.com|citi|2"),
        "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210774038":
            ("oracle", "jpmc.fa.oraclecloud.com|CX_1001"),
        "https://icbpjb.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/LazardProfessionalCareers/job/6606":
            ("oracle", "icbpjb.fa.ocs.oraclecloud.com|LazardProfessionalCareers"),
        "https://mlp.eightfold.ai/careers?domain=mlp.com&query=x": ("eightfold", "mlp|mlp.com"),
        "https://koch.avature.net/en_US/careers/JobDetail/192476": ("avature", "koch"),
        "https://careers-sig.icims.com/jobs/1695": ("icims", "careers-sig"),
    }

    def test_cases(self):
        for text, want in self.CASES.items():
            with self.subTest(text=text):
                self.assertEqual(ats.detect(text), want)

    def test_no_false_tokens(self):
        for text in ["https://boards.greenhouse.io/embed/job_app?token=7728630", "https://apply.workable.com/j/88F2",
                     "https://www.akunacapital.com/careers/job/6690496/?gh_jid=6690496", "https://example.com/careers"]:
            self.assertIsNone(ats.detect(text), text)

    def test_readable(self):
        self.assertTrue(ats.readable("greenhouse", "x"))
        self.assertFalse(ats.readable("eightfold", "mlp"))
        self.assertTrue(ats.readable("eightfold", "mlp|mlp.com"))
        self.assertFalse(ats.readable("icims", "careers-sig"))
        # an Eightfold page without the domain is still recognised (as not readable)
        self.assertEqual(ats.detect("https://mlp.eightfold.ai/careers/job/755930336205"), ("eightfold", "mlp"))

    def test_workday_helpers(self):
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        self.assertEqual(ats.workday_posted("Posted Today", now), "2026-12-14")
        self.assertEqual(ats.workday_posted("Posted Yesterday", now), "2026-12-13")
        self.assertEqual(ats.workday_posted("Posted 3 Days Ago", now), "2026-12-11")
        self.assertIsNone(ats.workday_posted("Posted 30+ Days Ago", now))
        self.assertEqual(ats.workday_job_id("/job/x/Analyst_R1332-1", []), "R1332-1")
        self.assertEqual(ats.workday_job_id("/job/x/Model-Analyst---Open-_PT-JR034170-2", []), "PT-JR034170-2")
        self.assertEqual(ats.workday_job_id("/job/x/Title", ["JR123"]), "JR123")

    def test_board_url(self):
        self.assertEqual(ats.board_url("greenhouse", "eu:mangroup"), "https://job-boards.eu.greenhouse.io/mangroup")
        self.assertEqual(ats.board_url("workday", "wd1.myworkdaysite.com|wf|WellsFargoJobs"),
                         "https://wd1.myworkdaysite.com/recruiting/wf/WellsFargoJobs")


# ------------------------------------------------------------------ fetchers (mocked HTTP)
class FetcherTest(unittest.TestCase):
    def test_greenhouse(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, fixture("greenhouse.json"))) as m:
            jobs = ats.greenhouse("acme")
        self.assertIn("boards-api.greenhouse.io/v1/boards/acme/jobs?content=true", m.call_args[0][0])
        self.assertEqual(len(jobs), 2)
        j = jobs[0]
        self.assertEqual((j["ats"], j["external_id"], j["title"]), ("greenhouse", "127817", "Quantitative Trader"))
        self.assertEqual(j["location"], "New York, NY")
        self.assertEqual(j["department"], "Trading")
        self.assertIn("trade options", j["description"])
        self.assertNotIn("<p>", j["description"])

    def test_greenhouse_eu_host(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, {"jobs": []})) as m:
            ats.greenhouse("eu:mangroup")
        self.assertTrue(m.call_args[0][0].startswith("https://boards-api.eu.greenhouse.io/v1/boards/mangroup/"))

    def test_http_error_raises(self):
        for name in ("greenhouse", "lever", "ashby", "workable", "recruitee", "smartrecruiters", "bamboohr", "breezy",
                     "oracle"):
            with self.subTest(name), mock.patch.object(ats, "fetch_json", return_value=(404, None)):
                with self.assertRaises(RuntimeError):
                    ats.FETCHERS[name]("acme|x" if name == "oracle" else "acme")
        with mock.patch.object(ats, "post_json", return_value=(403, None)):
            with self.assertRaises(RuntimeError):
                ats.workday("h.wd1.myworkdayjobs.com|t|s")

    def test_unexpected_shape_raises(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, {"unexpected": True})):
            with self.assertRaises(RuntimeError):
                ats.greenhouse("acme")

    def test_lever(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, fixture("lever.json"))) as m:
            jobs = ats.lever("eu:acme")
        self.assertTrue(m.call_args[0][0].startswith("https://api.eu.lever.co/v0/postings/acme"))
        self.assertEqual(jobs[0]["title"], "Power Trader")
        self.assertEqual(jobs[0]["remote"], "hybrid")
        self.assertEqual(jobs[0]["posted_at"], "2026-12-10T12:00:00+00:00")

    def test_ashby(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, fixture("ashby.json"))):
            jobs = ats.ashby("acme")
        self.assertEqual([j["title"] for j in jobs], ["Quant Researcher"])  # unlisted role dropped
        self.assertEqual(jobs[0]["remote"], "remote")

    def test_workable(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, fixture("workable.json"))):
            jobs = ats.workable("acme")
        self.assertEqual((jobs[0]["external_id"], jobs[0]["location"]), ("ABC123", "London, United Kingdom"))

    def test_personio(self):
        xml = (FIX / "personio.xml").read_text()
        with mock.patch.object(ats, "fetch", return_value=(200, "u", xml)):
            jobs = ats.personio("acme")
        self.assertEqual(jobs[0]["title"], "Energy Trader")
        self.assertEqual(jobs[0]["url"], "https://acme.jobs.personio.de/job/1001")
        empty = '<?xml version="1.0" encoding="UTF-8"?><workzag-jobs></workzag-jobs>'
        with mock.patch.object(ats, "fetch", return_value=(200, "u", empty)):
            self.assertEqual(ats.personio("acme"), [])  # no open roles is not an error

    def test_recruitee(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, fixture("recruitee.json"))):
            jobs = ats.recruitee("acme")
        self.assertEqual(jobs[0]["url"], "https://acme.recruitee.com/o/gas-scheduler")

    def test_smartrecruiters_paginates(self):
        pages = fixture("smartrecruiters_pages.json")
        with mock.patch.object(ats, "fetch_json", side_effect=[(200, p) for p in pages]) as m:
            jobs = ats.smartrecruiters("Vitol")
        self.assertEqual(len(jobs), 102)
        self.assertEqual(m.call_count, 2)
        self.assertIn("offset=100", m.call_args_list[1][0][0])
        self.assertEqual(jobs[0]["url"], "https://jobs.smartrecruiters.com/Vitol/744000096849188")
        self.assertEqual(jobs[0]["location"], "London, GB")

    def test_bamboohr_and_breezy(self):
        with mock.patch.object(ats, "fetch_json", return_value=(200, fixture("bamboohr.json"))):
            self.assertEqual(ats.bamboohr("acme")[0]["url"], "https://acme.bamboohr.com/careers/42")
        with mock.patch.object(ats, "fetch_json", return_value=(200, fixture("breezy.json"))):
            self.assertEqual(ats.breezy("acme")[0]["department"], "Trading")

    def test_workday_paginates_with_first_page_total(self):
        pages = fixture("workday_pages.json")
        with mock.patch.object(ats, "post_json", side_effect=[(200, p) for p in pages]) as m:
            jobs = ats.workday("citi.wd5.myworkdayjobs.com|citi|2")
        self.assertEqual(m.call_count, 2)
        self.assertEqual(m.call_args_list[0][0][0], "https://citi.wd5.myworkdayjobs.com/wday/cxs/citi/2/jobs")
        self.assertEqual(m.call_args_list[1][0][1]["offset"], 20)
        self.assertEqual(len(jobs), 21)
        self.assertEqual(jobs[0]["external_id"], "citi:26987141")
        self.assertEqual(jobs[0]["url"], "https://citi.wd5.myworkdayjobs.com/2/job/London--United-Kingdom/Markets-Trader_26987141")

    def test_oracle(self):
        with mock.patch.object(ats, "fetch_json", side_effect=[(200, fixture("oracle.json"))]) as m:
            jobs = ats.oracle("jpmc.fa.oraclecloud.com|CX_1001")
        url = m.call_args[0][0]
        self.assertIn("/hcmRestApi/resources/latest/recruitingCEJobRequisitions?", url)
        self.assertIn("finder=findReqs;siteNumber=CX_1001,limit=25,offset=0", url)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["url"], "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210774038")
        self.assertEqual(jobs[0]["location"], "New York, NY, United States; London, United Kingdom")

    def test_oracle_falls_back_to_versioned_path(self):
        with mock.patch.object(ats, "fetch_json", side_effect=[(404, None), (200, fixture("oracle.json"))]) as m:
            ats.oracle("h.fa.us2.oraclecloud.com|CX_1")
        self.assertIn("/resources/11.13.18.05/", m.call_args_list[1][0][0])

    def test_eightfold(self):
        with mock.patch.object(ats, "fetch_json", side_effect=[(200, fixture("eightfold.json"))]):
            jobs = ats.eightfold("mlp|mlp.com")
        self.assertEqual(jobs[0]["title"], "Quantitative Researcher")
        self.assertEqual(jobs[0]["posted_at"], "2026-12-10T00:00:00+00:00")
        with self.assertRaises(RuntimeError):
            ats.eightfold("mlp")


# ------------------------------------------------------------------ role classification
class RolesTest(unittest.TestCase):
    CASES = [
        ("Quantitative Trader", "quant_trading", "mid"),
        ("Graduate Quantitative Researcher (PhD)", "quant_research", "entry"),
        ("Quantitative Developer - Python", "quant_dev", "mid"),
        ("Investment Banking Summer Analyst", "banking", "intern"),
        ("Markets - Sales and Trading - Summer Analyst", "trading", "intern"),
        ("xVA Trading - Fixed Income Division - Analyst/Associate", "trading", "entry"),
        ("Vice President, Equity Derivatives Structuring", "structuring", "senior"),
        ("Executive Director - Rates Sales", "sales", "executive"),
        ("Associate Director, Credit Research", "research", "senior"),
        ("LNG Originator", "sales", "mid"),
        ("Natural Gas Scheduler", "operations", "mid"),
        ("Market Risk Analyst - Power & Gas", "risk", "entry"),
        ("Software Engineer - Trading Systems", "software", "mid"),
        ("Trading Operations Analyst Graduate: 2027", "operations", "entry"),
        ("Human Resources Business Partner", "corporate", "unknown"),
        ("Compliance - Data Engineering - Software Engineering", "data", "unknown"),
        ("Portfolio Manager (Europe)", "investing", "mid"),
        ("Full Stack Senior Software Engineer (Baltimore, MD)", "software", "senior"),
        ("Assistant Vice President, Rates Trading", "trading", "mid"),
        ("Power BI Developer", "software", "mid"),
        ("LNG Analyst", "research", "entry"),
        ("Market Risk Analyst - Power & Gas", "risk", "entry"),
        ("Gas Scheduling Analyst", "operations", "entry"),
        ("Power Trading Analyst", "trading", "entry"),
    ]

    def test_families(self):
        for title, fam, lvl in self.CASES:
            with self.subTest(title=title):
                c = roles.classify(title)
                self.assertEqual((c["family"], c["seniority"]), (fam, lvl))

    def test_commodity_flag(self):
        self.assertTrue(roles.classify("Crude Oil Trader")["commodity"])
        self.assertTrue(roles.classify("Supply, Trading & Shipping Intern")["commodity"])
        self.assertFalse(roles.classify("Power BI Developer")["commodity"])
        self.assertFalse(roles.classify("Equity Sales Associate")["commodity"])

    def test_department_fallback(self):
        self.assertEqual(roles.classify("Analyst", "Investment Banking")["family"], "banking")
        self.assertEqual(roles.classify("Associate", "Global Markets")["family"], "trading")

    def test_sector_assignment(self):
        shell = {"sectors": {"commodities": "oil_major"}, "role_filter": "sector"}
        gs = {"sectors": {"ib": "bulge", "commodities": "broker_bank"}, "role_filter": "sector"}
        citadel = {"sectors": {"quant": "hedge_fund", "commodities": "fund"}, "role_filter": "all"}
        js = lambda comp, t: roles.job_sectors(comp, roles.classify(t))  # noqa: E731
        self.assertEqual(js(shell, "Scheduler"), ["commodities"])
        self.assertEqual(js(shell, "Plant Operations Technician"), [])
        self.assertEqual(js(shell, "Retail Sales Manager"), [])
        self.assertEqual(js(gs, "Commodities Sales Associate"), ["ib", "commodities"])
        self.assertEqual(js(gs, "Software Engineer"), [])
        self.assertEqual(js(gs, "Power Trader"), ["ib", "commodities"])
        self.assertEqual(js(citadel, "C++ Software Engineer"), ["quant"])
        self.assertEqual(js(citadel, "Natural Gas Trader"), ["quant", "commodities"])
        bank_quant = {"sectors": {"quant": "asset_manager"}, "role_filter": "sector"}
        self.assertEqual(js(bank_quant, "Quantitative Researcher"), ["quant"])
        self.assertEqual(js(bank_quant, "Data Analyst"), [])


# ------------------------------------------------------------------ sources
class SourcesTest(unittest.TestCase):
    def test_wikitext(self):
        cfg = sources.source_config()["wikipedia-list-of-investment-banks"]
        out = sources.parse_wikitext((FIX / "list_of_investment_banks.wikitext").read_text(), cfg, "w")
        names = {e["wikipedia"]: e for e in out}
        self.assertIn("JPMorgan_Chase", names)
        self.assertEqual(names["JPMorgan_Chase"]["category"], "global")
        self.assertEqual(names["Banca_Monte_dei_Paschi_di_Siena"]["category"], "regional")
        self.assertIn("MPS Capital Services", names["Banca_Monte_dei_Paschi_di_Siena"]["aliases"])
        self.assertEqual(names["Roth_Capital_Partners"]["name"], "Roth MKM")
        self.assertEqual(names["Roth_Capital_Partners"]["category"], "advisory")
        self.assertNotIn("Lehman_Brothers", names)          # defunct section skipped
        self.assertNotIn("New_York_City", names)            # second link of a table row ignored
        self.assertNotIn("London_Stock_Exchange_Group", names)  # prose links ignored
        self.assertEqual(names["Goldman_Sachs"]["category"], "global")

    def test_wikitext_defunct_tables_and_rows(self):
        cfg = {"sections": [{"match": "", "category": "global"}], "skip_sections": "see also"}
        page = ("== Firms ==\n{| class=wikitable\n! Firm !! Country\n|-\n| [[Jefferies Group|Jefferies]] || [[United States]]\n"
                "|-\n| [[Old Bank]] || acquired by [[Jefferies Group]] in 1999\n|}\n"
                "== Former firms ==\n{| class=wikitable\n! Firm !! Fate\n|-\n| [[Drexel Burnham Lambert]]\n| Bankrupt 1990\n|}\n"
                "* [[Kidder, Peabody & Co.]] (merged into [[PaineWebber]])\n* [[Houlihan Lokey]]\n")
        out = sources.parse_wikitext(page, cfg, "w")
        self.assertEqual([e["name"] for e in out], ["Jefferies", "Houlihan Lokey"])

    def test_wikitext_after_marker(self):
        cfg = sources.source_config()["wikipedia-boutique-investment-bank"]
        page = ("A boutique investment bank is a [[Investment banking|investment bank]]. Large boutique firms "
                "include [[Evercore]] and [[Lazard]].\n"
                "Boutique investment banks may be engaged in providing one or more of the following services:\n"
                "* Connecting clients. [[Mergers and acquisitions|Mergers and Acquisitions]] [[Underwriting]]\n"
                "* Capital raising (e.g. [[private equity]] deals)\n"
                "The following is a partial list of notable boutique investment banks:\n"
                "{{div col|colwidth=20em}}\n* [[Allen & Company]]\n* [[Centerview Partners]]\n{{div col end}}\n"
                "[[Ducera Partners]] [[Evercore]]\n"
                "== References ==\n* [[Some Journal]]\n")
        out = sources.parse_wikitext(page, cfg, "b")
        self.assertEqual([e["name"] for e in out], ["Allen & Company", "Centerview Partners", "Ducera Partners", "Evercore"])
        self.assertTrue(all(e["category"] == "boutique" for e in out))
        # without the marker the page yields nothing rather than services
        self.assertEqual(sources.parse_wikitext(page.replace("partial list of notable", "few"), cfg, "b"), [])

    def test_kadoa(self):
        cfg = sources.source_config()["kadoa-quant-jobs"]
        out = {e["name"]: e for e in sources.parse_kadoa(fixture("kadoa_jobs.json"), cfg, "k")}
        self.assertEqual(out["Jane Street"]["evidence"], [("greenhouse", "janestreet")])
        self.assertEqual(out["Jane Street"]["category"], "prop")
        self.assertEqual(out["Citadel"]["website"], "https://www.citadel.com")
        self.assertTrue(out["BlackRock"]["diversified"])

    def test_yaml(self):
        text = 'name: "Akuna Capital"\nwebsite: "https://akunacapital.com/careers#careers"\nlocations: "Chicago"\nroles:\n  - role_type: "QD"\n    links:\n      - url: "https://job-boards.greenhouse.io/akuna/jobs/1"\n'
        e = sources.parse_company_yaml(text, {"default_category": "prop"}, "nu")
        self.assertEqual((e["name"], e["website"], e["location"]), ("Akuna Capital", "https://akunacapital.com", "Chicago"))
        self.assertEqual(e["evidence"], [("greenhouse", "akuna")])

    def test_newest_repo(self):
        repos = [{"name": "2025QuantInternships"}, {"name": "2027QuantInternships"}, {"name": "website"},
                 {"name": "2028QuantInternships", "archived": True}]
        self.assertEqual(sources.newest_repo(repos, r"^(\d{4})QuantInternships$"), "2027QuantInternships")
        self.assertIsNone(sources.newest_repo({"message": "rate limited"}, r"^(\d{4})QuantInternships$"))

    def test_directory(self):
        cfg = sources.source_config()["tradinginterview-energy-commodity-firms"]
        page = (FIX / "directory.html").read_text()
        out = sources.parse_directory(page, cfg, "https://www.tradinginterview.com/overview/", "t")
        names = [e["name"] for e in out]
        self.assertEqual(names, ["Castleton Commodities International (CCI)", "Vitol", "Marex"])
        self.assertEqual(out[0]["website"], "https://www.cci.com")
        self.assertIsNone(out[2]["website"])


# ------------------------------------------------------------------ Wikidata parsing
class WikidataTest(unittest.TestCase):
    def test_parse(self):
        import enrich_wikidata as ew
        ans = {"query": {"normalized": [{"from": "Goldman_Sachs", "to": "Goldman Sachs"}],
                         "redirects": [{"from": "Duff & Phelps", "to": "Kroll Inc."}],
                         "pages": [{"title": "Goldman Sachs", "pageprops": {"wikibase_item": "Q193326"}},
                                   {"title": "Kroll Inc.", "pageprops": {"wikibase_item": "Q5312983"}},
                                   {"title": "Nope", "missing": True}]}}
        got = ew.resolve_titles(ans, ["Goldman_Sachs", "Duff_&_Phelps", "Nope"])
        self.assertEqual(got, {"Goldman_Sachs": "Q193326", "Duff_&_Phelps": "Q5312983"})
        ent = fixture("wikidata_entity.json")
        p = ew.parse_company(ent)
        self.assertEqual(p["founded"], 1869)
        self.assertEqual(p["hq_item"], "Q60")          # preferred, current HQ wins over the ended one
        self.assertEqual(p["website"], "https://www.goldmansachs.com/")
        self.assertEqual((p["employees"], p["employees_as_of"]), (46500, 2024))
        self.assertTrue(p["listed"])
        self.assertEqual(ew.year_of({"time": "+1999-00-00T00:00:00Z", "precision": 9}), 1999)
        self.assertIsNone(ew.year_of({"time": "+1900-00-00T00:00:00Z", "precision": 7}))


# ------------------------------------------------------------------ fetch_jobs diff (new / closed / errors)
class FetchJobsDiffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "data").mkdir()
        companies = [
            {"id": "acme", "name": "Acme Trading", "sectors": {"quant": "prop"}, "role_filter": "all",
             "careers_status": "ats", "ats": {"type": "greenhouse", "token": "acme"}, "status": "active"},
            {"id": "bigbank", "name": "Big Bank", "sectors": {"ib": "bulge"}, "role_filter": "sector",
             "careers_status": "ats", "ats": {"type": "workday", "token": "h.wd1.myworkdayjobs.com|bb|ext"},
             "status": "active"},
        ]
        (self.tmp / "data" / "companies.json").write_text(json.dumps(companies))
        self.patches = [mock.patch.object(common, "DATA", self.tmp / "data")]
        for p in self.patches:
            p.start()
        import fetch_jobs
        import importlib
        importlib.reload(fetch_jobs)
        self.fj = fetch_jobs
        self.fj.DATA = self.tmp / "data"

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp)

    def run_with(self, boards):
        def fake(ats_, token):
            v = boards[ats_]
            if isinstance(v, Exception):
                raise v
            return [ats._job(ats_, i, t, f"https://x/{i}") for i, t in v]
        with mock.patch.object(self.fj, "fetch_board", side_effect=fake):
            self.fj.main()
        return (json.loads((self.tmp / "data" / "jobs.json").read_text()),
                json.loads((self.tmp / "data" / "jobs_closed.json").read_text()))

    def test_baseline_then_new_closed_and_errors(self):
        jobs, closed = self.run_with({"greenhouse": [(1, "Quantitative Trader"), (2, "Office Manager")],
                                      "workday": [(10, "Investment Banking Analyst"), (11, "Branch Teller")]})
        self.assertEqual({j["title"] for j in jobs}, {"Quantitative Trader", "Office Manager", "Investment Banking Analyst"})
        self.assertTrue(all(j["baseline"] for j in jobs))            # first run is a baseline
        self.assertEqual(closed, [])
        ib = next(j for j in jobs if j["company_id"] == "bigbank")
        self.assertEqual(ib["sectors"], ["ib"])

        # day 2: one quant role closed, one new; the bank board errors -> its roles are kept
        jobs, closed = self.run_with({"greenhouse": [(1, "Quantitative Trader"), (3, "Quant Researcher")],
                                      "workday": RuntimeError("workday: HTTP 503")})
        titles = {j["title"]: j for j in jobs}
        self.assertIn("Investment Banking Analyst", titles)            # kept on error
        self.assertFalse(titles["Quant Researcher"]["baseline"])      # new role, not baseline
        self.assertEqual([j["title"] for j in closed], ["Office Manager"])
        self.assertTrue(closed[0]["closed_at"])
        runs = json.loads((self.tmp / "data" / "runs.json").read_text())
        self.assertEqual(runs[-1]["jobs_closed"], 1)
        self.assertEqual(len(runs[-1]["errors"]), 1)

        # day 3: the bank answers again and the analyst role is gone -> closed now
        jobs, closed = self.run_with({"greenhouse": [(1, "Quantitative Trader"), (3, "Quant Researcher")],
                                      "workday": [(11, "Branch Teller")]})
        self.assertEqual({j["title"] for j in closed}, {"Office Manager", "Investment Banking Analyst"})
        self.assertNotIn("Investment Banking Analyst", {j["title"] for j in jobs})

    def test_board_not_found_five_times_is_retired(self):
        ok = {"greenhouse": [(1, "Quantitative Trader")], "workday": [(10, "Investment Banking Analyst")]}
        self.run_with(ok)
        gone = dict(ok, workday=RuntimeError("workday: HTTP 404"))
        for day in range(4):
            jobs, closed = self.run_with(gone)
            self.assertIn("Investment Banking Analyst", {j["title"] for j in jobs})   # kept while unsure
        jobs, closed = self.run_with(gone)                                             # 5th "not found"
        self.assertNotIn("Investment Banking Analyst", {j["title"] for j in jobs})
        self.assertEqual([j["title"] for j in closed], ["Investment Banking Analyst"])
        bank = next(c for c in json.loads((self.tmp / "data" / "companies.json").read_text()) if c["id"] == "bigbank")
        self.assertIsNone(bank["ats"])
        self.assertIsNone(bank["careers_status"])
        self.assertEqual(bank["ats_retired"][0]["type"], "workday")
        # a server error never retires a board
        self.assertEqual(json.loads((self.tmp / "data" / "board_health.json").read_text()), {})


# ------------------------------------------------------------------ probe belongs()
class ProbeTest(unittest.TestCase):
    def test_belongs(self):
        import probe_ats
        c = {"id": "flow-traders", "name": "Flow Traders", "aliases": [], "website": "https://www.flowtraders.com",
             "sectors": {"quant": "prop"}}
        good = [ats._job("greenhouse", i, "Quantitative Trader", "https://job-boards.greenhouse.io/flowtraders/jobs/1",
                         description="At Flow Traders you trade ETFs with low latency systems.") for i in range(3)]
        other = [ats._job("greenhouse", i, "Nurse", "https://job-boards.greenhouse.io/flow/jobs/1",
                          description="Flow Traders hospital ward, patient care.") for i in range(3)]
        self.assertTrue(probe_ats.belongs(c, good))
        self.assertFalse(probe_ats.belongs(c, other))
        short = {"id": "imc", "name": "IMC", "aliases": [], "website": "https://www.imc.com", "sectors": {"quant": "prop"}}
        namesake = [ats._job("greenhouse", 1, "Trader", "https://x", description="IMC Companies trading desk market")]
        self.assertFalse(probe_ats.belongs(short, namesake))     # a 3-letter name alone is not enough
        owned = [ats._job("greenhouse", 1, "Trader", "https://www.imc.com/careers/1", description="options market")]
        self.assertTrue(probe_ats.belongs(short, owned))
        self.assertIn("flowtraders", probe_ats.tokens_for(c))


# ------------------------------------------------------------------ custom careers pages read by Claude (mocked)
class PageTextTest(unittest.TestCase):
    def test_links_kept_as_urls(self):
        from pagetext import page_to_text, stable_hash
        page = ('<html><head><script>var a = "<a href=x>";</script></head><body><h1>Open roles</h1><ul>'
                '<li><a href="/jobs/123?ref=a&amp;b=c"><span>Quantitative Trader</span></a> London</li>'
                '<li><a href="mailto:jobs@acme.com">Email us</a></li></ul><p>Updated 12 June 2026</p></body></html>')
        text, links = page_to_text(page, "https://acme.com/careers/")
        self.assertIn("Quantitative Trader <https://acme.com/jobs/123?ref=a&b=c> London", text)
        self.assertEqual(links, {"https://acme.com/jobs/123?ref=a&b=c"})
        self.assertNotIn("var a", text)
        self.assertEqual(stable_hash(text), stable_hash(text.replace("12 June", "19 June")))
        self.assertNotEqual(stable_hash(text), stable_hash(text.replace("Trader", "Researcher")))


class CareersLLMTest(unittest.TestCase):
    def test_read_page_keeps_only_real_links(self):
        import careers_llm
        from render import Rendered
        page = ("<h1>Careers at Acme Trading</h1>" + "<p>We are a proprietary trading firm. " * 10 +
                '</p><a href="/jobs/1">Quantitative Trader</a><a href="/jobs/2">Software Engineer</a>')
        answer = {"page_kind": "job_listings", "external_jobs_url": "", "jobs": [
            {"title": "Quantitative  Trader", "url": "https://acme.com/jobs/1", "location": "London", "department": "",
             "employment_type": "", "work_mode": "onsite"},
            {"title": "Quantitative Trader", "url": "https://acme.com/jobs/1", "location": "London", "department": "",
             "employment_type": "", "work_mode": "onsite"},
            {"title": "Software Engineer", "url": "https://invented.example/apply", "location": "", "department": "",
             "employment_type": "", "work_mode": "unknown"}]}
        c = {"id": "acme", "name": "Acme Trading", "sectors": {"quant": "prop"}}
        with mock.patch.object(careers_llm.llm, "structured", return_value=answer) as m:
            entry, upd = careers_llm.read_page(c, Rendered(200, "https://acme.com/careers", page, []))
        self.assertEqual(upd, {})
        self.assertIn("finance company (quantitative finance)", m.call_args[0][0])
        self.assertEqual([j["title"] for j in entry["jobs"]], ["Quantitative Trader", "Software Engineer"])
        self.assertEqual(entry["jobs"][0]["url"], "https://acme.com/jobs/1")
        self.assertEqual(entry["jobs"][1]["url"], "https://acme.com/careers")   # invented link replaced

    def test_external_board_switches_company(self):
        import careers_llm
        from render import Rendered
        page = "<p>" + "Join our desks in London and Chicago. " * 10 + '</p><a href="https://acme.com/all-jobs">All jobs</a>'
        answer = {"page_kind": "jobs_on_external_site", "external_jobs_url": "https://acme.com/all-jobs", "jobs": []}
        board_page = Rendered(200, "https://acme.com/all-jobs", "<div></div>",
                              ["https://boards-api.greenhouse.io/v1/boards/acmetrading/jobs"])
        c = {"id": "acme", "name": "Acme Trading", "sectors": {"quant": "prop"}}
        with mock.patch.object(careers_llm.llm, "structured", return_value=answer), \
             mock.patch.object(careers_llm, "get_page", return_value=board_page), \
             mock.patch.object(careers_llm, "verify", return_value=12):
            entry, upd = careers_llm.read_page(c, Rendered(200, "https://acme.com/careers", page, []))
        self.assertIsNone(entry)
        self.assertEqual(upd["ats"]["token"], "acmetrading")
        self.assertEqual(upd["careers_status"], "ats")
        c["ats_rejected"] = [{"type": "greenhouse", "token": "acmetrading", "reason": "namesake"}]
        with mock.patch.object(careers_llm, "verify", return_value=12):
            self.assertIsNone(careers_llm.board_in("https://boards-api.greenhouse.io/v1/boards/acmetrading/jobs", c))

    def test_api_request_shape(self):
        import llm
        reply = {"content": [{"type": "text", "text": "{\"careers_url\": \"\", \"confidence\": \"none\"}"}],
                 "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5}}
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key", "CLAUDE_BACKEND": "api"}), \
             mock.patch.object(llm, "fetch", return_value=(200, llm.API_URL, json.dumps(reply))) as m:
            out = llm.structured("system", "user", {"type": "object"}, max_tokens=100)
        self.assertEqual(out, {"careers_url": "", "confidence": "none"})
        body = json.loads(m.call_args.kwargs["data"])
        self.assertEqual(body["model"], "claude-haiku-5-5")
        self.assertEqual(body["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(m.call_args.kwargs["headers"]["anthropic-version"], "2023-06-01")


# ------------------------------------------------------------------ seed -> data/companies.json
class BuildSeedTest(unittest.TestCase):
    def test_rebuild_is_stable_and_respects_pipeline_changes(self):
        import importlib
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "seed").mkdir()
            (tmp / "data").mkdir()
            seed = [{"id": "acme", "name": "Acme", "sectors": {"quant": "prop"}, "city": "London", "country": "GBR",
                     "ats": {"type": "greenhouse", "token": "acme"}, "sources": ["curated"]}]
            (tmp / "seed" / "companies.json").write_text(json.dumps(seed))
            with mock.patch.object(common, "DATA", tmp / "data"), mock.patch.object(common, "SEED", tmp / "seed"):
                import build_seed
                importlib.reload(build_seed)
                build_seed.main()
                build_seed.main()
                c = json.loads((tmp / "data" / "companies.json").read_text())[0]
                self.assertNotIn("added_at", c)                     # seed companies are not "new"
                self.assertEqual(c["careers_status"], "ats")
                # the pipeline retires the board: a rebuild must not bring it back
                c.update(ats=None, careers_status=None)
                (tmp / "data" / "companies.json").write_text(json.dumps([c]))
                build_seed.main()
                c = json.loads((tmp / "data" / "companies.json").read_text())[0]
                self.assertIsNone(c["ats"])
                # a company added to the seed later is tagged New; a hand-rejected board is dropped
                seed.append({"id": "beta", "name": "Beta", "sectors": {"quant": "prop"},
                             "ats": {"type": "greenhouse", "token": "beta"}, "sources": ["curated"],
                             "ats_rejected": [{"type": "greenhouse", "token": "beta", "reason": "namesake"}]})
                (tmp / "seed" / "companies.json").write_text(json.dumps(seed))
                build_seed.main()
                b = next(x for x in json.loads((tmp / "data" / "companies.json").read_text()) if x["id"] == "beta")
                self.assertTrue(b["added_at"])
                self.assertIsNone(b["ats"])
        finally:
            shutil.rmtree(tmp)


# ------------------------------------------------------------------ curated seed and config
class SeedAndConfigTest(unittest.TestCase):
    """The hand-curated seed must be consistent with the config (the pipeline's own output is
    sanitised where it is written, so a surprising answer from a website never blocks the daily run)."""

    def test_seed_valid(self):
        seed = json.loads((ROOT / "seed" / "companies.json").read_text())
        cfg = json.loads((ROOT / "config" / "sectors.json").read_text())
        geo = json.loads((ROOT / "config" / "geo.json").read_text())
        ids = [c["id"] for c in seed]
        self.assertEqual(len(ids), len(set(ids)), "duplicate company ids")
        for c in seed:
            with self.subTest(c["id"]):
                self.assertTrue(c["sectors"])
                for s, cat in c["sectors"].items():
                    self.assertIn(cat, cfg["sectors"][s]["categories"])
                if c.get("country"):
                    self.assertIn(c["country"], geo["countries"])
                if c.get("city"):
                    self.assertIn(f"{c['city']}|{c['country']}", geo["cities"])
                for b in [c.get("ats")] + c.get("ats_extra", []):
                    if b:
                        self.assertIn(b["type"], ats.LABELS)
                        self.assertTrue(b["token"])
                for u in (c.get("website"), c.get("careers_url")):
                    if u:
                        self.assertRegex(u, r"^https://")

    def test_map_countries_have_names(self):
        geo = json.loads((ROOT / "config" / "geo.json").read_text())
        shapes = json.loads((ROOT / "data" / "countries.geojson").read_text())
        for f in shapes["features"]:
            self.assertIn(f["properties"]["a3"], geo["countries"])

    def test_sources_and_categories(self):
        cfg = json.loads((ROOT / "config" / "sectors.json").read_text())
        for key, src in sources.source_config().items():
            with self.subTest(key):
                if src.get("live"):
                    self.assertIn(src["kind"], sources.READERS)
                    self.assertIn(src["sector"], cfg["sectors"])
                    cats = cfg["sectors"][src["sector"]]["categories"]
                    for rule in src.get("sections", []):
                        self.assertIn(rule["category"], cats)
                    for v in src.get("types", {}).values():
                        self.assertIn(v, cats)
                    if src.get("default_category"):
                        self.assertIn(src["default_category"], cats)


if __name__ == "__main__":
    unittest.main()
