"""일회성 조회(임시 브랜치 전용) 16차: KIND 상장폐지현황(스팩) 형식"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import kind as k      # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm16"
OUT.mkdir(parents=True, exist_ok=True)
form = {"method": "searchDelCompanySub", "currentPageSize": "3000", "pageIndex": "1", "orderMode": "1", "orderStat": "D",
        "isurCd": "", "repIsuSrtCd": "", "marketType": "", "searchCorpName": "스팩", "searchCorpNameTmp": "스팩",
        "fromDate": "2015-01-01", "toDate": "2026-12-11"}
for i, path in enumerate(["investwarn/delcompany.do"]):
    for as_data in (True, False):
        try:
            h = k.post(path, form, as_data=as_data)
            (OUT / f"del_{i}_{int(as_data)}.html").write_text(h, "utf-8")
            df = k.list_table(h)
            print(path, as_data, len(h), df.shape, list(df.columns)[:10], flush=True)
            print(df.head(8).to_string()[:2500], flush=True)
        except Exception as e:
            print("ERR", path, as_data, e, flush=True)
