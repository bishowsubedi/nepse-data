#!/usr/bin/env python3
"""
NEPSE "Today's Price" -> data/YYYY-MM-DD.csv   (बजार बन्द भएपछि, GitHub Actions बाट)

  python fetch_nepse.py            # सामान्य: आजको फाइल बनाउँछ (बजार बन्द भइसकेको र फाइल नभएको बेला मात्र)
  python fetch_nepse.py --probe    # निदान: केही नलेखी, स्रोतले के दिन्छ देखाउँछ (पहिलो पटक यही चलाउनुहोस्)

फाइलको ढाँचा नेप्सेको "Today's Price" CSV सँग उस्तै (१९ स्तम्भ) छ, त्यसैले NEPSE Master एपले सिधै पढ्छ।
नेटवर्कबाट डाटा तान्ने भाग (fetch_records) मात्र बाहिरी लाइब्रेरीमा भर पर्छ; बाँकी (जाँच, CSV, index) अलग
र परीक्षण गरिएको छ।
"""
import csv
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

HEADER = ["Id", "Business Date", "Security Id", "Symbol", "Security Name", "Open Price", "High Price",
          "Low Price", "Close Price", "Total Traded Quantity", "Total Traded Value",
          "Previous Day Close Price", "Fifty Two Week High", "Fifty Two Week Low", "Last Updated Time",
          "Last Updated Price", "Total Trades", "Average Traded Price", "Market Capitalization"]

NPT = dt.timezone(dt.timedelta(hours=5, minutes=45))
DATA = Path(os.environ.get("NEPSE_DATA_DIR", "data"))
MIN_ROWS = int(os.environ.get("NEPSE_MIN_ROWS", "100"))   # यसभन्दा कम पङ्क्ति भए आधा-अधुरो मानेर अस्वीकार
CLOSE_MIN = 15 * 60 + 5                                  # १५:०५ NPT अघि चलाए केही नगर्ने (बजार १५:०० मा बन्द)


def norm(k):
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


REQUIRED = [norm(x) for x in ("Business Date", "Symbol", "Open Price", "High Price", "Low Price",
                              "Close Price", "Total Traded Quantity", "Total Traded Value",
                              "Previous Day Close Price")]


class SchemaError(RuntimeError):
    pass


def now_npt():
    return dt.datetime.now(dt.timezone.utc).astimezone(NPT)


def log(*a):
    print(*a, flush=True)


def fmt(v):
    if v is None:
        return ""
    return str(v)


def unwrap(res):
    if isinstance(res, dict):
        for k in ("content", "data", "items", "result"):
            if isinstance(res.get(k), list):
                return res[k]
        return []
    return res if isinstance(res, list) else []


def to_rows(records):
    """API का रेकर्ड (कुनै पनि अक्षर-शैली) -> CSV का १९ स्तम्भका पङ्क्ति।"""
    rows = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        n = {norm(k): v for k, v in rec.items()}
        missing = [k for k in REQUIRED if k not in n]
        if missing:
            raise SchemaError("आवश्यक फिल्ड छैनन्: %s ; भएका फिल्ड: %s" % (missing, sorted(n)))
        rows.append([fmt(n.get(norm(h), "")) for h in HEADER])
    return rows


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".csv.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(HEADER)
        w.writerows(rows)
    os.replace(tmp, path)          # आधा लेखिएको फाइल कहिल्यै नदेखिने गरी


def update_index(now):
    """data/ मा भएका सबै YYYY-MM-DD.csv बाट index.json पुनर्निर्माण (हातले राखेका पुराना फाइल पनि समेटिन्छ)।"""
    dates = sorted(p.stem for p in DATA.glob("????-??-??.csv") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem))
    tmp = DATA / "index.json.tmp"
    tmp.write_text(json.dumps({"dates": dates, "updated": now.isoformat()}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, DATA / "index.json")
    return dates


# ---------------------------------------------------------------- नेटवर्क (परीक्षण नगरिएको भाग)
# लाइब्रेरी: https://github.com/basic-bgnr/NepseUnofficialApi  (pip install git+https://github.com/basic-bgnr/NepseUnofficialApi)
# विधिको नाम संस्करणअनुसार फरक हुन सक्छ, त्यसैले सही फिल्ड (खुला/उच्च/न्यून/बन्द/पूर्व-बन्द) दिने विधि आफैं खोज्छ।
CANDIDATES = ("getTodaysPrice", "getTodayPrice", "_getTodaysPrice")


def fetch_records():
    from nepse import Nepse  # noqa: WPS433
    n = Nepse()
    try:
        n.setTLSVerification(False)   # नेप्सेको SSL प्रमाणपत्र समस्या; सार्वजनिक डाटा मात्र पढिन्छ, कुनै गोप्य कुरा पठाइँदैन
    except Exception:
        pass
    pub = [m for m in dir(n) if "price" in m.lower() and not m.startswith("_")]
    order = [c for c in CANDIDATES if hasattr(n, c)] + [m for m in pub if m not in CANDIDATES]
    notes = []
    # मुख्य विधि: getPriceVolumeHistory(business_date) — नेप्सेको "Today's Price" (१९ फिल्ड, ५०० सम्म)।
    # मिति दिनैपर्छ (None दिँदा "NepseInvalidClientRequest")। निदानमा आजको मिति नआए अघिल्ला कारोबार दिन पनि जाँचिन्छ।
    if hasattr(n, "getPriceVolumeHistory"):
        d0 = now_npt().date()
        days = [d0]
        if "--probe" in sys.argv:
            d = d0
            while len(days) < 6:
                d -= dt.timedelta(days=1)
                if d.weekday() not in (4, 5):
                    days.append(d)
        for d in days:
            try:
                recs = unwrap(n.getPriceVolumeHistory(d.isoformat()))
            except Exception as e:  # noqa: BLE001
                notes.append("getPriceVolumeHistory(%s): %s: %s" % (d, type(e).__name__, e))
                continue
            if recs and isinstance(recs[0], dict) and all(k in {norm(x) for x in recs[0]} for k in REQUIRED):
                log("स्रोत विधि: getPriceVolumeHistory | मिति:", d, "| रेकर्ड:", len(recs))
                return recs
            notes.append("getPriceVolumeHistory(%s): %s" % (d, sorted(recs[0]) if recs and isinstance(recs[0], dict) else "खाली"))
    order = [m for m in order if m != "getPriceVolumeHistory"]
    for name in order:
        try:
            recs = unwrap(getattr(n, name)())
        except TypeError as e:
            notes.append("%s: आर्गुमेन्ट चाहिन्छ (%s)" % (name, e))
            continue
        except Exception as e:  # noqa: BLE001
            notes.append("%s: %s: %s" % (name, type(e).__name__, e))
            continue
        if recs and isinstance(recs[0], dict) and all(k in {norm(x) for x in recs[0]} for k in REQUIRED):
            log("स्रोत विधि:", name, "| रेकर्ड:", len(recs))
            return recs
        notes.append("%s: फिल्ड मिलेनन् (%s)" % (name, sorted(recs[0]) if recs and isinstance(recs[0], dict) else "खाली"))
    raise RuntimeError("सही फिल्डसहित Today's Price दिने विधि भेटिएन.\nप्रयास: " + " | ".join(notes) +
                       "\nउपलब्ध 'price' विधिहरू: " + ", ".join(pub))


def probe(fetch):
    log("PROBE — python", sys.version.split()[0])
    try:
        recs = fetch()
    except Exception as e:  # noqa: BLE001
        log("PROBE असफल:", type(e).__name__, e)
        return 1
    rows = to_rows(recs)
    dates = sorted({r[1][:10] for r in rows})
    log("PROBE सफल: रेकर्ड", len(rows), "| Business Date:", dates, "| पहिलो:", rows[0][3] if rows else None)
    return 0


# ---------------------------------------------------------------- मुख्य प्रवाह
def run(fetch=None, now=None):
    now = now or now_npt()
    d = now.date().isoformat()
    if now.weekday() in (4, 5):                      # शुक्र, शनि बन्द
        log("बजार बन्द दिन (शुक्र/शनि) —", d)
        return 0
    out = DATA / (d + ".csv")
    if out.exists():
        log("फाइल पहिल्यै छ:", out)
        update_index(now)
        return 0
    if now.hour * 60 + now.minute < CLOSE_MIN:
        log("बजार अझै बन्द भएको छैन (१५:०५ NPT पछि चलाउनुहोस्) —", now.strftime("%H:%M"))
        return 0
    rows = to_rows((fetch or fetch_records)())
    dates = {r[1][:10] for r in rows}
    if dates != {d}:
        log("स्रोतको Business Date %s, अपेक्षित %s — बिदा वा अझै अपडेट भएको छैन; पछि फेरि प्रयास हुन्छ" % (sorted(dates), d))
        return 0
    if len(rows) < MIN_ROWS:
        raise RuntimeError("पङ्क्ति कम (%d < %d) — आधा-अधुरो डाटा सुरक्षाका लागि अस्वीकार" % (len(rows), MIN_ROWS))
    bad = sum(1 for r in rows if not (float(r[8] or 0) > 0))
    if bad > len(rows) * 0.2:
        raise RuntimeError("बन्द मूल्य शून्य/खाली पङ्क्ति धेरै (%d/%d)" % (bad, len(rows)))
    write_csv(out, rows)
    idx = update_index(now)
    log("लेखियो:", out, "| पङ्क्ति:", len(rows), "| index मा", len(idx), "दिन")
    return 0


if __name__ == "__main__":
    if "--probe" in sys.argv:
        sys.exit(probe(fetch_records))
    sys.exit(run())
