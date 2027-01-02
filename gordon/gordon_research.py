#!/usr/bin/env python3
"""Read-only EOD research and shadow trading; no broker or AI dependency."""
import argparse, csv, hashlib, json, math, subprocess
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
import numpy as np
import pandas as pd

CAPITAL = 10_000.0  # hypothetical per independent sleeve, not user assets
WINDOWS = [("development_2022_23", "2022-01-01", "2023-12-31"),
           ("validation_2024_25", "2024-01-01", "2025-12-31"),
           ("retrospective_2026", "2026-01-01", "2026-12-28")]
PAPER_START = "2026-12-30"  # fixed before this session; no replay of earlier market opens
PAPER_TICKERS = ["SWDA.MI", "AGGH.MI", "SEME.MI"]
PAPER_RULE = {"id":"trend_50_200","kind":"ma","fast":50,"slow":200}
COSTS = {"base": (2.95, .002), "stress": (19.0, .004)}
LIMITATIONS = [
    "Yahoo Finance unadjusted price history; dividends, cash interest, corporate actions and taxes not included. Price-return screening, not verified total return.",
    "Open/close only: repaired High/Low are never used. Independent source reconciliation outstanding.",
    "Today's surviving ETF universe creates survivorship/selection bias; retrospective windows are not genuine forward tests.",
    "Costs are illustrative, not verified broker tariffs; no real orders, no portfolio advice.",
    "Independent EUR 10k sleeves, not a simultaneous financed multi-asset portfolio; benchmark is same-instrument buy-and-hold.",
    "Signal at daily close, fill only at subsequent session open. No same-bar trades."
]

def load_json(path): return json.loads(Path(path).read_text(encoding="utf-8"))
def dump(path, obj): Path(path).write_text(json.dumps(obj, indent=2, allow_nan=False)+"\n", encoding="utf-8")
def validate_rules(cfg):
    rules = cfg["experiments"]
    if not 1 <= len(rules) <= 24: raise ValueError("1-24 rules only")
    ids=set()
    for r in rules:
        if set(r)-{"id","kind","fast","slow","entry","exit"}: raise ValueError("Unknown rule field")
        if not isinstance(r["id"],str) or not r["id"].replace("_","").isalnum() or len(r["id"])>50 or r["id"] in ids: raise ValueError("Invalid/duplicate id")
        ids.add(r["id"]); k=r["kind"]
        if k not in {"ma","momentum","breakout","rsi"}: raise ValueError("Unknown kind")
        if k=="rsi":
            if not (isinstance(r["fast"],int) and 2<=r["fast"]<=60 and 0<r["entry"]<r["exit"]<100): raise ValueError("Invalid RSI")
        else:
            if not (isinstance(r["fast"],int) and isinstance(r["slow"],int) and 2<=r["fast"]<r["slow"]<=300): raise ValueError("Invalid lookbacks")
    return rules

def signal(close, rule):
    c=close.astype(float); k=rule["kind"]; f=rule["fast"]
    if k=="ma": return (c.rolling(f).mean()>c.rolling(rule["slow"]).mean()).fillna(False)
    if k=="momentum": return ((c/c.shift(f)>1)&(c/c.shift(rule["slow"])>1)).fillna(False)
    if k=="breakout":
        enter=c>c.shift(1).rolling(rule["slow"]).max(); leave=c<c.rolling(f).mean()
    else:
        d=c.diff(); up=d.clip(lower=0).ewm(alpha=1/f,adjust=False,min_periods=f).mean()
        down=(-d.clip(upper=0)).ewm(alpha=1/f,adjust=False,min_periods=f).mean()
        rr=100-100/(1+up/down.replace(0,np.nan))
        rr=rr.mask((down==0)&(up>0),100).mask((down==0)&(up==0),50)
        enter=rr<rule["entry"]; leave=rr>rule["exit"]
    state=False; states=[]
    for a,b in zip(enter,leave):
        if b: state=False
        elif a: state=True
        states.append(state)
    return pd.Series(states,index=c.index,dtype=bool)

def simulate(df, target, start, end, fee, drag, liquidate=True):
    """Fixed cash sleeve, complete units, no leverage. Target indexed at signal close."""
    mask=(df.index>=pd.Timestamp(start))&(df.index<=pd.Timestamp(end))
    want=target.shift(1,fill_value=False).loc[mask].to_numpy(dtype=bool)
    d=df.loc[mask]; dates=d.index; op=d.Open.to_numpy(); cl=d.Close.to_numpy()
    cash=CAPITAL; qty=0; basis=0.; curve=[]; pnls=[]; fills=[]; fee_total=0.
    for i, dt in enumerate(dates):
        if want[i] and not qty:
            px=op[i]*(1+drag); qty=max(0,math.floor((cash-fee)/px))
            if qty:
                basis=qty*px+fee; cash-=basis; fee_total+=fee
                fills.append({"date":str(dt.date()),"side":"BUY","qty":qty,"fill":round(float(px),6)})
        elif not want[i] and qty:
            px=op[i]*(1-drag); proceeds=qty*px-fee; cash+=proceeds
            pnls.append(proceeds-basis); fee_total+=fee
            fills.append({"date":str(dt.date()),"side":"SELL","qty":qty,"fill":round(float(px),6)}); qty=0
        curve.append(cash+qty*cl[i])
    if liquidate and qty and len(d):
        px=cl[-1]*(1-drag); proceeds=qty*px-fee; cash+=proceeds
        pnls.append(proceeds-basis); fee_total+=fee; qty=0; curve[-1]=cash
    if not len(curve): return None
    e=np.r_[CAPITAL,np.asarray(curve)]; ret=e[1:]/e[:-1]-1
    vol=float(np.std(ret,ddof=1)*np.sqrt(252)) if len(ret)>1 else 0.
    sharpe=float(np.mean(ret)*252/vol) if vol>0 else None
    losses=-sum(x for x in pnls if x<0); wins=sum(x for x in pnls if x>0)
    return {"start":str(dates[0].date()),"end":str(dates[-1].date()),"sessions":len(d),
            "return":float(e[-1]/CAPITAL-1),"cagr":float((e[-1]/CAPITAL)**(252/len(d))-1),
            "max_drawdown":float(np.min(e/np.maximum.accumulate(e)-1)),"volatility":vol,
            "sharpe_rf_zero":sharpe,"profit_factor":float(wins/losses) if losses>0 else None,
            "completed_trades":len(pnls),"commission_eur":float(fee_total),
            "equity_eur":float(e[-1]),"cash_eur":float(cash),"position_units":qty,
            "fills":fills if not liquidate else []}

def get_data(root, ticker, meta, qrow, ref, now):
    p=root/"data"/(ticker+".csv")
    raw=p.read_bytes()
    d=pd.read_csv(p)
    required={"Date","Ticker","Open","High","Low","Close","Volume"}
    if not required<=set(d.columns): raise ValueError("missing columns")
    if len(d)!=meta["rows"] or len(d)!=qrow["rows"]: raise ValueError("row count mismatch")
    if not d.Ticker.eq(ticker).all(): raise ValueError("ticker mismatch")
    d["Date"]=pd.to_datetime(d.Date,errors="raise").dt.normalize()
    if d.Date.duplicated().any() or not d.Date.is_monotonic_increasing: raise ValueError("duplicate or unordered dates")
    if d.Date.iloc[-1].date().isoformat()!=meta["last_date"] or meta["last_date"]!=qrow["last_date"]: raise ValueError("last date mismatch")
    if d.Date.iloc[-1].date()>now or meta["last_date"]!=ref: raise ValueError("stale or future series")
    prices=d[["Open","Close"]].apply(pd.to_numeric,errors="raise")
    if not np.isfinite(prices.to_numpy()).all() or (prices<=0).any().any(): raise ValueError("invalid open/close")
    if not np.isfinite(pd.to_numeric(d.Volume,errors="raise")).all() or (d.Volume<0).any(): raise ValueError("invalid volume")
    if len(d)<300: raise ValueError("insufficient warmup")
    return d.set_index("Date"), hashlib.sha256(raw).hexdigest()

# WM-FIX-001: calendar for the three frozen .MI paper sleeves ONLY.
# Official Borsa Italiana 2026/2027 trading calendars and ETFplus trading hours.
# 2027 year-end shortened sessions not yet specified: fail closed from 24 Dec.
ROME = ZoneInfo("Europe/Rome")
CLOSED = {"2026-12-24","2026-12-25","2026-12-31","2027-01-01",
          "2027-03-26","2027-03-29"}
MIN_MEDIAN_VALUE = 1_000_000.0  # full EUR10k sleeve <= 1% of lagged median daily value
MAX_PARTICIPATION = .01

def market_day(day):
    if not date(2026,11,1) <= day <= date(2027,12,23):
        raise ValueError("unverified ETFplus calendar date")
    return day.weekday()<5 and day.isoformat() not in CLOSED

def adjacent_session(day, direction):
    for _ in range(10):
        day += timedelta(days=direction)
        if market_day(day): return day
    raise ValueError("calendar unavailable")

def session_time(day, hour, minute):
    if not market_day(day): raise ValueError("not a market session")
    return datetime.combine(day, time(hour,minute), ROME)

def aware_timestamp(value):
    dt=datetime.fromisoformat(value.replace("Z","+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None: raise ValueError("naive timestamp")
    return dt.astimezone(timezone.utc)

def liquidity_at_signal(d, session):
    # Exactly 20 consecutive exchange sessions through signal close, no fill-bar volume.
    try:
        day=date.fromisoformat(session); expected=[day]
        for _ in range(19): expected.append(adjacent_session(expected[-1],-1))
        w=d.loc[:pd.Timestamp(day)].tail(20)
        if list(w.index.date)!=list(reversed(expected)):
            missing=sorted(set(expected)-set(w.index.date))
            return {"session":session,"median20_eur":None,"eligible":False,
                    "reason":"missing/extra exchange sessions","missing_sessions":[x.isoformat() for x in missing]}
        close=pd.to_numeric(w.Close,errors="raise").to_numpy(float)
        volume=pd.to_numeric(w.Volume,errors="raise").to_numpy(float)
        values=close*volume
        if not np.isfinite(values).all() or (close<=0).any() or (volume<=0).any(): raise ValueError("missing/zero/invalid volume or price")
        median=float(np.median(values))
        return {"session":session,"median20_eur":median,"eligible":median>=MIN_MEDIAN_VALUE}
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError) as exc:
        return {"session":session,"median20_eur":None,"eligible":False,"reason":str(exc)}

# WM-FIX-001, verified exchange recovery. Apply ONLY to the shadow input.
# Original validated CSV and historical research remain untouched. Compare adjacent
# native bars before filling the one explicitly verified session. A conflicting
# provider revision blocks that paper sleeve rather than silently overriding it.
RECOVERY_DATE = "2026-12-18"
RECOVERY_OBSERVED_UTC = "2027-01-02T11:07:11.707203+00:00"
RECOVERY_ROWS = {
    "AGGH.MI": ("IE00BDBRDM35", (4.9055,4.9065,4.902,4.9055,189045),
                (4.9115,4.9145,4.90,4.9075,121975), (4.908,4.908,4.8945,4.8975,333310)),
    "SEME.MI": ("IE000I8KRLL9", (14.884,15.164,14.868,15.164,95714),
                (14.592,15.166,14.582,15.126,306442), (15.412,15.442,14.962,14.998,216558)),
    "SWDA.MI": ("IE00B4L5Y983", (127.76,130.16,127.66,130.16,89024),
                (125.89,127.70,125.89,127.70,43651), (130.78,130.90,130.22,130.57,134765)),
}
RECOVERY_FIELDS = ["Open", "High", "Low", "Close", "Volume"]

def paper_history(d, ticker, generated_at):
    # ETFplus Milan EUR, Non-Adjusted; raw prices and share count, not turnover.
    isin, row, before, after = RECOVERY_ROWS[ticker]
    source = f"https://live.euronext.com/en/popout-page/getHistoricalPrice/{isin}-ETFP"
    def consistent(day, expected):
        if pd.Timestamp(day) not in d.index: return False
        vals = d.loc[pd.Timestamp(day), RECOVERY_FIELDS].to_numpy(float)
        # Legacy AGGH source is rounded to 3 decimals; other verified bars exact.
        tol = .000501 if ticker == "AGGH.MI" else .000001
        return bool(np.isfinite(vals).all() and np.all(np.abs(vals[:4]-np.array(expected[:4]))<=tol)
                    and vals[4]==expected[4])
    if not (consistent("2026-12-17", before) and consistent("2026-12-21", after)):
        raise ValueError("official recovery: adjacent session mismatch")
    info={"date":RECOVERY_DATE,"source":source,"isin":isin,"exchange":"ETFP Milan","currency":"EUR",
          "adjusted":False,"verified_at":RECOVERY_OBSERVED_UTC,"official_ohlcv":dict(zip(RECOVERY_FIELDS,row))}
    if pd.Timestamp(RECOVERY_DATE) in d.index:
        if not consistent(RECOVERY_DATE,row): raise ValueError("official recovery: native session conflict")
        return d, generated_at, {**info,"action":"NATIVE_VERIFIED"}
    insert=pd.DataFrame([{"Ticker":ticker,**dict(zip(RECOVERY_FIELDS,row))}],index=pd.DatetimeIndex([RECOVERY_DATE],name=d.index.name))
    corrected=pd.concat([d,insert]).sort_index()
    if not corrected.index.is_unique or len(corrected)!=len(d)+1: raise ValueError("official recovery: duplicate session")
    generation=max(aware_timestamp(generated_at), aware_timestamp(RECOVERY_OBSERVED_UTC)).isoformat()
    return corrected,generation,{**info,"action":"PAPER_ONLY_INSERT"}

def verified_previous_commit(path):
    # Local checkout only: exact bytes in HEAD and committer timestamp.
    # This is not a trusted external clock; successful workflow publication is
    # still required before interpreting prospective performance.
    if not path: return None
    try:
        p=Path(path).resolve()
        root=Path(subprocess.check_output(["git","-C",str(p.parent),"rev-parse","--show-toplevel"],
                                        stderr=subprocess.DEVNULL,text=True).strip())
        rel=p.relative_to(root).as_posix()
        if subprocess.check_output(["git","-C",str(root),"show","HEAD:"+rel],
                                   stderr=subprocess.DEVNULL)!=p.read_bytes(): return None
        return subprocess.check_output(["git","-C",str(root),"log","-1","--format=%cI","HEAD","--",rel],
                                       stderr=subprocess.DEVNULL,text=True).strip() or None
    except (OSError,ValueError,subprocess.CalledProcessError): return None

def paper_step(d, prior, session, observed_at, data_generated_at=None, prior_committed_at=None):
    """ETFplus shadow-only. Expired/legacy targets never backfill; preserve ledger."""
    prior=prior or {}
    def blocked(reason):
        return {**prior,"status":reason}
    try:
        day=date.fromisoformat(session); observation=aware_timestamp(observed_at)
        generated=aware_timestamp(data_generated_at)
        # 17:40 after close auction; 09:04 earliest execution at next opening.
        if (d.empty or d.index[-1]!=pd.Timestamp(day) or d.index.has_duplicates
            or not d.index.is_monotonic_increasing or not market_day(day)
            or not session_time(day,17,40)<=generated<=observation
            or observation>=session_time(adjacent_session(day,1),9,4)):
            return blocked("BLOCKED_MISSING_OR_STALE")
        if not np.isfinite(float(d.Close.iloc[-1])) or float(d.Close.iloc[-1])<=0:
            return blocked("BLOCKED_MISSING_OR_STALE")
    except (ValueError,TypeError,AttributeError,KeyError,OverflowError):
        return blocked("BLOCKED_MISSING_OR_STALE")

    old=prior.get("observed_session")
    if old and session==old: return prior  # same session never rewrites signal or fills
    if old and session<old: return blocked("BLOCKED_MISSING_OR_STALE")
    if not old and session<"2026-12-29": return {"status":"WAITING_FOR_FIRST_SIGNAL","equity_eur":CAPITAL,"fills":[]}
    cash=float(prior.get("cash_eur",CAPITAL)); qty=int(prior.get("position_units",0))
    fills=list(prior.get("fills",[])); missed=list(prior.get("missed_signals",[]))
    current_liquidity=liquidity_at_signal(d,session)
    status="PENDING_NEXT_SESSION"
    if old:
        reason=None
        try:
            old_day=date.fromisoformat(old); logged=aware_timestamp(prior["observed_at"])
            generated_old=aware_timestamp(prior["data_generated_at"])
            persisted=aware_timestamp(prior_committed_at)
            fresh=d.index[d.index>pd.Timestamp(old)]
            if (prior.get("status","").startswith("BLOCKED") or len(fresh)!=1
                or adjacent_session(old_day,1)!=day or session<PAPER_START
                or not session_time(old_day,17,40)<=generated_old<=logged<=persisted<session_time(day,9,4)
                or logged>=observation):
                reason="gap, expired/blocked or late signal"
        except (ValueError,TypeError,KeyError,AttributeError):
            reason="missing or invalid prior provenance (legacy)"
        if not reason:
            fee,drag=COSTS["base"]
            op=float(d.Open.iloc[-1])
            buy=bool(prior["pending_target"]) and not qty
            sell=not bool(prior["pending_target"]) and qty>0
            status="SHADOW_ONLY"
            if buy or sell:
                lq=prior.get("liquidity_at_signal",{})
                median=lq.get("median20_eur")
                valid=(lq.get("session")==old and lq.get("eligible") is True
                       and isinstance(median,(int,float)) and math.isfinite(median)
                       and median>=MIN_MEDIAN_VALUE)
                if not math.isfinite(op) or op<=0:
                    reason="invalid opening price"
                elif not valid:
                    reason="liquidity unknown or insufficient at signal"
                else:
                    px=op*(1+drag if buy else 1-drag)
                    units=max(0,math.floor((cash-fee)/px)) if buy else qty
                    if units*px>median*MAX_PARTICIPATION:
                        reason="participation cap exceeded; no resize or fill"
                    elif units:
                        cash+=(-units*px-fee if buy else units*px-fee)
                        qty=units if buy else 0
                        fills.append({"date":session,"signal_date":old,"side":"BUY" if buy else "SELL",
                                      "qty":units,"fill":round(px,6)})
        if reason:
            missed.append({"signal_session":old,"signal_observed_at":prior.get("observed_at"),
                           "noticed_at":observed_at,"reason":reason})
            status="REARMED_NO_BACKFILL"
    return {"status":status,"observed_session":session,"observed_at":observed_at,
            "data_generated_at":data_generated_at,"pending_target":bool(signal(d.Close,PAPER_RULE).iloc[-1]),
            "liquidity_at_signal":current_liquidity,"cash_eur":cash,"position_units":qty,
            "equity_eur":cash+qty*float(d.Close.iloc[-1]),"fills":fills,"missed_signals":missed}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--datalake",required=True); p.add_argument("--queue",required=True)
    p.add_argument("--outdir",required=True); p.add_argument("--tickers",nargs="*"); p.add_argument("--previous")
    p.add_argument("--as-of",default=date.today().isoformat()); args=p.parse_args()
    now=date.fromisoformat(args.as_of); root=Path(args.datalake); out=Path(args.outdir); out.mkdir(parents=True,exist_ok=True)
    quality=load_json(root/"latest/quality-report.json"); index=load_json(root/"latest/index.json")
    valid={x["ticker"]:x for x in quality["tickers"] if x["status"]=="valid"}
    metas={x["ticker"]:x for x in index["items"]}
    if quality["status"]!="pass" or len(valid)!=quality["valid_count"] or len(metas)!=index["count"] or len(valid)!=len(metas) or set(valid)!=set(metas) or len(valid)<quality["minimum_required"]:
        raise SystemExit("Data report/index inconsistent: BLOCKED")
    if any(v["ohlc_invalid_rows"] for v in valid.values()): raise SystemExit("Invalid bars: BLOCKED")
    ref=max(x["last_date"] for x in metas.values())
    generation=datetime.fromisoformat(quality["generated_utc"].replace("Z","+00:00")).date()
    if not 0<=(now-generation).days<=4 or not 0<=(now-date.fromisoformat(ref)).days<=4: raise SystemExit("Stale/future report: BLOCKED")
    rules=validate_rules(load_json(args.queue))
    previous=load_json(args.previous) if args.previous and Path(args.previous).exists() else {}
    if previous.get("scope")!="full_universe": previous={}
    observed_at=datetime.now(timezone.utc).isoformat()
    prior_committed_at=verified_previous_commit(args.previous)
    requested=args.tickers or sorted(valid); rows=[]; excluded={}; audited={}; paper={}
    for ticker in requested:
        try: d, digest=get_data(root,ticker,metas[ticker],valid[ticker],ref,now)
        except (ValueError, KeyError, OSError) as exc: excluded[ticker]=str(exc); continue
        audited[ticker]={"sha256":digest,"rows":len(d),"last_date":ref,"repaired_bars":valid[ticker]["ohlc_repaired_rows"],
                         "median_last20_value_proxy":float((d.Close*d.Volume).tail(20).median())}
        if ticker in PAPER_TICKERS:
            prior=previous.get("paper",{}).get(ticker) or {}
            try:
                paper_d,paper_generation,recovery=paper_history(d,ticker,quality["generated_utc"])
                audited[ticker]["paper_official_recovery"]=recovery
                audited[ticker]["paper_liquidity_gate"]=liquidity_at_signal(paper_d,ref)
                paper[ticker]=paper_step(paper_d,prior,ref,observed_at,paper_generation,prior_committed_at)
            except (ValueError,TypeError,KeyError) as exc:
                paper[ticker]={**prior,"status":"BLOCKED_PAPER_SOURCE_CONFLICT","reason":str(exc)}
                audited[ticker]["paper_official_recovery"]={"action":"BLOCKED","reason":str(exc)}
        targets={r["id"]:signal(d.Close,r) for r in rules}
        for window,start,end in WINDOWS:
            before=(d.index<pd.Timestamp(start)).sum()
            if before<300 or ((d.index>=pd.Timestamp(start))&(d.index<=pd.Timestamp(end))).sum()<125: continue
            # Same start/end, same costs, liquidated at final close.
            for cost,(fee,drag) in COSTS.items():
                buyhold=simulate(d,pd.Series(True,index=d.index),start,end,fee,drag)
                for name,target in targets.items():
                    result=simulate(d,target,start,end,fee,drag)
                    rows.append({"ticker":ticker,"window":window,"cost":cost,"strategy":name,
                                 **{k:v for k,v in result.items() if k!="fills"},
                                 "buyhold_cagr":buyhold["cagr"],"buyhold_drawdown":buyhold["max_drawdown"],
                                 "excess_cagr":result["cagr"]-buyhold["cagr"]})
    table=pd.DataFrame(rows); table.to_csv(out/"experiments.csv",index=False)
    grouped=[]
    if not table.empty:
        for (window,cost,strategy),g in table.groupby(["window","cost","strategy"]):
            s=g.sharpe_rf_zero.dropna()
            grouped.append(dict(window=window,cost=cost,strategy=strategy,tickers=len(g),
                median_cagr=float(g.cagr.median()),median_excess_cagr=float(g.excess_cagr.median()),
                positive_excess_share=float((g.excess_cagr>0).mean()),median_max_drawdown=float(g.max_drawdown.median()),
                median_sharpe=float(s.median()) if len(s) else None,total_completed_trades=int(g.completed_trades.sum())))
    for t in PAPER_TICKERS:
        paper.setdefault(t,{**previous.get("paper",{}).get(t,{}),"status":"BLOCKED_MISSING_OR_STALE"})
    summary={"schema_version":1,"generated_at":datetime.now(timezone.utc).isoformat(),"as_of":args.as_of,
        "data_generated_at":quality["generated_utc"],"session":ref,"scope":"pilot" if args.tickers else "full_universe",
        "status":"RESEARCH_ONLY" if rows else "BLOCKED","source_valid_count":len(valid),
        "audited_count":len(audited),"excluded_count":len(excluded),"experiments_count":len(rows),
        "raw_price_repairs_valid":sum(v["ohlc_repaired_rows"] for v in valid.values()),
        "valid_rows":sum(v["rows"] for v in valid.values()),"paper":paper,"aggregates":grouped,
        "limitations":LIMITATIONS,"real_orders_permitted":False}
    dump(out/"audit.json",{"audited":audited,"excluded":excluded,"source_session":ref})
    dump(out/"gordon_summary.json",summary)
    print(f"{summary['status']}: {len(audited)} instruments, {len(rows)} experiments, session {ref}")
    if not rows: raise SystemExit(2)
if __name__=="__main__": main()
