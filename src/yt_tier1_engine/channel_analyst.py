"""Measure the channel goal and choose one reversible editorial experiment."""
from datetime import date, timedelta
import json
import math
import os
from statistics import median

import httpx
from lxml import html

from . import db
from .job_control import checkpoint, Stopped


# Web content can confirm a known practice. It cannot supply a prompt or change code.
GUIDES = {
    "original": ("1311392", ("inauthentic content", "mass-produced"),
                 "Give the viewer an original explanation or comparison. Reject templated retellings."),
    "promise": ("141805", ("thumbnails", "accurately represent"),
                "Match the title and thumbnail to a result the video actually demonstrates."),
    "intro": ("9314415", ("first 30 seconds", "intro"),
              "Check whether the opening delivers the title promise in the first 30 seconds."),
}
STRATEGIES = {
    "baseline": "Keep a baseline. Show one concrete viewer decision and collect more audience data.",
    "opening": "Test showing the consequence before the explanation. Pay off the title visually in the first 30 seconds.",
    "pacing": "Test a shorter setup. Move the next sourced reveal ahead of the weakest transition.",
    "regional": "Test an explicitly sourced local buying decision in one target market. Never infer local facts.",
}


def goal():
    try:
        value = float(os.getenv("STORYFOUNDRY_MONTHLY_GOAL_USD", "2000"))
        return value if math.isfinite(value) and value > 0 else 2000
    except ValueError:
        return 2000


def link(code):
    return f"https://support.google.com/youtube/answer/{GUIDES[code][0]}?hl=en"


def guidance(previous, today):
    """Recheck only known official pages once per week. Keep failures visible."""
    stamp = today.isoformat()
    if previous.get("attempted", "") > (today - timedelta(days=7)).isoformat():
        return previous
    verified = {}
    for code, (_, phrases, _) in GUIDES.items():
        checkpoint()
        try:
            response = httpx.get(link(code), timeout=5, follow_redirects=False)
            response.raise_for_status()
            doc = html.fromstring(response.content)
            text = " ".join(" ".join(doc.xpath("//body//text()[not(parent::script or parent::style)]")).lower().split())
            if all(phrase in text for phrase in phrases):
                verified[code] = stamp
        except (httpx.HTTPError, ValueError, html.etree.ParserError):
            checked = previous.get("verified", {}).get(code)
            if checked and checked >= (today - timedelta(days=30)).isoformat():
                verified[code] = checked
    return {"attempted": stamp, "verified": verified}


def revenue(service, today):
    """Compare calendar months in USD. Missing rows or grants are unknown, never zero."""
    last = today.replace(day=1) - timedelta(days=1)
    result = {"month": last.strftime("%Y-%m"), "usd": None, "status": "Permission needed"}
    from .upload_yt import REVENUE_SCOPE
    credentials = getattr(getattr(service, "_http", None), "credentials", None)
    if credentials is None or credentials.has_scopes([REVENUE_SCOPE]) is not True:
        return result
    try:
        rows = service.reports().query(
            ids="channel==MINE", startDate=last.replace(day=1).isoformat(),
            endDate=last.isoformat(), metrics="estimatedRevenue", currency="USD"
        ).execute().get("rows")
        if not rows:
            result["status"] = "No revenue reported"
        else:
            amount = float(rows[0][0])
            if not math.isfinite(amount):
                raise ValueError("Invalid revenue")
            result.update(usd=round(amount, 2), status="Estimated revenue")
    except Stopped:
        raise
    except Exception:
        result["status"] = "Revenue unavailable"
    return result


def experiment(snapshot, trials):
    """Compare within one window. These are local sampling rules, independent of YouTube cutoffs."""
    measured = {int(k): v["analytics"] for k, v in snapshot.items() if v["analytics"]}
    eligible = {k: row for k, row in measured.items()
                if sum(row["market_views"].values()) >= 100}
    result = dict(strategy="baseline", eligible=len(eligible), measured=len(measured),
                  views=sum(r["views"] for r in measured.values()),
                  target_views=sum(sum(r["market_views"].values()) for r in measured.values()),
                  reason="Need at least two documentaries with 100 reported target-market views each.")
    if len(eligible) < 2:
        return result

    # Compare only deployed trials against a separate baseline in the same window.
    control = [r["percentage"] for k, r in eligible.items() if trials.get(k, "baseline") == "baseline"]
    for name in ("opening", "pacing", "regional"):
        test = [r["percentage"] for k, r in eligible.items() if trials.get(k) == name]
        if len(test) >= 3 and len(control) >= 3:
            gap = median(test) - median(control)
            if gap <= -5:
                result["reason"] = (f"Pause {name}. Median percentage viewed was {abs(gap):.1f} points "
                                    "below baseline. This comparison cannot establish the cause.")
                return result

    intros = [r["intro"] for r in eligible.values() if r["intro"] is not None]
    drops = [(r["drop"], k) for k, r in eligible.items() if r["drop"]]
    if len(intros) >= 2 and median(intros) < 65:
        result.update(strategy="opening", reason=f"Median 30-second watch ratio was {median(intros):.1f}% across {len(intros)} films.")
    elif drops and max(drops)[0][0] >= 8:
        (gap, start, end), vid = max(drops)
        result.update(strategy="pacing", reason=f"#{vid} dropped {gap:.1f} points around {start:.0f}–{end:.0f}% of runtime.")
    elif sum(r["share"] + 100 * (r["unknown_geography"] or 0) / r["views"] < 50
             for r in eligible.values() if r["share"] is not None and r["unknown_geography"] is not None) >= 2:
        result.update(strategy="regional", reason="Even including hidden geography, target share was below half on multiple films.")
    else:
        result["reason"] = "No clear reason to change the baseline from this sample."
    return result


def diagnostics(snapshot):
    """Distinguish an observed issue from an explanation we cannot establish."""
    lines = []
    for key, record in snapshot.items():
        item = record["analytics"]
        if not item:
            lines.append(f"#{int(key)} has no reported views in this window. Reporting may lag.")
            continue
        target = sum(item["market_views"].values())
        summary = (f"#{int(key)} · {item['views']} views · {item['percentage']:.1f}% average viewed. ")
        if target < 100:
            detail = "Insufficient target-market evidence to judge the topic or opening."
        elif item["intro"] is None and not item["drop"]:
            detail = "No retention detail available. Wait for a new report before changing pacing."
        elif item["intro"] is not None and item["intro"] < 65:
            detail = f"30-second ratio {item['intro']:.1f}%. Check the opening against the title promise."
        elif item["drop"] and item["drop"][0] >= 8:
            gap, left, right = item["drop"]
            detail = f"Inspect the {gap:.1f} point retention drop at {left:.0f}–{right:.0f}% of runtime."
        else:
            detail = "No major measured drop identified. Compare with the next similar documentary."
        lines.append(summary + detail)
    return lines


def latest(con):
    row = con.execute("SELECT evidence FROM channel_reviews ORDER BY end_date DESC LIMIT 1").fetchone()
    return json.loads(row[0]) if row else {}


def record(database, snapshot, service, end):
    with db._connect(database) as con:
        previous = latest(con)
        trials = dict(con.execute("SELECT video_id,strategy FROM coaching_trials"))
    today = end + timedelta(days=1)
    result = experiment(snapshot, trials)
    result.update(end=end.isoformat(), diagnostics=diagnostics(snapshot), income=revenue(service, today),
                  guidance=guidance(previous.get("guidance", {}), today))
    with db._connect(database) as con:
        con.execute("INSERT OR REPLACE INTO channel_reviews VALUES(?,?,?)",
                    (end.isoformat(), db._utc_now(), json.dumps(result)))
    return result


def status(con):
    data = latest(con)
    data["goal"] = goal()
    amount = data.get("income", {}).get("usd")
    if amount is not None:
        data["gap"] = round(max(0, data["goal"] - amount), 2)
        data["progress"] = round(100 * amount / data["goal"], 1)
    stale = data.get("end", "") < (date.today() - timedelta(days=14)).isoformat()
    data["stale"] = bool(data.get("end") and stale)
    if stale:
        data["strategy"] = "baseline"
        data["reason"] = "Refresh the 28-day audience report to update coaching."
    data["instruction"] = STRATEGIES[data["strategy"]]
    data["sources"] = [
        dict(code=code, url=link(code), checked=stamp, tip=GUIDES[code][2])
        for code, stamp in data.get("guidance", {}).get("verified", {}).items()
        if code in GUIDES and stamp >= (date.today() - timedelta(days=30)).isoformat()]
    return data
