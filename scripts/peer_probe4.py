"""일회성 조회(임시 브랜치 전용): 공모가·수요예측 경쟁률 빠진 종목의 발행실적보고서·발행조건확정 신고서 원문 조각"""
import gzip, json, os, re, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "probe5"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")

T = [("079550", None, "2015-10-02"), ("289080", None, "2018-07-06"), ("245620", None, "2018-06-26"),
     ("255220", None, "2018-01-26"), ("241520", None, "2016-12-19"), ("211270", None, "2016-03-04"),
     ("138250", None, "2015-03-27"), ("900290", None, "2016-10-25"),
     ("SGP070", "프레스티지바이오파마", "2021-02-05"), ("JPN100", "에스앤케이", "2019-05-07"),
     ("064400", None, "2025-02-05"), ("476080", None, "2024-08-22"), ("440290", None, "2024-01-25"),
     ("309960", None, "2023-03-29"), ("326030", None, "2020-07-02"), ("234080", None, "2016-10-27"),
     ("079440", None, "2017-05-11"), ("950170", None, "2018-04-06"), ("095570", None, "2015-08-21")]
KW = re.compile(r"(확정\s*공모가|공모가격|1주당\s*(?:확정)?\s*(?:공모|발행)가|발행가액|수요예측|경쟁률|청약경쟁률)")

for code, nm, listed in T:
    L = date.fromisoformat(listed)
    rec = {"code": code, "filings": [], "docs": []}
    cc = dt.corp_by_name(nm) if nm else dt.corp_code(code)
    rec["corp"] = cc
    if not cc:
        save = rec; print(code, "no corp"); continue
    try:
        fs = dt.filings(cc, L - timedelta(days=100), L + timedelta(days=20))
    except Exception as e:
        fs = []; rec["err"] = str(e)[:200]
    rec["filings"] = [(f["rcept_no"], f["report_nm"]) for f in fs]
    want = [f for f in fs if "증권발행실적보고서" in f["report_nm"]][:1]
    want += [f for f in fs if "발행조건확정" in f["report_nm"]][:1]
    if not any("발행조건확정" in f["report_nm"] for f in want):
        want += [f for f in fs if "투자설명서" in f["report_nm"]][:1]
    for f in want:
        d = {"rcp": f["rcept_no"], "title": f["report_nm"]}
        try:
            plain = valuation._plain(dt.document_text(f["rcept_no"]))
            snips = []
            for m in KW.finditer(plain):
                s = plain[max(0, m.start() - 150): m.end() + 250]
                if snips and m.start() - snips[-1][0] < 200:
                    continue
                snips.append((m.start(), s))
                if len(snips) >= 40:
                    break
            d["snips"] = [s for _, s in snips]
            if "실적보고서" in f["report_nm"]:
                d["head"] = plain[:6000]
        except Exception as e:
            d["err"] = str(e)[:200]
        rec["docs"].append(d)
    with gzip.open(OUT / f"{code}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(code, len(fs), [d["title"] for d in rec["docs"]], flush=True)
