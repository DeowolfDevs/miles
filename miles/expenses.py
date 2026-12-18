"""Road expenses and per-diem days, with a monthly export for taxes.

Receipt photos are kept in receipts/<YYYY-MM>/ next to Miles's other files. The export is a
CSV a tax preparer can open in Excel; Miles doesn't give tax advice.
"""

import csv
import io
import time
from datetime import date

from . import config, db, paths

CATEGORIES = ("fuel", "meals", "lodging", "parking & tolls", "scales", "truck repair & supplies",
              "phone & internet", "showers & laundry", "other")


def _category(c):
    c = (c or "other").strip().lower()
    for known in CATEGORIES:
        if c == known or c in known.split(" & ") or known.startswith(c):
            return known
    return "other"


def _day(text):
    return date.fromisoformat(str(text).strip()[:10]).isoformat()


def log(day, category, amount, vendor="", place="", gallons=None, notes="", who="", receipt=""):
    cur = db.execute("INSERT INTO expenses (day, category, amount, vendor, place, gallons, notes, who, receipt, created) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (_day(day), _category(category), round(float(amount), 2), vendor.strip(), place.strip(),
                      None if gallons in (None, "") else round(float(gallons), 3), notes.strip(), who,
                      receipt, time.time()))
    return db.query("SELECT * FROM expenses WHERE id = ?", (cur.lastrowid,))[0]


def remove(expense_id):
    return db.execute("DELETE FROM expenses WHERE id = ?", (int(expense_id),)).rowcount > 0


def describe(e):
    extra = f", {e['gallons']:g} gal" if e["gallons"] else ""
    where = f" @ {e['vendor']}" if e["vendor"] else ""
    place = f" ({e['place']})" if e["place"] else ""
    return f"#{e['id']} {e['day']} {e['category']} ${e['amount']:,.2f}{where}{place}{extra}" \
           + (" 🧾" if e["receipt"] else "")


def set_per_diem(day, kind="full", who=""):
    kind = kind if kind in ("full", "partial", "none") else "full"
    if kind == "none":
        db.execute("DELETE FROM per_diem WHERE day = ? AND who = ?", (_day(day), who))
    else:
        db.execute("INSERT INTO per_diem (day, who, kind) VALUES (?,?,?) "
                   "ON CONFLICT(day, who) DO UPDATE SET kind = excluded.kind", (_day(day), who, kind))


def month_range(month):
    """'2026-12' -> ('2026-12-01', '2026-12-31')."""
    y, m = (int(x) for x in month.split("-")[:2])
    import calendar
    return f"{y:04d}-{m:02d}-01", f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"


def month_rows(month, who=None):
    a, b = month_range(month)
    sql, args = "SELECT * FROM expenses WHERE day BETWEEN ? AND ?", [a, b]
    if who:
        sql += " AND who = ?"
        args.append(who)
    return db.query(sql + " ORDER BY day, id", args)


def per_diem_rows(month, who=None):
    a, b = month_range(month)
    sql, args = "SELECT * FROM per_diem WHERE day BETWEEN ? AND ?", [a, b]
    if who:
        sql += " AND who = ?"
        args.append(who)
    return db.query(sql + " ORDER BY day", args)


def per_diem_total(rows):
    pd = config.load().get("per_diem") or {}
    rate, pct = float(pd.get("rate", 80)), float(pd.get("partial_pct", 75)) / 100
    full = sum(1 for r in rows if r["kind"] == "full")
    partial = sum(1 for r in rows if r["kind"] == "partial")
    return full, partial, round(full * rate + partial * rate * pct, 2), rate


def summary(month, who=None):
    rows = month_rows(month, who)
    pdays = per_diem_rows(month, who)
    if not rows and not pdays:
        return f"Nothing logged for {month} yet."
    totals = {}
    for e in rows:
        totals[e["category"]] = totals.get(e["category"], 0) + e["amount"]
    out = [f"Expenses for {month}:"]
    out += [f"• {c}: ${v:,.2f}" for c, v in sorted(totals.items(), key=lambda kv: -kv[1])]
    out.append(f"Total spent: ${sum(totals.values()):,.2f} ({len(rows)} entries, "
               f"{sum(1 for e in rows if e['receipt'])} with receipts)")
    gallons = sum(e["gallons"] or 0 for e in rows)
    if gallons:
        out.append(f"Fuel: {gallons:,.1f} gallons")
    full, partial, amount, rate = per_diem_total(pdays)
    if full or partial:
        out.append(f"Per diem: {full} full + {partial} partial days ≈ ${amount:,.2f} at ${rate:g}/day")
    return "\n".join(out)


def export_csv(month, who=None):
    """A spreadsheet of the month: every expense, then the per-diem days and totals."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Category", "Amount", "Vendor", "Location", "Gallons", "Notes", "Who", "Receipt file"])
    rows = month_rows(month, who)
    for e in rows:
        w.writerow([e["day"], e["category"], f"{e['amount']:.2f}", e["vendor"], e["place"],
                    "" if e["gallons"] is None else e["gallons"], e["notes"], e["who"], e["receipt"]])
    w.writerow([])
    w.writerow(["Category totals"])
    totals = {}
    for e in rows:
        totals[e["category"]] = totals.get(e["category"], 0) + e["amount"]
    for c, v in sorted(totals.items()):
        w.writerow(["", c, f"{v:.2f}"])
    w.writerow(["", "TOTAL", f"{sum(totals.values()):.2f}"])
    pdays = per_diem_rows(month, who)
    if pdays:
        full, partial, amount, rate = per_diem_total(pdays)
        w.writerow([])
        w.writerow(["Per diem days", "Kind", "Who"])
        for r in pdays:
            w.writerow([r["day"], r["kind"], r["who"]])
        w.writerow(["", f"{full} full, {partial} partial at ${rate:g}/day", f"{amount:.2f}"])
    w.writerow([])
    w.writerow(["Made by MILES. Check the per-diem rate and what's deductible with your tax preparer."])
    return buf.getvalue()


def save_receipt(content, ext="jpg", day=None):
    day = day or date.today().isoformat()
    folder = paths.receipts_dir() / day[:7]
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{day}_{int(time.time() * 1000) % 10_000_000}.{ext}"
    (folder / name).write_bytes(content)
    return f"{day[:7]}/{name}"
