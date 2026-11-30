"""일회성 조회(임시 브랜치 전용): 공모가 장을 못 찾은 문서 + 외국 기업(고유번호 없음)"""
import gzip, json, os, re, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
from update import doc_with_fallback   # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "probe3"
OUT.mkdir(parents=True, exist_ok=True)
T = [("452280", "한선엔지니어링", "2023-11-24", []), ("419050", "삼기에너지솔루션즈", "2023-02-03", []),
     ("SGP070", "피비파마", "2021-02-05", ["피비파마", "pbpharma"]), ("HKG390", "미투젠", "2020-08-18", ["미투젠", "mitujen"]),
     ("JPN100", "SNK", "2019-05-07", ["snk", "에스엔케이"]), ("USA120", "티슈진", "2017-11-06", ["티슈진", "tissuegene"]),
     ("CYM160", "골든센츄리", "2016-10-19", ["골든센츄리", "goldencentury"])]
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")
for code, name, listed, kws in T:
    listed = date.fromisoformat(listed)
    rec = {"code": code, "name": name, "listed": str(listed)}
    try:
        d = json.load(open(ROOT / "data" / "detail" / f"{code}.json"))
        corp = dt.corp_code(code) or dt.corp_by_name(name)
        cands = [v for k, v in dt._by_name.items() if any(w in k for w in kws)] if kws else []
        rec["cands"] = cands[:10]
        f = None
        if d.get("rcpNo"):
            f = {"rcept_no": d["rcpNo"]}
        else:
            for c in ([corp] if corp else []) + cands:
                f = dt.prospectus(c, listed)
                if f:
                    corp = c
                    break
        rec["corp"] = corp
        if not f:
            rec["err"] = "신고서 못 찾음"
        else:
            xml, g = doc_with_fallback(dt, f, corp, listed, allow=bool(corp))
            rec["rcp"], rec["title"] = g.get("rcept_no"), g.get("report_nm")
            sec = valuation.pricing_section(xml)
            rec["secFound"] = bool(sec)
            if not sec:
                ts = [m.start() for m in re.finditer(r"<TITLE[^>]*>[^<]*(인수인의\s*의견|공모가격|분석기관)[^<]*</TITLE>", xml)]
                rec["titles"] = [re.sub(r"<[^>]+>", "", xml[t:t + 300])[:120] for t in ts[:10]]
                st = ts[0] if ts else 0
                sec = xml[st: st + 1500000]
            tabs = re.findall(r"<TABLE\b.*?</TABLE>", sec, re.S | re.I)
            keep, size = [], 0
            for t in tabs:
                if size + len(t) > 900000:
                    break
                keep.append(t); size += len(t)
            rec["secTables"] = keep
            rec["secPlain"] = valuation._plain(sec)[:150000]
            rec["val"] = valuation.valuation_info(xml)
    except Exception as e:
        rec["err"] = str(e)[:300]
    with gzip.open(OUT / f"{code}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(name, rec.get("err") or (rec.get("title"), rec.get("secFound"), len(rec.get("secTables") or []), rec.get("cands")), flush=True)
