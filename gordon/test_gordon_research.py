import unittest
import pandas as pd
from gordon_research import simulate, paper_step, validate_rules, PAPER_RULE

class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.d=pd.DataFrame({"Open":[100,200,300,400],"Close":[100,200,300,400]},
                            index=pd.to_datetime(["2026-12-28","2026-12-29","2026-12-30","2026-12-31"]))
    def test_signal_never_fills_same_day(self):
        target=pd.Series([True,False,False,False],index=self.d.index)
        out=simulate(self.d,target,"2026-12-28","2026-12-31",0,0,False)
        self.assertEqual(out["fills"][0]["date"],"2026-12-29")
        self.assertEqual(out["fills"][1]["date"],"2026-12-30")
        self.assertEqual(out["equity_eur"],15000)
    def test_costs_reduce_equity(self):
        target=pd.Series(True,index=self.d.index)
        self.assertLess(simulate(self.d,target,"2026-12-29","2026-12-31",19,.004)["equity_eur"],
                        simulate(self.d,target,"2026-12-29","2026-12-31",0,0)["equity_eur"])
    def test_paper_only_after_logged_signal_and_never_backfill(self):
        prior={"status":"PENDING_NEXT_SESSION","observed_session":"2026-12-29",
               "observed_at":"2026-12-29T20:00:00+00:00","pending_target":True,
               "cash_eur":10000,"position_units":0,"equity_eur":10000,"fills":[]}
        first=paper_step(self.d.iloc[:3],prior,"2026-12-30","2026-12-30T20:00:00+00:00")
        self.assertEqual(first["fills"][0]["date"],"2026-12-30")
        self.assertEqual(first["fills"][0]["signal_date"],"2026-12-29")
        self.assertEqual(paper_step(self.d.iloc[:3],first,"2026-12-30","2026-12-30T21:00:00+00:00"),first)
        self.assertEqual(paper_step(self.d,prior,"2026-12-31","2026-12-31T20:00:00+00:00")["status"],"BLOCKED_GAP_OR_LATE_SIGNAL")
        first_observation=paper_step(self.d,None,"2026-12-31","2026-12-31T20:00:00+00:00")
        self.assertEqual(first_observation["fills"],[])
    def test_reject_arbitrary_experiment(self):
        with self.assertRaises(ValueError):
            validate_rules({"experiments":[{"id":"unsafe","kind":"exec","fast":2,"slow":3}]})
        self.assertEqual(validate_rules({"experiments":[PAPER_RULE]}),[PAPER_RULE])

if __name__=="__main__":unittest.main()
