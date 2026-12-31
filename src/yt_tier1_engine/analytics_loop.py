"""Build weekly script feedback from channel-owned YouTube uploads."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from yt_tier1_engine.db import get_script_package, uploaded_videos
from yt_tier1_engine.ingest import MARKETS, SAMPLE_HEADER
from yt_tier1_engine.job_control import Stopped, checkpoint
from yt_tier1_engine.packaging_judge import packaging_checks
from yt_tier1_engine.upload_yt import youtube_credentials

METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,"
    "averageViewPercentage,subscribersGained"
)
TIER_ONE = frozenset(MARKETS)


@dataclass(frozen=True)
class Performance:
    label: str
    views: int
    minutes: float
    duration: float
    percentage: float
    subscribers: int
    share: float | None
    drop: tuple[float, float, float] | None
    intro: float | None = None
    market_views: dict[str, int] = field(default_factory=dict)
    unknown_geography: int | None = None


def _service() -> Any:
    try:
        from googleapiclient.discovery import build
    except ImportError as error:
        raise RuntimeError('Install YouTube support with pip install ".[youtube]"') from error
    return build("youtubeAnalytics", "v2", credentials=youtube_credentials(analytics=True))


def _rows(request, optional=None, label=""):
    """One bounded retry on these read-only reports. Keep optional outages explicit."""
    checkpoint()
    try:
        return request.execute(num_retries=1).get("rows") or []
    except Stopped:
        raise
    except Exception as error:
        status = getattr(getattr(error, "resp", None), "status", None)
        if optional is None or not (status in {500, 502, 503, 504} or isinstance(error, TimeoutError)):
            raise
        optional.append(label)
        return []


def _measure(service: Any, label: str, video_id: str, start: date, end: date,
             runtime: int = 0, unavailable: list[str] | None = None) -> Performance | None:
    def query(metrics: str, **options: str) -> list[list[Any]]:
        request = service.reports().query(
            ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
            filters=f"video=={video_id}", metrics=metrics, **options,
        )
        return _rows(request, unavailable if options else None,
                     f"{label} " + ("geography" if options.get("dimensions") == "country" else "retention"))

    totals = query(METRICS)
    if not totals or not totals[0][0]:
        return None
    views, minutes, duration, percentage, subscribers = totals[0]
    countries = query("views", dimensions="country")
    market_views = {country: count for country, count in countries if country in TIER_ONE}
    tier_views = sum(market_views.values())
    known = sum(count for country, count in countries if country != "ZZ")
    curve = sorted(query("audienceWatchRatio", dimensions="elapsedVideoTimeRatio"))
    drops = [
        (100 * (before - after), 100 * left, 100 * right)
        for (left, before), (right, after) in zip(curve, curve[1:])
        if before > after
    ]
    intro = None
    if curve and runtime >= 30:
        position, ratio = min(curve, key=lambda pair: abs(pair[0] * runtime - 30))
        if abs(position * runtime - 30) <= max(1, runtime * .01):
            intro = round(100 * ratio, 1)
    return Performance(
        label, views, minutes, duration, percentage, subscribers,
        100 * tier_views / views if known else None, max(drops, default=None), intro,
        market_views, max(0, views - known),
    )


def _report(rows: list[Performance], missing: list[str], start: date, end: date, sample: bool) -> str:
    lines = [
        SAMPLE_HEADER if sample else "# YouTube feedback", "",
        f"{start} through {end} (inclusive)", "",
    ]
    if sample:
        lines.extend(["**Offline example. All figures are fictional.**", ""])
    ranked = sorted(rows, key=lambda item: (item.percentage, item.views), reverse=True)
    if len(ranked) > 1:
        for name, item in (("Top", ranked[0]), ("Bottom", ranked[-1])):
            lines.append(f"- {name} by average viewed — {item.label} ({item.percentage:.1f}%)")
    elif ranked:
        lines.append("Only one video has views. No comparison yet.")
    else:
        lines.append("No uploaded videos with reported views in this window.")
    if missing:
        lines.append("No Analytics rows with views for " + ", ".join(missing)
                     + ". Reporting may lag behind lifetime counts.")

    # Editorial sampling guard, not a recommendation threshold.
    established = [item for item in ranked if sum(item.market_views.values()) >= 100]
    declines = [item for item in established if item.drop]
    advice = "Introduce the first unanswered question within 15 seconds."
    if declines:
        item = max(declines, key=lambda row: row.drop[0])
        _, left, right = item.drop
        advice = (f"Review {item.label} at {left:.0f}–{right:.0f}% of runtime. "
                  "Move the next reveal ahead of that transition and trim the setup.")
    example = f" from {established[0].label}" if len(established) > 1 else ""
    lines.extend([
        "", "## Three experiments for the next batch", "",
        f"1. Test the opening structure{example} with a title and thumbnail promising one concrete outcome.",
        f"2. {advice}",
        "3. Show the subject on the thumbnail. Use a concrete phrase that makes sense without the narration.",
        "", "## Per-video results", "",
        "Tier-1 share uses reported US/GB/CA/AU views divided by all views. "
        "Hidden geography may lower it. Drop-offs show the largest decline between "
        "successive audience watch ratios in percentage points (pp). "
        "A dash means unavailable or no observed decline.", "",
        "| Video | Views | Watch min | Avg sec | Avg viewed | Subs gained | Tier-1 | Retention drop-off |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ])
    for item in ranked:
        share = "—" if item.share is None else f"{item.share:.1f}%"
        drop = "—"
        if item.drop:
            points, left, right = item.drop
            drop = f"{points:.1f} pp at {left:.0f}–{right:.0f}%"
        lines.append(
            f"| {item.label} | {item.views} | {item.minutes:.1f} | {item.duration:.1f} | "
            f"{item.percentage:.1f}% | {item.subscribers} | {share} | {drop} |"
        )
    lines.extend(["", "## Target audience", "",
                  "US, UK (GB), Canada and Australia. Missing countries are not assumed to have zero views. "
                  "The reported share is a lower bound. Retention above covers all viewers."])
    if len(established) < 2:
        lines.append("Insufficient target-market data to favor a topic. Test a concrete local decision "
                     "and verify regional details with primary sources.")
    for item in ranked:
        if item.unknown_geography is not None:
            split = ", ".join(f"{code} {item.market_views.get(code, '—')}" for code in MARKETS)
            lines.append(f"- {item.label} reported views by market — {split}. Unattributed {item.unknown_geography}.")
    return "\n".join(lines) + "\n"


def _video_stats(ids: list[str]) -> dict[str, dict]:
    from googleapiclient.discovery import build
    api = build("youtube", "v3", credentials=youtube_credentials(analytics=True))
    stats = {}
    for start in range(0, len(ids), 50):
        response = api.videos().list(
            part="statistics,contentDetails", id=",".join(ids[start:start + 50]),
            fields="items(id,statistics(viewCount,likeCount,commentCount),contentDetails(duration))",
        ).execute()
        for video in response.get("items", []):
            counts = video.get("statistics", {})
            values = {key: int(counts[key]) if key in counts else None
                      for key in ("viewCount", "likeCount", "commentCount")}
            duration = video.get("contentDetails", {}).get("duration", "")
            match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration)
            values["runtime"] = sum(int(x or 0) * scale for x, scale in
                                    zip(match.groups(), (3600, 60, 1))) if match else 0
            stats[video["id"]] = values
    return stats


def saved_performance(database_path: Path, video_id: int) -> dict | None:
    try:
        snapshot = json.loads(database_path.with_name("youtube_performance.json").read_text(encoding="utf8"))
        return snapshot[str(video_id)]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def collect(database_path, start, end, *, refresh, report_progress, allow_partial=False):
    """Read a window without replacing the dashboard's 28-day files."""
    rows, missing, unavailable, snapshot = [], [], [], {}
    service = None
    uploads = uploaded_videos(database_path)
    report_progress(5, "Reading YouTube video totals" if refresh else "Loading uploads")
    stats = _video_stats([v for _, v in uploads if re.fullmatch(r"[a-zA-Z0-9_-]+", v)]) if refresh and uploads else {}
    captured = datetime.now().astimezone().isoformat(timespec="seconds")
    for index, (local_id, video_id) in enumerate(uploads):
        label = f"#{local_id}"
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", video_id):
            missing.append(label)
            continue
        if service is None:
            service = _service()
        report_progress(20 + round(70 * index / len(uploads)), f"Checking watch data for video #{local_id}")
        try:
            counts = stats.get(video_id, {})
            item = _measure(service, label, video_id, start, end, counts.get("runtime", 0), unavailable)
            if refresh:
                sources = _rows(service.reports().query(
                    ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
                    filters=f"video=={video_id}", dimensions="insightTrafficSourceType",
                    metrics="views,estimatedMinutesWatched",
                ), unavailable, f"{label} traffic sources")
                snapshot[str(local_id)] = {
                    "captured": captured, "start": str(start), "end": str(end),
                    "counts": counts, "analytics": asdict(item) if item else None,
                    "sources": sorted(sources, key=lambda row: row[1], reverse=True),
                }
        except Stopped:
            raise
        except Exception as error:
            if allow_partial:
                unavailable.append(f"{label} analytics")
                continue
            raise RuntimeError(f"YouTube Analytics failed for {label} ({type(error).__name__}).") from error
        if item:
            rows.append(item)
        else:
            missing.append(label)
    return service, captured, rows, missing, unavailable, snapshot


def write_feedback(database_path: Path, output: Path, *, days: int = 28, dry_run: bool = False,
                   refresh: bool = False, progress: Callable[[int, str], None] | None = None) -> Path:
    database_path = Path(database_path)
    report_progress = progress or (lambda percent, message: None)
    snapshot = {}
    if days < 1 or days >= date.today().toordinal():
        raise ValueError("--days must be a positive number of days within the calendar.")
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    rows = []
    missing, unavailable = [], []
    if dry_run:
        rows = [
            Performance("Sample A", 1200, 7200, 360, 60, 18, 72, (7, 22, 23)),
            Performance("Sample B", 800, 2400, 180, 30, 4, 41, (15, 4, 5)),
        ]
    else:
        service, captured, rows, missing, unavailable, snapshot = collect(
            database_path, start, end, refresh=refresh, report_progress=report_progress)

    report_progress(95, "Saving the local performance report")
    report = _report(rows, missing, start, end, dry_run)
    if unavailable:
        report += "\nTemporarily unavailable from YouTube — " + ", ".join(unavailable) + ".\n"
    if refresh and not dry_run and service is not None:
        from . import experiments
        try:
            version, evidence = experiments.refresh(database_path, service, start, end)
        except Stopped:
            raise
        except Exception:
            report += "\n## Shorts\nShorts metrics unavailable. Ranking unchanged.\n"
        else:
            report += "\n## Shorts\n" + experiments.summary(version, evidence) + "\n"
            for s in evidence["samples"]:
                report += (f"\n- #{s['video_id']} scene {s['scene']} · {s['views']} views · "
                           f"{s['retention']:.1f}% watched · {s['market_views']} target-market views · "
                           f"{s['subscribers']} subscribers")
            report += "\n"
    if snapshot and days == 28 and database_path.is_file():
        from . import channel_analyst
        try:
            analysis = channel_analyst.record(database_path, snapshot, service, end)
        except Stopped:
            raise
        except Exception:
            report += "\nChannel review unavailable. See the last saved review in Production team.\n"
        else:
            # Leave monetary figures in local SQLite, outside model prompts.
            report += ("\n## Documentary experiment\n" + analysis["reason"] + " "
                       + channel_analyst.STRATEGIES[analysis["strategy"]] + "\n")
            report += "".join(f"\n- {line}" for line in analysis["diagnostics"]) + "\n"
    if snapshot:
        report += "\n## Lifetime counts at " + captured + " (separate from Analytics)\n"
        for key, record in snapshot.items():
            views = record["counts"].get("viewCount")
            report += f"\n- #{key} — {views if views is not None else 'unavailable'} views"
            metrics = record["analytics"]
            if metrics and metrics["intro"] is not None:
                report += f". Approximate 30-second watch ratio in report window {metrics['intro']}%"
        report += "\n\nDo not infer title performance or topic demand from raw view counts alone.\n"
        report += "\n## Editorial checks on prior scripts (independent of viewer metrics)\n"
        for key in snapshot:
            script = json.loads(get_script_package(database_path, int(key)) or "{}")
            checks = packaging_checks(script)
            if checks:
                report += f"\n- #{key} " + " ".join(checks[:2]) + "\n"
        cache = database_path.with_name("youtube_performance.json")
        temporary = cache.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(snapshot, indent=2), encoding="utf8")
        temporary.replace(cache)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(report, encoding="utf-8")
    temporary.replace(output)
    return output
