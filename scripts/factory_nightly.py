"""Operator-armed, bounded nightly Docker batches and morning receipts.

No scheduler is installed, no auto-approval or retry, and no model/API call
outside the existing Docker worker launcher. Run tick periodically on WSL.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time as clock_time, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import factory_docker as docker
import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
from factory_worktree import FactoryError

MAX_NIGHTS = 7
MAX_APPROVAL_BYTES = 2 * 1024 * 1024
# Failed auth doesn't claim a lease; persist a hold across nights in this approval.
ATTEMPTED_FAILURES = {"subscription_auth_unconfirmed", "launch_rejected", "cli_failed",
                      "checkpoint_or_result_rejected", "timed_out", "log_limit",
                      "blocked", "stopped", "interrupted", "recovery_required",
                      "provider_unavailable"}


def now_utc():
    return datetime.now(timezone.utc)


def iso_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise FactoryError("Expected YYYY-MM-DD date.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise FactoryError("Invalid calendar date.") from exc


def clock(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
        raise FactoryError("Expected local HH:MM time.")
    try:
        return clock_time.fromisoformat(value)
    except ValueError as exc:
        raise FactoryError("Invalid local time.") from exc


def validate_schedule(value):
    if not isinstance(value, dict) or set(value) != {"timezone", "first_night", "last_night", "start", "end"}:
        raise FactoryError("Invalid nightly schedule fields.")
    if not isinstance(value["timezone"], str) or len(value["timezone"]) > 100:
        raise FactoryError("Invalid time zone.")
    try:
        ZoneInfo(value["timezone"])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise FactoryError("Use an installed IANA time zone.") from exc
    first, last = iso_day(value["first_night"]), iso_day(value["last_night"])
    if not 0 <= (last - first).days < MAX_NIGHTS:
        raise FactoryError("Approve at most seven consecutive nights.")
    start, end = clock(value["start"]), clock(value["end"])
    minutes = ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) % 1440
    if not 15 <= minutes <= 720:
        raise FactoryError("Window must be 15 minutes to 12 hours.")
    return value


def unique_local(day, time, zone):
    naive = datetime.combine(day, time)
    utc_values = set()
    for fold in (0, 1):
        candidate = naive.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if candidate.astimezone(zone).replace(tzinfo=None) == naive:
            utc_values.add(candidate)
    if len(utc_values) != 1:
        raise FactoryError("Ambiguous/nonexistent local time; choose a non-DST-boundary window.")
    return utc_values.pop()


@dataclass(frozen=True)
class Window:
    date: str
    start: datetime
    end: datetime


def window_for(schedule, day):
    zone = ZoneInfo(schedule["timezone"])
    start, end = clock(schedule["start"]), clock(schedule["end"])
    start_at = unique_local(day, start, zone)
    end_at = unique_local(day + timedelta(days=end <= start), end, zone)
    seconds = (end_at - start_at).total_seconds()
    if not 900 <= seconds <= 43200:
        raise FactoryError("Actual time window exceeds approved duration.")
    return Window(day.isoformat(), start_at, end_at)


def active_window(schedule, now):
    local_day = now.astimezone(ZoneInfo(schedule["timezone"])).date()
    first, last = iso_day(schedule["first_night"]), iso_day(schedule["last_night"])
    for day in (local_day - timedelta(days=1), local_day):
        if first <= day <= last:
            window = window_for(schedule, day)
            if window.start <= now < window.end:
                return window
    return None


def manifest_pin(state):
    data = json.dumps({"repo": state["repo"], "manifest": state["manifest"]},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def private_nightly(root, create=False):
    scheduler.private_root(root)
    folder = root / "nightly"
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    scheduler.private_root(folder)
    windows = folder / "windows"
    if create:
        windows.mkdir(mode=0o700, exist_ok=True)
    scheduler.private_root(windows)
    return folder


def lock_busy(root):
    # Same lock as interactive launcher; no separate competing scheduler.
    return launcher.launcher_lock(root)


def validate_approval(approval):
    keys = {"id", "armed_at", "schedule", "plan", "docker", "manifest_sha256",
            "docker_acceptance_evidence", "subscription_only", "isolated_environment"}
    if not isinstance(approval, dict) or set(approval) != keys:
        raise FactoryError("Invalid nightly approval.")
    if (not isinstance(approval["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", approval["id"])
            or not isinstance(approval["manifest_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", approval["manifest_sha256"])
            or approval["subscription_only"] is not True
            or approval["isolated_environment"] is not True):
        raise FactoryError("Missing or invalid operator confirmation.")
    validate_schedule(approval["schedule"])
    docker.config(approval["docker"])
    scheduler.nonempty(approval["docker_acceptance_evidence"])
    return approval


def arm(root, schedule, plan, docker_config, evidence, isolated, subscription, now=None):
    if isolated is not True or subscription is not True:
        raise FactoryError("Operator must confirm actual isolation and subscription-only account settings.")
    validate_schedule(schedule)
    docker.config(docker_config)
    scheduler.nonempty(evidence)
    now = now or now_utc()
    today = now.astimezone(ZoneInfo(schedule["timezone"])).date()
    if iso_day(schedule["first_night"]) < today:
        raise FactoryError("Do not arm a schedule retroactively.")
    if iso_day(schedule["first_night"]) > today + timedelta(days=30):
        raise FactoryError("Approve near-term windows only (within 30 days).")
    # Validate every window before recording approval (DST and real duration).
    for i in range((iso_day(schedule["last_night"]) - iso_day(schedule["first_night"])).days + 1):
        window_for(schedule, iso_day(schedule["first_night"]) + timedelta(days=i))
    with lock_busy(root):
        with scheduler.locked(root) as state:
            launcher.validate_plan(plan, state)
            if any(item["resume_evidence"] is not None for item in plan["tasks"].values()):
                raise FactoryError("Blocked tasks require explicit manual resume, not a nightly plan.")
            if any(r["status"] in ("running", "provisioning") for r in state["records"].values()):
                raise FactoryError("Reconcile outstanding worker leases before arming.")
            pin = manifest_pin(state)
        folder = private_nightly(root, create=True)
        approval = {"id": secrets.token_hex(16), "armed_at": now.isoformat(),
                    "schedule": schedule, "plan": plan, "docker": docker_config,
                    "manifest_sha256": pin, "docker_acceptance_evidence": evidence,
                    "subscription_only": subscription, "isolated_environment": isolated}
        # Freeze exact plan and Docker settings under private coordinator control.
        launcher.atomic_json(folder / "approval.json", approval)
        (folder / "paused").unlink(missing_ok=True)
    return {"status": "armed", "approval_id": approval["id"], "schedule": schedule}


def pause(root):
    # Intentionally does not take launcher lock: usable during a running batch.
    folder = private_nightly(root, create=True)
    fd = os.open(folder / "paused", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    return {"status": "pause_requested", "detail": "Active nightly batch will stop at its next supervisor check."}


def previous_holds(folder, approval, day):
    held, failed = set(), set()
    first = iso_day(approval["schedule"]["first_night"])
    for offset in range((iso_day(day) - first).days):
        path = folder / "windows" / ((first + timedelta(days=offset)).isoformat() + ".json")
        if not path.exists():
            continue
        receipt = scheduler.read_json(path, MAX_APPROVAL_BYTES)
        if receipt["approval_id"] != approval["id"]:
            continue
        if receipt["status"] != "finished":
            raise FactoryError("Earlier nightly run incomplete; reconcile and explicitly re-arm.")
        held.update(receipt["provider_holds"])
        failed.update(k for k, v in receipt["outcomes"].items() if v in ATTEMPTED_FAILURES)
    return held, failed


def next_action(row, outcome):
    if row["status"] == "accepted":
        return "受入済み（未マージ）。既存の統合手順に従う"
    if row["status"] == "submitted":
        return "実テスト・Gate 2・Tierレビューを独立確認"
    if row["status"] in ("running", "provisioning", "provision_failed"):
        return "実コンテナ・worktree・リースを確認して復旧"
    if row["status"] == "blocked":
        return "失敗理由と保存された差分を確認し、必要なら手動再開"
    if outcome in ("subscription_auth_unconfirmed", "provider_held", "prior_provider_hold", "cli_failed"):
        return "利用枠・認証・契約設定を確認し、再承認"
    if outcome == "prior_attempt_failed":
        return "前回の失敗を確認し、再承認"
    if outcome == "not_started":
        return "未着手（止まる前に始まらなかった）。次回の作業計画で再評価"
    reason = row["readiness"]
    if reason == "design_approval_required":
        return "Tier Sの設計承認"
    if reason.startswith("dependency_pending:"):
        return "前提機能の受入を待つ"
    if reason.startswith("base_missing"):
        return "依存コミットを取り込んだ基点とGate 1を再確認"
    if reason.startswith("resource_locked:"):
        return "競合機能の確認を待つ"
    if outcome == "review_limit":
        return "レビュー滞留を解消"
    return "次回の承認済み作業計画で再評価"


def summarize(root, selected, outcomes):
    with scheduler.locked(root) as state:
        rows = scheduler.report(state, root)["tasks"]
    result = []
    for row in rows:
        if row["id"] not in selected:
            continue
        outcome = outcomes.get(row["id"], "not_started")
        result.append({"id": row["id"], "provider": row["provider"], "tier": row["tier"],
                       "status": row["status"], "outcome": outcome, "readiness": row["readiness"],
                       "head": row["head"], "changes": row["changes"],
                       "depends_on": row["depends_on"], "gate2_recorded": bool(row["gate2_evidence"]),
                       "next_action": next_action(row, outcome)})
    return result


def tick(root, now=None, backend_factory=docker.DockerBackend, supervisor=launcher.supervise):
    now = now or now_utc
    scheduler.private_root(root)
    if not (root / "nightly").exists():
        return {"status": "not_armed"}
    folder = private_nightly(root)
    if (folder / "paused").exists():
        return {"status": "paused"}
    if not (folder / "approval.json").exists():
        return {"status": "not_armed"}
    with lock_busy(root):
        if (folder / "paused").exists():
            return {"status": "paused"}
        approval = validate_approval(scheduler.read_json(folder / "approval.json", MAX_APPROVAL_BYTES))
        window = active_window(approval["schedule"], now())
        if window is None:
            return {"status": "outside_window"}
        target = folder / "windows" / (window.date + ".json")
        if target.exists() or target.is_symlink():
            # One durable intent per calendar night, even after process death or re-arm.
            old = scheduler.read_json(target, MAX_APPROVAL_BYTES)
            return {"status": "already_attempted", "night": window.date,
                    "previous_status": old["status"]}
        run_id = secrets.token_hex(16)
        report = {"night": window.date, "approval_id": approval["id"], "run_id": run_id,
                  "timezone": approval["schedule"]["timezone"], "window_start": window.start.isoformat(),
                  "window_end": window.end.isoformat(), "started_at": now().isoformat(), "finished_at": None,
                  "status": "starting", "detail": "Launch intent recorded; check receipts if interrupted.",
                  "provider_holds": [], "outcomes": {}, "tasks": [], "worker_starts": None,
                  "failure_stage": None, "asset_requests": [], "asset_report_status": "not_initialized"}
        launcher.atomic_json(target, report)
        selected = approval["plan"]["tasks"]
        def halted():
            current = now()
            return (folder / "paused").exists() or not window.start <= current < window.end
        stage = "previous_receipt"
        try:
            held, failed = previous_holds(folder, approval, window.date)
            report["provider_holds"] = sorted(held)
            stage = "manifest_and_leases"
            with scheduler.locked(root) as state:
                if manifest_pin(state) != approval["manifest_sha256"]:
                    raise FactoryError("Manifest changed after approval; re-arm with fresh evidence.")
                launcher.validate_plan(approval["plan"], state)
                if any(r["status"] in ("running", "provisioning") for r in state["records"].values()):
                    raise FactoryError("Outstanding worker lease; reconcile before nightly run.")
                plan = dict(approval["plan"])
                plan["tasks"] = {}
                for task_id, item in selected.items():
                    status = state["records"][task_id]["status"]
                    if item["provider"] in held:
                        report["outcomes"][task_id] = "prior_provider_hold"
                    elif task_id in failed:
                        report["outcomes"][task_id] = "prior_attempt_failed"
                    elif status != "pending":
                        report["outcomes"][task_id] = status
                    else:
                        plan["tasks"][task_id] = item
            report["worker_starts"] = 0
            remaining = int((window.end - now()).total_seconds())
            if halted() or remaining < 1:
                report["detail"] = "Window closed or operator paused before start."
            elif not plan["tasks"]:
                report["detail"] = "No new approved pending tasks; no worker started."
            else:
                plan["batch_seconds"] = min(plan["batch_seconds"], remaining)
                stage = "docker_preflight"
                backend = backend_factory(approval["docker"])
                if halted():
                    report["detail"] = "Window closed or operator paused during preflight."
                else:
                    runs = root / "runs"
                    runs.mkdir(mode=0o700, exist_ok=True)
                    scheduler.private_root(runs)
                    run = runs / run_id
                    run.mkdir(mode=0o700)
                    # Recalculate after slow Docker preflight; absolute cutoff callback
                    # also covers suspend/clock jumps during worker execution.
                    remaining = int((window.end - now()).total_seconds())
                    if halted() or remaining < 1:
                        report["detail"] = "Window closed during preflight."
                    else:
                        plan["batch_seconds"] = min(plan["batch_seconds"], remaining)
                        stage = "worker_execution"
                        report["worker_starts"] = None
                        receipt = supervisor(root, plan, run, backend=backend, stop_requested=halted)
                        report["outcomes"].update(receipt["tasks"])
                        report["worker_starts"] = receipt["started"]
                        report["provider_holds"] = sorted(held | set(receipt["provider_holds"]))
                        if receipt["status"] != "finished":
                            raise launcher.RecoveryRequired("Launcher did not finish normally.")
                        report["detail"] = (
                            "一時停止の指示で終了しました。" if (folder / "paused").exists()
                            else "終了時刻になったため終了しました。" if not window.start <= now() < window.end
                            else "実行を終えました。") + "提出された作業は、別に品質確認が必要です。"
            report["tasks"] = summarize(root, selected, report["outcomes"])
            report["status"] = "finished"
        except (FactoryError, launcher.RecoveryRequired, OSError, ValueError, KeyboardInterrupt) as exc:
            report["status"] = "recovery_required" if isinstance(exc, (launcher.RecoveryRequired, KeyboardInterrupt)) else "failed"
            report["failure_stage"] = stage
            # Recover observed receipt after a supervisor error, not a guessed zero.
            if stage == "worker_execution":
                try:
                    partial = scheduler.read_json(root / "runs" / run_id / "report.json")
                    report["outcomes"].update(partial["tasks"])
                    report["worker_starts"] = partial["started"]
                    report["provider_holds"] = sorted(set(report["provider_holds"]) | set(partial["provider_holds"]))
                except (FactoryError, OSError, ValueError, KeyError, TypeError):
                    pass
            # Avoid copying arbitrary provider/tool output to the morning report.
            report["detail"] = "Nightly preflight or execution failed; inspect private receipts and scheduler state; re-arm after reconciliation."
            try:
                report["tasks"] = summarize(root, selected, report["outcomes"])
            except (FactoryError, OSError, ValueError):
                report["detail"] += " Scheduler snapshot unavailable."
        finally:
            if (root / "assets").exists():
                try:
                    import factory_assets
                    report["asset_requests"] = factory_assets.report(root)["assets"]
                    report["asset_report_status"] = "available"
                except (FactoryError, OSError, ValueError, KeyError, TypeError, ImportError):
                    report["asset_report_status"] = "unavailable"
            report["finished_at"] = now().isoformat()
            launcher.atomic_json(target, report)
            write_morning(folder, report)
        return report


def markdown(report):
    def cell(value):
        return str(value if value is not None else "—").replace("|", "&#124;").replace("\n", " ").replace("\r", " ")
    rows = report["tasks"]
    submitted = sum(r["status"] == "submitted" for r in rows)
    accepted = sum(r["status"] == "accepted" for r in rows)
    zone = ZoneInfo(report["timezone"])
    start = datetime.fromisoformat(report["window_start"]).astimezone(zone).strftime("%Y-%m-%d %H:%M")
    end = datetime.fromisoformat(report["window_end"]).astimezone(zone).strftime("%Y-%m-%d %H:%M")
    starts = report["worker_starts"] if report["worker_starts"] is not None else "未確定"
    text = [f"# 夜間開発レポート — {report['night']}", "",
            f"- 実行状態: {report['status']}", f"- 時間帯: {start} ～ {end} ({report['timezone']})",
            f"- 起動数（記録済み）: {starts} / レビュー待ち: {submitted} / 受入済み: {accepted}",
            f"- 保留プロバイダー: {', '.join(report['provider_holds']) or 'なし'}",
            f"- 状態: {report['detail']}", "",
            *([f"- 失敗箇所: {report['failure_stage']}", ""] if report.get("failure_stage") else []),
            "受入済みはマージ済みを意味しません。テスト・Gate 2はワーカー自己申告だけでは合格扱いにしません。", "",
            "| 機能 | AI | Tier | 状態 | 実行結果 | 次の作業 |",
            "|---|---|---|---|---|---|"]
    for row in rows:
        text.append("| " + " | ".join(cell(row[k]) for k in ("id", "provider", "tier", "status", "outcome", "next_action")) + " |")
    text += ["", "## 差分・テスト確認"]
    for row in rows:
        text += [f"- {row['id']}: SHA {row['head'] or 'なし'} / 変更 {len(row['changes'])} ファイル / Gate 2証跡{'記録あり' if row['gate2_recorded'] else '未確認'}"]
        text += ["  - " + cell(path) for path in row["changes"]]
    if report.get("asset_report_status") == "unavailable":
        text += ["", "## 素材", "- 素材キューの確認に失敗しました。個別に確認してください。"]
    elif report.get("asset_requests"):
        text += ["", "## 素材の進捗", "| 素材 | 機能 | 種別 | 状態 |", "|---|---|---|---|"]
        for item in report["asset_requests"]:
            text.append("| " + " | ".join(cell(item[k]) for k in ("id", "feature", "kind", "status")) + " |")
    text += ["", "実行ログが存在する場合は private runs/" + report["run_id"] + " を確認してください。生ログ・秘密情報はこのレポートに転載しません。", ""]
    return "\n".join(text)


def write_morning(folder, report):
    # JSON is authoritative. Markdown is derived; no shared backlog mutation.
    from tempfile import NamedTemporaryFile
    target = folder / "windows" / (report["night"] + ".md")
    with NamedTemporaryFile(dir=target.parent, prefix=".morning-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(markdown(report).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)


def morning(root, day):
    iso_day(day)
    folder = private_nightly(root)
    target = folder / "windows" / (day + ".json")
    if not target.exists():
        return {"status": "no_run_recorded", "night": day}
    return scheduler.read_json(target, MAX_APPROVAL_BYTES)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("arm")
    a.add_argument("--schedule", type=Path, required=True)
    a.add_argument("--plan", type=Path, required=True)
    a.add_argument("--docker-config", type=Path, required=True)
    a.add_argument("--docker-acceptance-evidence", required=True)
    a.add_argument("--isolated-environment-confirmed", action="store_true")
    a.add_argument("--subscription-only-confirmed", action="store_true")
    sub.add_parser("tick")
    sub.add_parser("pause")
    a = sub.add_parser("report")
    a.add_argument("--night", required=True, help="Local date on which the night started (YYYY-MM-DD).")
    a.add_argument("--json", action="store_true")
    args = p.parse_args()
    try:
        root = wt.canonical_dir(args.root)
        if args.command == "arm":
            output = arm(root, scheduler.read_json(args.schedule, 16384),
                         scheduler.read_json(args.plan, 1024 * 1024),
                         scheduler.read_json(args.docker_config, 16384),
                         args.docker_acceptance_evidence, args.isolated_environment_confirmed,
                         args.subscription_only_confirmed)
        elif args.command == "tick":
            output = tick(root)
        elif args.command == "pause":
            output = pause(root)
        else:
            output = morning(root, args.night)
            if not args.json and "tasks" in output:
                print(markdown(output))
                return 0
        print(json.dumps(output, ensure_ascii=False))
        return 1 if output["status"] in ("failed", "recovery_required") else 0
    except (FactoryError, launcher.RecoveryRequired, OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "detail": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
