"""일회성 조회(임시 브랜치 전용): 비교회사가 빈 종목의 '공모가격에 대한 의견' 장(표+본문) 저장"""
import gzip, json, os, re, sys, time
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
from update import doc_with_fallback   # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "probe2"
OUT.mkdir(parents=True, exist_ok=True)
t0 = time.time()
codes = json.load(open(ROOT / "scripts" / "peer_probe2_targets.json"))
items = {x["code"]: x for x in json.load(open(ROOT / "data" / "ipos.json"))["items"]}
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
for code in codes:
    if time.time() - t0 > 80 * 60:
        print("시간 초과", flush=True); break
    x = items[code]; name = x["name"]; listed = date.fromisoformat(x["listed"])
    d = json.load(open(ROOT / "data" / "detail" / f"{code}.json"))
    rec = {"code": code, "name": name, "listed": x["listed"]}
    try:
        corp = dt.corp_code(code) or dt.corp_by_name(name)
        rec["corp"] = corp
        f = {"rcept_no": d["rcpNo"]} if d.get("rcpNo") else (dt.prospectus(corp, listed) if corp else None)
        if not f:
            rec["err"] = "신고서 못 찾음"
        else:
            xml, g = doc_with_fallback(dt, f, corp, listed, allow=bool(corp))
            rec["rcp"], rec["title"] = g.get("rcept_no"), g.get("report_nm")
            sec = valuation.pricing_section(xml)
            rec["secFound"] = bool(sec)
            src = sec or xml
            tabs = [t for t in re.findall(r"<TABLE\b.*?</TABLE>", src, re.S | re.I)
                    if sec or re.search(r"PER|PBR|EV/|PSR|유사|비교", t)]
            keep, size = [], 0
            for t in tabs:
                if size + len(t) > 900000:
                    break
                keep.append(t); size += len(t)
            rec["secTables"] = keep
            rec["secPlain"] = valuation._plain(sec)[:150000] if sec else ""
            try:
                rec["val"] = valuation.valuation_info(xml)
            except Exception as e:
                rec["valErr"] = str(e)
    except Exception as e:
        rec["err"] = str(e)[:300]
    with gzip.open(OUT / f"{code}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(name, rec.get("err") or (rec.get("title"), rec.get("secFound"), len(rec.get("secTables") or [])), flush=True)
