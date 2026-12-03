"""일회성 조회(임시 브랜치 전용): 인수수수료율(신고서) > 실효 수수료율 종목의 인수수수료 문장·표 원문 조각"""
import gzip, json, os, re, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "probe6"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
import requests
r = requests.get(f"{dartlib.API}/corpCode.xml", params={"crtfc_key": os.environ["DART_API_KEY"]}, timeout=60)
(OUT / "corpcode_status.txt").write_text(f"{r.status_code} {r.content[:4]!r} {len(r.content)} {r.text[:300] if not r.content.startswith(b'PK') else ''}")
dt.corp_code("000000")
T = json.loads((Path(__file__).parent / "fee_probe6.json").read_text())
KW = re.compile(r"(인수\s*수수료|인수대가|발행제비용|대표주관\s*수수료|성과\s*수수료)")
for code, listed in T:
    L = date.fromisoformat(listed)
    rec = {"code": code, "docs": []}
    cc = dt.corp_code(code)
    if not cc:
        print(code, "no corp"); continue
    try:
        fs = dt.filings(cc, L - timedelta(days=200), L + timedelta(days=20))
    except Exception as e:
        fs = []; rec["err"] = str(e)[:200]
    rec["filings"] = [(f["rcept_no"], f["report_nm"]) for f in fs]
    want = [f for f in fs if "투자설명서" in f["report_nm"] and "합병" not in f["report_nm"]][:2]
    want += [f for f in fs if "증권발행실적보고서" in f["report_nm"]][:1]
    for f in want:
        d = {"rcp": f["rcept_no"], "title": f["report_nm"]}
        try:
            plain = valuation._plain(dt.document_text(f["rcept_no"]))
            snips, last = [], -10**9
            for m in KW.finditer(plain):
                if m.start() - last < 300:
                    continue
                last = m.start()
                snips.append(plain[max(0, m.start() - 200): m.end() + 700])
                if len(snips) >= 25:
                    break
            d["snips"] = snips
            if "실적보고서" in f["report_nm"]:
                d["head"] = plain[:5000]
        except Exception as e:
            d["err"] = str(e)[:200]
        rec["docs"].append(d)
    with gzip.open(OUT / f"{code}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(code, len(fs), [d["title"] for d in rec["docs"]], flush=True)
