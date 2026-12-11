"""일회성 조회(임시 브랜치 전용) 15차: 스팩 합병 연결(spac_merge_links) 시험"""
import json, os, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import update_new as u      # noqa
import dart as dartlib      # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm15"
OUT.mkdir(parents=True, exist_ok=True)
u.DATA = OUT                      # 캐시 파일은 임시 폴더에
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
items = json.loads((ROOT / "data" / "ipos.json").read_text("utf-8"))["items"]
links = u.spac_merge_links(items, dt)
rows = json.loads((ROOT / "data" / "pipeline.json").read_text("utf-8")).get("spacListed", [])
now = {u.norm(x["name"]): (x["code"], x.get("market")) for x in rows if x.get("code")}
u.SPAC_NOW = now
u.spac_status(rows, links, date(2026, 12, 11))
(OUT / "status.json").write_text(json.dumps({"links": links, "rows": rows}, ensure_ascii=False, indent=1), "utf-8")
