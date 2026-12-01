"""일회성 조회(임시 브랜치 전용): 비교회사 못 찾은 문서(닷밀·파크시스템스) + 외국 기업 신고서 찾기"""
import gzip, json, os, re, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
from update import doc_with_fallback   # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "probe4"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")
rev = {cc: sc for sc, cc in dt._corp.items()}


def dump(rec, xml):
    sec = valuation.pricing_section(xml)
    rec["secFound"] = bool(sec)
    if not sec:
        ts = [m.start() for m in re.finditer(r"<TITLE[^>]*>[^<]*(인수인의\s*의견|공모가격|분석기관)[^<]*</TITLE>", xml)]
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


def save(code, rec):
    with gzip.open(OUT / f"{code}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)


# 1) 문서는 있는데 비교회사를 못 찾은 곳
for code, name, listed in [("464580", "닷밀", "2024-11-13"), ("140860", "파크시스템스", "2015-12-17")]:
    rec = {"code": code, "name": name}
    try:
        d = json.load(open(ROOT / "data" / "detail" / f"{code}.json"))
        corp = dt.corp_code(code) or dt.corp_by_name(name)
        xml, g = doc_with_fallback(dt, {"rcept_no": d["rcpNo"]}, corp, date.fromisoformat(listed), allow=True)
        rec["rcp"], rec["title"] = g.get("rcept_no") or d["rcpNo"], g.get("report_nm")
        dump(rec, xml)
    except Exception as e:
        rec["err"] = str(e)[:300]
    save(code, rec)
    print(name, rec.get("err") or (rec.get("secFound"), len(rec.get("secTables") or []), (rec.get("val") or {}).get("peers")), flush=True)

# 2) 외국 기업: 상장일 전 4개월 발행공시 중 외국(종목코드 9xxxxx 또는 코드 없음) 회사 신고서
for code, name, listed in [("SGP070", "피비파마", "2021-02-05"), ("HKG390", "미투젠", "2020-08-18"),
                           ("JPN100", "SNK", "2019-05-07"), ("CYM160", "골든센츄리", "2016-10-19")]:
    L = date.fromisoformat(listed)
    rows, end = [], L
    while end > L - timedelta(days=130):
        bgn = end - timedelta(days=60)
        page = 1
        while True:
            try:
                j = dt._get("list.json", bgn_de=bgn.strftime("%Y%m%d"), end_de=end.strftime("%Y%m%d"),
                            pblntf_ty="C", pblntf_detail_ty="C001", page_no=page, page_count=100).json()
            except Exception as e:
                print("list err", e); break
            if j.get("status") != "000":
                break
            rows += j.get("list", [])
            if page >= int(j.get("total_page", 1)):
                break
            page += 1
        end = bgn - timedelta(days=1)
    eq = [r for r in rows if "지분증권" in r["report_nm"] or ("투자설명서" in r["report_nm"] and "채무" not in r["report_nm"])]
    foreign = [r for r in eq if rev.get(r["corp_code"], "").startswith("9") or not rev.get(r["corp_code"])]
    rec = {"code": code, "name": name, "allNames": sorted({(r["corp_name"], rev.get(r["corp_code"], "")) for r in eq}),
           "cands": []}
    seen = set()
    for r in sorted(foreign, key=lambda r: r["rcept_no"], reverse=True):
        if r["corp_code"] in seen or "스팩" in r["corp_name"] or "기업인수목적" in r["corp_name"]:
            continue
        seen.add(r["corp_code"])
        c = {"corp": r["corp_code"], "corpName": r["corp_name"], "stock": rev.get(r["corp_code"]), "rcp": r["rcept_no"],
             "title": r["report_nm"]}
        try:
            xml, g = doc_with_fallback(dt, {"rcept_no": r["rcept_no"]}, r["corp_code"], L, allow=True)
            dump(c, xml)
        except Exception as e:
            c["err"] = str(e)[:300]
        rec["cands"].append(c)
        if len(rec["cands"]) >= 6:
            break
    save(code, rec)
    print(name, [(c["corpName"], c.get("stock"), (c.get("val") or {}).get("peers") and len(c["val"]["peers"]), c.get("err"))
                 for c in rec["cands"]], flush=True)
