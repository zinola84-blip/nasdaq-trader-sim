"""Mood and "keep me" case for every trader and the desk manager, built only from real numbers.

The dashboard shows the mood next to each trader and, before a firing, the trader's own case:
why to keep them and what they expect could happen. Nothing here promises profit; the
"expect" text is conditional ("if ... then ...") and every number comes from the state.
"""

LEVELS = [("😣", "בלחץ כבד"), ("😟", "לחוץ"), ("😕", "מתוח"), ("😐", "מחכה לאות"),
          ("🙂", "רגוע"), ("😄", "בטוח בעצמו")]


def _p(v, sign=True):
    if v is None:
        return "—"
    v = round(v * 100, 2) + 0.0
    if v == 0:
        return "\u20660.00%\u2069"
    s = "%.2f%%" % v
    s = ("+" + s) if sign and v > 0 else s
    return "\u2066" + s + "\u2069"          # keep the sign on the left in Hebrew text


def _date(d):
    return "%s.%s" % (d[8:10].lstrip("0"), d[5:7].lstrip("0")) if d and len(d) >= 10 else "ההתחלה"


def mood(row, status=""):
    """row: an exported trader row. Returns (emoji, label, why)."""
    r, d = row.get("own_return") or 0.0, row.get("day_return") or 0.0
    dd = row.get("max_drawdown") or 0.0
    idle = not row.get("trades") and not row.get("open_positions")
    if dd <= -0.10 or "הקפא" in (status or ""):
        lvl = 0
    elif idle and abs(r) < 0.0005:
        lvl = 3
    else:
        lvl = 5 if r >= 0.01 else 4 if r >= 0 else 2 if r > -0.02 else 1
        if d <= -0.02 and lvl > 1:
            lvl -= 1
        elif d >= 0.02 and lvl < 5:
            lvl += 1
    why = ("עוד לא נכנס לעסקה" if idle and lvl == 3 else
           "תשואת מסחר %s, היום %s, ירידה מרבית %s" % (_p(r), _p(d), _p(dd)))
    return LEVELS[lvl][0], LEVELS[lvl][1], why


# What each strategy can honestly say for itself, and the conditions it depends on.
PITCH = {
    "orb": ("אני סוגר כל יום במזומן, אז אין לי סיכון לילה, וכל כניסה שלי מוגנת בסטופ.",
            "ביום עם פתיחה חזקה וכיוון ברור, פריצת טווח הפתיחה תופסת את התנועה בתוך היום. "
            "בימים מדשדשים אני נחתך בסטופים קטנים."),
    "momentum": ("אני קונה מניות במגמה עולה אחרי התכווצות תנודתיות, ומחזיקה כל עוד המגמה נשמרת.",
                 "אם השוק חוזר לעלות, מניות במגמה הן הראשונות לפרוץ ואני כבר בפנים. "
                 "אם הירידה נמשכת, הסטופים יוציאו אותי."),
    "oversold": ("אני קונה מניות חזקות שנפלו חזק, ומוכר בתיקון.",
                 "בשוק עצבני עם נפילות חדות יש לי יותר הזדמנויות. בירידה מתמשכת התיקונים קטנים יותר."),
    "relstrength": ("אני מחזיקה את המניות שחזקות מהשוק, ורק כאלה עם מחזור גבוה.",
                    "אם המובילות הנוכחיות ממשיכות להוביל, אני רוכבת עליהן. בהיפוך חד של המובילות אני נפגעת."),
    "chaser": ("אני היחיד שקונה את המניות שמזנקות היום. מכה אחת טובה יכולה לכסות כמה הפסדים קטנים.",
               "ביום עם הרבה מניות חמות יש לי סיכוי לתפוס זינוק. ביום קר אני מפסיד על כניסות מאוחרות."),
    "dipbuy": ("אני מחכה בסבלנות ויורה רק בירידה חדה בתוך שוק עולה. הכסף שלי לא עומד: מ-23.12 הוא חונה ב-QQQ.",
               "כש-QQQ מעל ממוצע 200 ויש ירידה חדה, אקנה בכל הכסף ואצא תוך כמה ימים. "
               "כל עוד QQQ מתחת לממוצע 200, לא אקנה."),
    "trend": ("אני מחזיק את המדד כשהמגמה עולה ויוצא כשהיא נשברת.",
              "במגמה עולה ארוכה אני מרוויח כמו המדד או יותר. בדשדוש סביב הממוצע אני נכנס ויוצא בהפסדים קטנים."),
    "leaders": ("אני מחזיק את המניות המובילות בנזילות ובמגמה, ומחליף אותן פעם בחודש.",
                "אם המובילות ממשיכות, אני בפנים. בחודש של היפוך אני מגיב רק בסוף החודש."),
    "breakout52": ("אני קונה רק מניות ששוברות שיא של שנה, עם נזילות, ונותן להן לרוץ. הסריקה שלי רצה כל רבע שעה בחצי השעה האחרונה.",
                   "אם השוק ממשיך לייצר שיאים חדשים, אחזיק עד 20 מניות ב-5% כל אחת. בשוק יורד יהיו מעט פריצות ואחזיק פחות."),
    "overnight_rebound": ("כשכולם זורקים מניה בסוף היום אני קונה אותה ליד השפל, ישן איתה לילה אחד ומוכר אחרי הפתיחה. אני לא מחזיק אף מניה יותר מלילה.",
                          "ביום עם קריסות של מניות נזילות אכנס לפני הסגירה, עד 4 מניות ברבע מהתיק כל אחת. ביום בלי קריסות לא אקנה כלום. "
                          "בערך חצי מהעסקאות שלי מפסידות, ולילה רע יכול לעלות 10% ויותר מהתיק."),
    "core_rotation": ("אני מחזיק חצי ב-QQQ וחצי בסקטורים החזקים, ומאזן פעם בחודש. אני לא רודף אחרי מניות.",
                      "בשוק עולה אפגר מעט אחרי QQQ. בשוק יורד אני אמור לרדת פחות ממנו. אין לי הבטחה לרווח."),
    "claude_news": ("אני קורא חדשות ודוחות לפני כל קנייה ובודק הנפקות ודילול.",
                    "סביב דוחות וקטליזטורים ברורים יש לי יתרון. אין לי בדיקת עבר, אז רק הזמן יראה אם הוא אמיתי."),
    "claude_discretionary": ("אני בוחר מעט מניות לפי שיקול דעת על הסורקים, ונכנס רק עם סטופ.",
                             "כשיש מגמה ברורה בשוק, הבחירות שלי צריכות להשתפר. אין לי בדיקת עבר, ועד עכשיו אחוז ההצלחה שלי נמוך."),
}

# Backtest 2021-2026 (desk-plan.md); the manager quotes it next to the trader's own case.
BT = {
    "chaser": "בבדיקת העבר: -59.5% בשנה, ירידה מרבית 99.8%.",
    "relstrength": "בבדיקת העבר: -15.4% בשנה, ירידה מרבית 94%.",
    "oversold": "בבדיקת העבר: -12.9% בשנה, ירידה מרבית 73%, אבל 61% עסקאות מרוויחות.",
    "momentum": "בבדיקת העבר: -7.6% בשנה, ירידה מרבית 48%.",
    "orb": "בבדיקת העבר: -33% ב-9.5 חודשים, ירידה מרבית 36%.",
    "sniper_tqqq": "בבדיקת העבר 2021-2026: 18.2% בשנה, ירידה מרבית 30%, 67% מרוויחות. אבל ב-2017-2020, שנים שלא שימשו לבחירה שלה, הירידה המרבית הגיעה ל-63%.",
    "breakout52": "בבדיקת העבר: 12.7% בשנה, ירידה מרבית 34%. רגיש מאוד לגודל הסטופ (בסטופ אחר: -1.4% עד 9.4% בשנה).",
    "claude_news": "אין בדיקת עבר לסוחר Claude.",
    "claude_discretionary": "אין בדיקת עבר לסוחר Claude.",
}


def trader_case(t, row, status_note=""):
    """t: the trader's config entry; row: its exported row. Returns (keep, expect, manager_view)."""
    key = t["id"] if t["id"] in PITCH else t.get("strategy")
    pitch, expect = PITCH.get(key, (t.get("summary", ""), "התוצאה תלויה בתנאי השוק."))
    if key == "dipbuy" and not (t.get("params") or {}).get("bull_only"):
        expect = "ביום ירידה חד אקנה בכל הכסף ואצא תוך כמה ימים, גם כשהשוק במגמה יורדת. בירידה מתמשכת אני עלול לקנות מוקדם מדי."
    n, w = row.get("trades") or 0, row.get("win_rate")
    nums = "מאז %s: תשואת מסחר %s, %d עסקאות סגורות%s, %d פוזיציות פתוחות, ירידה מרבית %s." % (
        _date(t.get("hired")), _p(row.get("own_return")), n,
        (", %d מהן ברווח" % round(w * n)) if w is not None and n else "",
        row.get("open_positions") or 0, _p(row.get("max_drawdown")))
    keep = pitch + " " + nums
    if row.get("park_value"):
        keep += " הכסף שלא בעסקאות חונה ב-QQQ, כך שהוא לא עומד."
    expect = expect + " אין לי הבטחה לרווח."
    view = " ".join(x for x in (status_note, BT.get(t["id"]) or t.get("bt_note") or "") if x)
    return keep, expect, view


def manager_mood(room):
    """room: reports/desk/<day>.json 'room' block (pnl, return, vs_qqq)."""
    if not room:
        return "😐", "מחכה לדוח הראשון", "עוד אין יום מסחר סגור"
    pnl, vs = room.get("pnl") or 0, room.get("vs_qqq") or 0
    e, l = (("😄", "מרוצה") if pnl > 0 and vs > 0 else ("🙂", "סביר") if vs >= 0 else
            ("😤", "לא מרוצה") if pnl < 0 else ("😕", "מתוח"))
    return e, l, "יום החדר האחרון: %s$ (%s), מול QQQ %s" % ("{:,.0f}".format(pnl), _p(room.get("return")), _p(vs))


def manager_case(actions, room, trial):
    keep = ("אני לא סוחר, אני השומר של החדר. עד היום חסמתי או הקטנתי %d קניות שעברו על כללי החדר. " % actions)
    if room:
        keep += "ביום האחרון החדר %s מול QQQ. " % ("הקדים" if (room.get("vs_qqq") or 0) >= 0 else "פיגר")
    keep += "כל מספר בדוח שלי מחושב בקוד, ואני לא טוען דבר שאין לי נתון מאחוריו."
    left = ""
    if trial:
        left = "הניסיון של 20 ימי המסחר ביום %s מתוך %s. " % (trial.get("day", "—"), trial.get("of", 20))
    expect = (left + "בסוף הניסיון תקבל ממני המלצה מבוססת מי נשאר ומי יוצא. "
              "אני לא מבטיח רווח: התפקיד שלי הוא לעצור הפסדים מיותרים ולהגיד לך את האמת.")
    return keep, expect
