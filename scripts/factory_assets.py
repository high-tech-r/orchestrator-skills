"""Operator-mediated ChatGPT subscription asset queue and scoped Git publisher.

No model/network call, API key, paid fallback or self-approval. Generation is
performed by the operator in the verified ChatGPT/Codex subscription surface.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import wave
import zlib

import audio_asset_check as audio
import image_asset_check as image
import factory_common as common
import factory_scheduler as scheduler
import factory_worktree as wt
from factory_worktree import FactoryError

MAX_ASSETS = 50
MAX_ATTEMPTS = 3
MAX_STATE = 2 * 1024 * 1024
KINDS = {"image", "bgm", "sfx", "ambience", "narration"}
SURFACES = {"chatgpt_web", "chatgpt_desktop", "codex_interactive"}
HASH = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"A-[0-9]{3,8}")


def asset_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise FactoryError("Asset ID must be A- followed by 3–8 digits.")
    return value


def sha(value):
    if not isinstance(value, str) or not HASH.fullmatch(value):
        raise FactoryError("Expected SHA-256.")
    return value


def text(value, limit=1000):
    if not isinstance(value, str) or not value.strip() or "\0" in value or len(value.encode("utf-8")) > limit:
        raise FactoryError("Missing or oversized asset text.")
    return value


def source_path(value):
    if not isinstance(value, (str, Path)):
        raise FactoryError("Invalid file path.")
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path:
        raise FactoryError("Use absolute canonical path without symlinks.")
    return path


def hash_copy(path, limit, destination=None):
    """Read a bounded regular file through an opened descriptor; optional copy."""
    path = source_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise FactoryError("Expected nonempty bounded regular file.")
        h, size = hashlib.sha256(), 0
        while chunk := f.read(65536):
            size += len(chunk)
            if size > limit:
                raise FactoryError("File size limit exceeded.")
            h.update(chunk)
            if destination is not None:
                destination.write(chunk)
        if size != info.st_size:
            raise FactoryError("Source changed while reading.")
    return h.hexdigest()


def spec_check(kind, spec):
    if not isinstance(spec, dict):
        raise FactoryError("Invalid asset specification.")
    if kind == "image":
        if set(spec) != {"width", "height", "alpha"}:
            raise FactoryError("PNG spec must contain width, height and alpha.")
        image.validate_spec(**spec)
    else:
        keys = {"seconds_min", "seconds_max", "channels", "sample_rate", "min_rms_dbfs", "max_peak_dbfs"}
        if set(spec) != keys:
            raise FactoryError("Invalid WAV spec fields.")
        if any(type(spec[k]) not in (int, float) or not math.isfinite(spec[k])
               for k in ("seconds_min", "seconds_max", "min_rms_dbfs", "max_peak_dbfs")):
            raise FactoryError("Invalid audio specification number.")
        if (type(spec["channels"]) is not int or type(spec["sample_rate"]) is not int
                or spec["channels"] not in (1, 2) or not 8000 <= spec["sample_rate"] <= 192000
                or not 0 < spec["seconds_min"] <= spec["seconds_max"] <= 600
                or not -120 <= spec["min_rms_dbfs"] <= spec["max_peak_dbfs"] <= 0):
            raise FactoryError("Audio specification outside bounds.")


def validate_manifest(data, state):
    if not isinstance(data, dict) or set(data) != {"assets"}:
        raise FactoryError("Asset manifest must contain assets.")
    assets = data["assets"]
    if not isinstance(assets, list) or not 1 <= len(assets) <= MAX_ASSETS:
        raise FactoryError("Invalid asset count.")
    ids, paths = set(), []
    for item in assets:
        if not isinstance(item, dict) or set(item) != {"id", "feature", "kind", "target", "prompt", "rights_notes", "references", "spec"}:
            raise FactoryError("Invalid asset fields.")
        aid = asset_id(item["id"])
        if aid in ids:
            raise FactoryError("Duplicate asset ID.")
        ids.add(aid)
        task, _ = scheduler.get_task(state, item["feature"])
        if task.get("kind") != "asset" or task["provider"] != "chatgpt":
            raise FactoryError("Asset must belong to an explicit ChatGPT asset feature.")
        kind = item["kind"]
        if kind not in KINDS:
            raise FactoryError("Unknown asset kind.")
        target = wt.path_scope(item["target"])
        if (wt.protected(target) or not any(wt.within(target, scope) for scope in task["paths"])
                or not target.endswith(".png" if kind == "image" else ".wav")
                or any(wt.overlaps(target, prior) for prior in paths)):
            raise FactoryError("Asset target is protected, duplicated, outside scope or wrong format.")
        paths.append(target)
        text(item["prompt"], 8192)
        text(item["rights_notes"])
        spec_check(kind, item["spec"])
        refs = item["references"]
        if not isinstance(refs, list) or len(refs) > 5 or (kind != "image" and refs):
            raise FactoryError("Only up to five approved image references; Sound is text-only.")
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) != {"path", "sha256"}:
                raise FactoryError("Invalid reference.")
            source_path(ref["path"])
            sha(ref["sha256"])
    return assets


def folder_for(root):
    scheduler.private_root(root)
    folder = root / "assets"
    scheduler.private_root(folder)
    return folder


def save(folder, data):
    if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_STATE:
        raise FactoryError("Asset state size limit exceeded.")
    common.atomic_json(folder / "state.json", data)


@contextmanager
def locked(root):
    folder = folder_for(root)
    fd = os.open(folder / "assets.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = scheduler.read_json(folder / "state.json", MAX_STATE)
        if not isinstance(state, dict) or state.get("version") != 1:
            raise FactoryError("Invalid asset store.")
        yield folder, state


def init(root, manifest):
    with common.launcher_lock(root):
        with scheduler.locked(root) as state:
            assets = validate_manifest(manifest, state)
            pins = {item["feature"]: scheduler.get_task(state, item["feature"])[0] for item in assets}
            for feature in pins:
                if state["records"][feature]["status"] != "pending":
                    raise FactoryError("Asset feature must not have started.")
        folder = root / "assets"
        if folder.exists() or folder.is_symlink():
            raise FactoryError("Asset store already exists; never overwrite.")
        folder.mkdir(mode=0o700)
        (folder / "candidates").mkdir(mode=0o700)
        data = {"version": 1, "repo": state["repo"], "manifest": manifest, "features": pins,
                "records": {item["id"]: {"status": "requested", "attempts": [], "reason": "",
                                         "approved_sha256": None, "review_evidence": None}
                            for item in assets}}
        save(folder, data)
    return {"status": "initialized", "assets": len(assets)}


def get(data, aid):
    asset_id(aid)
    for item in data["manifest"]["assets"]:
        if item["id"] == aid:
            return item, data["records"][aid]
    raise FactoryError("Unknown asset.")


def request(root, aid):
    with locked(root) as (folder, data):
        item, rec = get(data, aid)
        if rec["status"] not in ("requested", "awaiting_generation", "deferred", "rejected"):
            raise FactoryError("Asset is not ready for a new generation request.")
        if len(rec["attempts"]) >= MAX_ATTEMPTS:
            raise FactoryError("Generation candidate limit reached; operator must review.")
        for ref in item["references"]:
            if hash_copy(ref["path"], image.MAX_BYTES) != ref["sha256"]:
                raise FactoryError("Approved reference changed.")
        # Prompt packet is data, not a tool call or permission grant.
        guard = ("Use only ChatGPT/Codex built-in subscription generation. No API keys, paid credits, "
                 "external generators, substitute assets or fabricated success. Generate original material; "
                 "do not reproduce protected music, melodies, hooks or existing game assets. "
                 "For sound use original instrumental music/effects/ambience/synthetic narration only, "
                 "no artist imitation, singing or voice cloning. Return an actual downloadable file; "
                 "if unavailable, report blocked.")
        if item["kind"] == "image":
            guard += " In Codex interactive mode invoke $imagegen explicitly."
        else:
            guard += " Use built-in Sound on the verified paid ChatGPT web/desktop surface. No audio-reference input."
        packet = {"asset": aid, "kind": item["kind"], "billing": "chatgpt_subscription_only",
                  "execution": "operator_handoff_required", "target": item["target"], "spec": item["spec"],
                  "prompt": guard + "\n\n" + item["prompt"] + "\n\nAcceptance specification: "
                            + json.dumps(item["spec"], ensure_ascii=False),
                  "references": item["references"], "rights_notes": item["rights_notes"],
                  "next_candidate": len(rec["attempts"]) + 1}
        rec.update(status="awaiting_generation", reason="")
        save(folder, data)
        return packet


def defer(root, aid, reason):
    with locked(root) as (folder, data):
        _, rec = get(data, aid)
        if rec["status"] != "awaiting_generation":
            raise FactoryError("Only an outstanding request can be deferred.")
        rec.update(status="deferred", reason=text(reason))
        save(folder, data)
        return {"status": "deferred"}


def candidate_file(folder, item, rec):
    return folder / "candidates" / item["id"] / str(len(rec["attempts"])) / ("asset.png" if item["kind"] == "image" else "asset.wav")


def mechanical(item, path):
    try:
        return (image.check(path, **item["spec"]) if item["kind"] == "image"
                else audio.check(path, **item["spec"]))
    except (FactoryError, OSError, ValueError, EOFError, wave.Error, zlib.error):
        return {"status": "failed", "sha256": None, "failures": ["invalid_or_unsupported_file"]}


def ingest(root, aid, source, surface, session_ref, subscription_confirmed, original=None, conversion=None):
    if subscription_confirmed is not True or surface not in SURFACES:
        raise FactoryError("Operator must attest subscription-only built-in generation.")
    text(session_ref, 1000)
    if (original is None) != (conversion is None):
        raise FactoryError("Conversion requires original download and conversion note.")
    if conversion is not None:
        text(conversion)
    with locked(root) as (folder, data):
        item, rec = get(data, aid)
        if rec["status"] != "awaiting_generation" or len(rec["attempts"]) >= MAX_ATTEMPTS:
            raise FactoryError("No outstanding approved generation request.")
        if item["kind"] != "image" and surface == "codex_interactive":
            raise FactoryError("Sound CLI route not verified; use ChatGPT web/desktop.")
        parent = folder / "candidates" / aid
        parent.mkdir(mode=0o700, exist_ok=True)
        scheduler.private_root(parent)
        attempt = parent / str(len(rec["attempts"]) + 1)
        attempt.mkdir(mode=0o700)
        path = attempt / ("asset.png" if item["kind"] == "image" else "asset.wav")
        limit = image.MAX_BYTES if item["kind"] == "image" else audio.MAX_BYTES
        # Durable candidate intent: a crash/partial file cannot be reused.
        record = {"sha256": None, "source": "chatgpt_builtin_operator_attested",
                  "surface": surface, "session_ref": session_ref, "check": None,
                  "original_sha256": None, "conversion": conversion}
        rec["attempts"].append(record)
        rec.update(status="ingesting", reason="")
        save(folder, data)
        try:
            with path.open("xb") as out:
                record["sha256"] = hash_copy(source, limit, out)
                out.flush()
                os.fsync(out.fileno())
            if original is not None:
                record["original_sha256"] = hash_copy(original, audio.MAX_BYTES)
            check = mechanical(item, path)
            record["check"] = check
            valid = check["status"] == "checked" and check["sha256"] == record["sha256"]
            rec.update(status="review_pending" if valid else "rejected",
                       reason="" if valid else "Mechanical validation failed.")
        except (FactoryError, OSError, ValueError):
            rec.update(status="rejected", reason="Ingest failed; candidate retained for inspection.")
        save(folder, data)
        return {"id": aid, "status": rec["status"], "candidate": len(rec["attempts"]),
                "sha256": record["sha256"], "check": record["check"]}


def abandon(root, aid, evidence):
    """Operator only. The lock proves that no import is running any more."""
    text(evidence)
    with locked(root) as (folder, data):
        _, rec = get(data, aid)
        if rec["status"] != "ingesting":
            raise FactoryError("Only an interrupted import can be abandoned.")
        rec.update(status="rejected", reason="Interrupted import; candidate retained for inspection.", review_evidence=evidence)
        save(folder, data)
        return {"id": aid, "status": "abandoned"}


def verify_candidate(folder, item, rec, expected):
    path = candidate_file(folder, item, rec)
    sha(expected)
    latest = rec["attempts"][-1]
    check = mechanical(item, path)
    if (latest["sha256"] != expected or check["status"] != "checked"
            or check["sha256"] != expected):
        raise FactoryError("Candidate changed or failed its mechanical gate.")
    return path


def review(root, aid, expected, evidence, approved):
    text(evidence)
    with locked(root) as (folder, data):
        item, rec = get(data, aid)
        if rec["status"] != "review_pending":
            raise FactoryError("Only checked candidates can be reviewed.")
        verify_candidate(folder, item, rec, expected)
        rec.update(status="approved" if approved else "rejected",
                   approved_sha256=expected if approved else None,
                   review_evidence=evidence, reason="" if approved else "Visual/listening review rejected.")
        save(folder, data)
        return {"id": aid, "status": rec["status"], "sha256": rec["approved_sha256"]}


def publish(root, feature, max_pending_reviews=3):
    wt.feature_id(feature)
    if type(max_pending_reviews) is not int or not 1 <= max_pending_reviews <= 3:
        raise FactoryError("Review limit must be 1–3.")
    with common.launcher_lock(root):
        with locked(root) as (folder, data):
            items = [x for x in data["manifest"]["assets"] if x["feature"] == feature]
            if not items:
                raise FactoryError("No assets for this feature.")
            candidates = []
            for item in items:
                rec = data["records"][item["id"]]
                if rec["status"] != "approved":
                    raise FactoryError("All feature assets need explicit review approval.")
                path = verify_candidate(folder, item, rec, rec["approved_sha256"])
                candidates.append((item, path, rec["approved_sha256"]))
            with scheduler.locked(root) as state:
                task, _ = scheduler.get_task(state, feature)
                if state["repo"] != data["repo"] or task != data["features"][feature]:
                    raise FactoryError("Feature scope/base changed; fresh operator approval required.")
                if sum(r["status"] in ("submitted", "running", "provisioning")
                       for r in state["records"].values()) >= max_pending_reviews:
                    raise FactoryError("Pending review limit reached.")
                # Never overwrite existing tracked assets. Check base before claim.
                repo = Path(state["repo"])
                for item, _, _ in candidates:
                    raw = wt.git(repo, "ls-tree", "-z", task["base"], "--", item["target"])
                    if raw:
                        raise FactoryError("Target already exists in approved base; no overwrite.")
                claim = scheduler.claim(root, state, feature, kind="asset")
                try:
                    worktree = Path(claim["worktree"])
                    for item, path, expected in candidates:
                        dest = worktree / item["target"]
                        if dest.resolve() != dest or dest.exists() or dest.is_symlink():
                            raise FactoryError("Asset target exists or is redirected.")
                        if wt.git(worktree, "check-ignore", "--quiet", "--", item["target"], allow_one=True) == 0:
                            raise FactoryError("Asset target is ignored.")
                    for item, path, expected in candidates:
                        dest = worktree / item["target"]
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with dest.open("xb") as out:
                            actual = hash_copy(path, image.MAX_BYTES if item["kind"] == "image" else audio.MAX_BYTES, out)
                        if actual != expected:
                            raise FactoryError("Asset bytes changed during publication.")
                    names = common.scoped_dirty(worktree, task["paths"])
                    if set(names) != {item["target"] for item, _, _ in candidates}:
                        raise FactoryError("Unexpected staged publication paths.")
                    wt.git(worktree, "--literal-pathspecs", "add", "--", *names)
                    for item, _, expected in candidates:
                        # Refuse Git clean filters/LFS pointers or hooks altering
                        # bytes: this POC requires actual approved binary content.
                        blob = wt.git(worktree, "cat-file", "blob", ":" + item["target"])
                        if hashlib.sha256(blob).hexdigest() != expected:
                            raise FactoryError("Git index differs from approved asset bytes.")
                    wt.git(worktree, "commit", "-m", "Factory asset checkpoint " + feature, hooks=True)
                    head = wt.verify_checkout(repo, root, feature, task["base"])
                    for item, _, expected in candidates:
                        blob = wt.git(worktree, "cat-file", "blob", head + ":" + item["target"])
                        if hashlib.sha256(blob).hexdigest() != expected:
                            raise FactoryError("Committed asset differs from approved bytes.")
                    scheduler.submit(root, state, feature, claim["lease"], head,
                        "Reviewed subscription asset receipts in private assets/state.json; verify project Gate 2.")
                except (FactoryError, OSError, ValueError):
                    scheduler.block(root, state, feature, claim["lease"], "Asset publication failed; preserve worktree; operator reconciliation.")
                    raise
                head = state["records"][feature]["head"]
            for item, _, _ in candidates:
                data["records"][item["id"]]["status"] = "submitted"
            save(folder, data)
            return {"status": "submitted", "feature": feature, "head": head,
                    "assets": [x[0]["id"] for x in candidates], "gate2_required": True}


def report(root):
    with locked(root) as (_, data):
        return {"assets": [{"id": item["id"], "feature": item["feature"], "kind": item["kind"],
                            "target": item["target"], "status": data["records"][item["id"]]["status"],
                            "attempts": len(data["records"][item["id"]]["attempts"]),
                            "approved_sha256": data["records"][item["id"]]["approved_sha256"]}
                           for item in data["manifest"]["assets"]]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("init")
    a.add_argument("--manifest", required=True, type=Path)
    a = sub.add_parser("request")
    a.add_argument("--asset", required=True)
    a = sub.add_parser("defer")
    a.add_argument("--asset", required=True)
    a.add_argument("--reason", required=True)
    a = sub.add_parser("ingest")
    a.add_argument("--asset", required=True)
    a.add_argument("--input", required=True, type=Path)
    a.add_argument("--surface", required=True, choices=sorted(SURFACES))
    a.add_argument("--session-ref", required=True)
    a.add_argument("--subscription-only-confirmed", action="store_true")
    a.add_argument("--original", type=Path)
    a.add_argument("--conversion")
    for name in ("approve", "reject"):
        a = sub.add_parser(name)
        a.add_argument("--asset", required=True)
        a.add_argument("--sha256", required=True)
        a.add_argument("--evidence", required=True)
    a = sub.add_parser("abandon", help="Give up an interrupted import so that a new request is possible.")
    a.add_argument("--asset", required=True)
    a.add_argument("--evidence", required=True)
    a = sub.add_parser("publish")
    a.add_argument("--feature", required=True)
    a.add_argument("--max-pending-reviews", type=int, default=3)
    sub.add_parser("report")
    args = p.parse_args()
    try:
        root = wt.canonical_dir(args.root)
        if args.command == "init":
            result = init(root, scheduler.read_json(args.manifest, 1024 * 1024))
        elif args.command == "request":
            result = request(root, args.asset)
        elif args.command == "defer":
            result = defer(root, args.asset, args.reason)
        elif args.command == "ingest":
            result = ingest(root, args.asset, args.input, args.surface, args.session_ref,
                            args.subscription_only_confirmed, args.original, args.conversion)
        elif args.command in ("approve", "reject"):
            result = review(root, args.asset, args.sha256, args.evidence, args.command == "approve")
        elif args.command == "abandon":
            result = abandon(root, args.asset, args.evidence)
        elif args.command == "publish":
            result = publish(root, args.feature, args.max_pending_reviews)
        else:
            result = report(root)
        print(json.dumps(result, ensure_ascii=False))
        return 2 if result.get("status") == "rejected" else 0
    except (FactoryError, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "blocked", "detail": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
