import unittest, json, tempfile, subprocess
from pathlib import Path
import pandas as pd
import numpy as np
from gordon_research import (simulate, paper_step, validate_rules, PAPER_RULE,
    liquidity_at_signal, adjacent_session, session_time, aware_timestamp, dump, load_json, verified_previous_commit,
    paper_history, RECOVERY_FIELDS, RECOVERY_ROWS, RECOVERY_DATE, RECOVERY_OBSERVED_UTC)
from datetime import date

def mock_data():
    idx=pd.bdate_range('2026-11-02','2027-01-05').difference(pd.to_datetime(['2026-12-24','2026-12-25','2026-12-31','2027-01-01']))
    return pd.DataFrame({'Open':100.,'Close':100.,'Volume':20000.},index=idx)

def step(d,prior,day,obs=None,gen=None):
    if obs is None: obs=day+'T20:00:00+00:00'
    if gen is None: gen=day+'T18:00:00+00:00'
    return paper_step(d.loc[:day],prior,day,obs,gen,prior.get('observed_at') if prior else None)

class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.d=pd.DataFrame({"Open":[100,200,300,400],"Close":[100,200,300,400]},
                            index=pd.to_datetime(["2026-12-28","2026-12-29","2026-12-30","2026-12-31"]))
        self.m=mock_data()
        self.prior=step(self.m,None,'2026-12-29',obs='2026-12-30T00:58:19+00:00')
        self.prior['pending_target']=True
    def test_signal_never_fills_same_day(self):
        target=pd.Series([True,False,False,False],index=self.d.index)
        out=simulate(self.d,target,"2026-12-28","2026-12-31",0,0,False)
        self.assertEqual(out["fills"][0]["date"],"2026-12-29")
        self.assertEqual(out["fills"][1]["date"],"2026-12-30")
        self.assertEqual(out["equity_eur"],15000)
    def test_costs_reduce_equity(self):
        target=pd.Series(True,index=self.d.index)
        self.assertLess(simulate(self.d,target,"2026-12-29","2026-12-31",19,.004)["equity_eur"],simulate(self.d,target,"2026-12-29","2026-12-31",0,0)["equity_eur"])
    def test_midnight_and_restart(self):
        result=step(self.m,self.prior,'2026-12-30')
        self.assertEqual(len(result['fills']),1)
        self.assertEqual(result['fills'][0]['signal_date'],'2026-12-29')
        self.assertEqual(result['fills'][0]['date'],'2026-12-30')
        self.assertEqual(result['position_units'],99)
        self.assertAlmostEqual(result['cash_eur'],77.25)
        self.assertAlmostEqual(result['equity_eur'],9977.25)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'summary.json';dump(p,result)
            self.assertEqual(step(self.m,load_json(p),'2026-12-30',obs='2027-01-01T20:00:00+00:00'),result)
    def test_holiday_and_dst(self):
        self.assertEqual(adjacent_session(date(2026,12,30),1),date(2027,1,4))
        self.assertEqual(session_time(date(2027,1,4),9,4).astimezone(aware_timestamp('2027-01-04T00:00:00Z').tzinfo).hour,8)
        self.assertEqual(session_time(date(2027,7,5),9,4).astimezone(aware_timestamp('2027-07-05T00:00:00Z').tzinfo).hour,7)
    def test_late_exact_open(self):
        p={**self.prior,'observed_at':'2026-12-30T08:04:00+00:00'}
        r=step(self.m,p,'2026-12-30')
        self.assertEqual(r['fills'],[]);self.assertEqual(r['status'],'REARMED_NO_BACKFILL')
    def test_missing_or_late_persistence(self):
        for persisted in (None,'2026-12-30T08:04:00Z'):
            r=paper_step(self.m.loc[:'2026-12-30'],self.prior,'2026-12-30',
                         '2026-12-30T20:00:00Z','2026-12-30T18:00:00Z',persisted)
            self.assertEqual(r['fills'],[])
    def test_exact_persisted_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'summary.json';dump(p,self.prior)
            def git(*args):
                subprocess.run(['git','-C',tmp,*args],check=True,capture_output=True)
            git('init','-q');git('add','summary.json')
            git('-c','user.name=Mock','-c','user.email=mock@example.invalid','commit','-qm','mock snapshot')
            self.assertIsNotNone(verified_previous_commit(str(p)))
            p.write_text('{}')
            self.assertIsNone(verified_previous_commit(str(p)))
    def test_gap_and_recovery(self):
        r=step(self.m,self.prior,'2027-01-04')
        self.assertEqual(r['fills'],[]);self.assertEqual(len(r['missed_signals']),1)
        self.assertEqual(r['observed_session'],'2027-01-04')
        r['pending_target']=True
        self.assertEqual(len(step(self.m,r,'2027-01-05')['fills']),1)
    def test_missing_bar_even_if_one_fresh(self):
        d=self.m.drop(pd.Timestamp('2026-12-30'))
        self.assertEqual(step(d,self.prior,'2027-01-04')['fills'],[])
    def test_blocked_legacy_no_retrofill(self):
        p={**self.prior,'status':'BLOCKED_GAP_OR_LATE_SIGNAL'}
        p.pop('data_generated_at');p.pop('liquidity_at_signal')
        d=self.m
        r=step(d,p,'2026-12-30',obs='2027-01-01T21:40:00Z',gen='2026-12-31T22:04:30Z')
        self.assertEqual(r['status'],'REARMED_NO_BACKFILL');self.assertEqual(r['cash_eur'],10000)
        self.assertEqual(r['fills'],[]);self.assertTrue(r['liquidity_at_signal']['eligible'])
    def test_future_stale_and_naive(self):
        for obs,gen in [('2026-12-30T12:00:00Z','2026-12-30T18:00:00Z'),
                        ('2027-01-04T08:04:00Z','2026-12-30T18:00:00Z'),
                        ('2026-12-30T20:00:00','2026-12-30T18:00:00Z'),
                        ('2026-12-30T20:00:00Z','2026-12-29T18:00:00Z')]:
            r=step(self.m,self.prior,'2026-12-30',obs,gen)
            self.assertEqual(r['status'],'BLOCKED_MISSING_OR_STALE');self.assertEqual(r['fills'],[])
    def test_missing_zero_low_liquidity(self):
        for value in [np.nan,0,100]:
            d=self.m.copy();d.loc[:'2026-12-29','Volume']=value
            p=step(d,None,'2026-12-29');p['pending_target']=True
            self.assertFalse(p['liquidity_at_signal']['eligible'])
            self.assertEqual(step(d,p,'2026-12-30')['fills'],[])
        self.assertFalse(liquidity_at_signal(self.m.drop(pd.Timestamp('2026-12-28')),'2026-12-29')['eligible'])
    def test_no_fill_bar_volume_lookahead(self):
        d=self.m.copy();d.loc['2026-12-30','Volume']=0
        self.assertEqual(len(step(d,self.prior,'2026-12-30')['fills']),1)
    def test_liquidity_cap_and_preserve_positions(self):
        p={**self.prior,'pending_target':False,'position_units':250,'cash_eur':12.,'fills':[{'date':'2026-12-29'}]}
        r=step(self.m,p,'2026-12-30')
        self.assertEqual(r['position_units'],250);self.assertEqual(r['cash_eur'],12)
        self.assertEqual(r['fills'],p['fills'])
    def official_data(self,ticker):
        _,row,before,after=RECOVERY_ROWS[ticker]
        return pd.DataFrame([before,after],columns=RECOVERY_FIELDS,index=pd.to_datetime(['2026-12-17','2026-12-21'])).assign(Ticker=ticker)
    def test_paper_recovery_scope_and_generation(self):
        for ticker in RECOVERY_ROWS:
            d=self.official_data(ticker); original=d.copy(deep=True)
            recovered,gen,audit=paper_history(d,ticker,'2027-01-01T22:25:13Z')
            pd.testing.assert_frame_equal(d,original)
            self.assertEqual(len(recovered),len(d)+1)
            self.assertEqual(audit['action'],'PAPER_ONLY_INSERT')
            self.assertEqual(gen,RECOVERY_OBSERVED_UTC)
            self.assertEqual(list(recovered.loc[RECOVERY_DATE,RECOVERY_FIELDS]),list(RECOVERY_ROWS[ticker][1]))
            same,gen,audit=paper_history(recovered,ticker,'2027-01-04T20:00:00Z')
            self.assertEqual(audit['action'],'NATIVE_VERIFIED');self.assertEqual(len(same),len(recovered))
    def test_paper_recovery_conflicts_fail_closed(self):
        d=self.official_data('SWDA.MI'); d.loc['2026-12-17','Volume']+=1
        with self.assertRaises(ValueError):paper_history(d,'SWDA.MI','2027-01-01T22:25:13Z')
        d=self.official_data('SWDA.MI'); recovered,_,_=paper_history(d,'SWDA.MI','2027-01-01T22:25:13Z')
        recovered.loc[RECOVERY_DATE,'Close']+=.01
        with self.assertRaises(ValueError):paper_history(recovered,'SWDA.MI','2027-01-04T20:00:00Z')
    def test_reject_arbitrary_experiment(self):
        with self.assertRaises(ValueError):validate_rules({"experiments":[{"id":"unsafe","kind":"exec","fast":2,"slow":3}]})
        self.assertEqual(validate_rules({"experiments":[PAPER_RULE]}),[PAPER_RULE])

if __name__=="__main__":unittest.main()
