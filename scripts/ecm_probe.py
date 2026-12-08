"""일회성 조회(임시 브랜치 전용) 13차: 2024~ 신규상장 — 주관사 신주인수권(제10조의2)·일반청약자 환매청구권 조건과 행사 공시"""
import gzip, json, os, re, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm13"
OUT.mkdir(parents=True, exist_ok=True)
T = json.loads((ROOT / "data" / "debug" / "ecm13_targets.json").read_text("utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
TODAY = date(2026, 12, 8)
WAR = re.compile(r"제\s*10\s*조\s*의\s*2|신주인수권[^.]{0,60}(?:부여|계약|취득)|대표주관회사[^.]{0,60}신주인수권")
PUT = re.compile(r"환매\s*청구권|풋\s*백\s*옵션")
CSS = re.compile(r"\.[\w\-]+(?:\s+[\w\-\.\*]+)*\s*\{[^}]*\}|\*\s*\{[^}]*\}")


def wins(plain, rx, n=6, w=(600, 1800)):
    out, last = [], -1
    for m in rx.finditer(plain):
        if m.start() < last:
            continue
        a, b = max(0, m.start() - w[0]), min(len(plain), m.end() + w[1])
        out.append(plain[a:b]); last = b
        if len(out) >= n:
            break
    return out


def plain_of(rcp):
    return re.sub(r"\s+", " ", CSS.sub(" ", valuation._plain(dt.document_text(rcp))))


res = {}
for i, t in enumerate(T):
    L = date.fromisoformat(t["listed"])
    r = {"t": t}
    try:
        cc = dt.corp_code(t["code"]) or dt.corp_by_name(t["name"])
        fs = dt.filings(cc, L - timedelta(days=365), TODAY)
        r["fl"] = [(f["rcept_no"], f["report_nm"].strip(), f.get("flr_nm")) for f in fs]
        pre = [f for f in fs if f["rcept_no"][:8] <= L.strftime("%Y%m%d")]
        pro = sorted([f for f in pre if "투자설명서" in f["report_nm"] and "합병" not in f["report_nm"]], key=lambda f: f["rcept_no"])
        pro = pro or sorted([f for f in pre if "증권신고서(지분" in f["report_nm"]], key=lambda f: f["rcept_no"])
        if pro:
            p = plain_of(pro[-1]["rcept_no"])
            r["pro"] = pro[-1]["rcept_no"]
            r["war"] = wins(p, WAR)
            if t["put"]:
                r["put"] = wins(p, PUT)
        if t["put"]:
            sil = sorted([f for f in fs if "실적" in f["report_nm"]], key=lambda f: f["rcept_no"])
            if sil:
                r["sil"] = plain_of(sil[-1]["rcept_no"])[:30000]
            try:
                j = dt._get("estkRs.json", corp_code=cc, bgn_de=(L - timedelta(days=365)).strftime("%Y%m%d"),
                            end_de=L.strftime("%Y%m%d")).json()
                r["estkPut"] = [g.get("list") for g in j.get("group", []) if "환매" in g.get("title", "")]
            except Exception as e:
                r["estkErr"] = str(e)[:200]
        post = [f for f in fs if f["rcept_no"][:8] >= L.strftime("%Y%m%d")
                and re.search(r"신주인수권|환매|주관", f["report_nm"]) and not re.search(r"사채|대량보유|소유상황", f["report_nm"])]
        r["post"] = {}
        for f in post[:8]:
            try:
                r["post"][f["rcept_no"]] = [f["report_nm"].strip(), plain_of(f["rcept_no"])[:5000]]
            except Exception as e:
                r["post"][f["rcept_no"]] = [f["report_nm"].strip(), "ERR " + str(e)[:200]]
    except Exception as e:
        r["err"] = str(e)[:300]
    res[t["code"]] = r
    print(i, t["name"], len(r.get("war", [])), len(r.get("put", [])), list(x[0] for x in r.get("post", {}).values()), flush=True)
    if i % 25 == 0:
        with gzip.open(OUT / "wp.json.gz", "wt", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False)
with gzip.open(OUT / "wp.json.gz", "wt", encoding="utf-8") as fh:
    json.dump(res, fh, ensure_ascii=False)
