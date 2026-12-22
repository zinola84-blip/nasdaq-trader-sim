"""Make dashboard dataset documents from uploaded asset urls. Usage: make_docs.py out_dir urls.json"""
import datetime as dt, json, os, sys
out, urls = sys.argv[1], json.load(open(sys.argv[2]))
now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
meta = {
 "traders": ("סוחרים ודירוג", "מצב כל סוחר: שווי, תשואה, מדדי סיכון ודירוג מהדוח היומי האחרון."),
 "equity": ("שווי התיק לפי יום", "שווי סגירה יומי של כל סוחר, ושווי עדכני ליום המסחר הפתוח."),
 "positions": ("פוזיציות פתוחות", "הפוזיציות הפתוחות של כל הסוחרים לפי המחיר האחרון שנרשם."),
 "trades": ("עסקאות שנסגרו", "200 העסקאות האחרונות שנסגרו, מכל הסוחרים."),
 "roster": ("מפוטרים ומועמדים", "סוחרים שפוטרו עם התוצאה הסופית שלהם, ומאגר המועמדים לגיוס."),
 "manager": ("מנהל החדר", "כללי החדר, מצב התעסוקה של כל סוחר והדוחות היומיים של מנהל החדר."),
}
os.makedirs(out, exist_ok=True)
for k, (title, desc) in meta.items():
    json.dump({"title": title, "description": desc,
               "source": {"kind": "file", "url": urls[k], "name": k + ".json", "format": "json"},
               "updated": {"at": now, "by": "Claude"},
               "schedule": "מתעדכן כל שעה בשעות המסחר מתוך מאגר הסימולטור",
               "staleAfterHours": 72}, open(os.path.join(out, k + ".json"), "w"), ensure_ascii=False)
