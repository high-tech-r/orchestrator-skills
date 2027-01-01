"""Asset queue and scoped Git publisher: pictures, sound and 3D models.

`auto` generates, checks and publishes a feature's assets to its work branch
without a person in between, when the operator approved that in the manifest.
Each asset uses only its approved generator: no fallback, no purchase, no merge.
Assets made by hand or with other tools enter through `ingest`.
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
import secrets
import stat
import sys
import tempfile
import wave
import zlib

import audio_asset_check as audio
import image_asset_check as image
import factory_common as common
import factory_generate as generators
import factory_scheduler as scheduler
import factory_worktree as wt
import model_asset_check as model
from factory_worktree import FactoryError

MAX_ASSETS = 50
MAX_ATTEMPTS = 3
MAX_STATE = 2 * 1024 * 1024
SUFFIX = {"image": ".png", "bgm": ".wav", "sfx": ".wav", "ambience": ".wav", "narration": ".wav", "model": ".glb"}
KINDS = set(SUFFIX)
SUBSCRIPTION = {"chatgpt_web", "chatgpt_desktop", "codex_interactive"}
SURFACES = SUBSCRIPTION | {"operator_supplied"}
PROVIDER = {"codex": "chatgpt", "command": "other", "comfyui": "comfyui", "tripo": "tripo"}
REVIEWS = ("before_publish", "before_merge")
UNSEEN = "Automatic: mechanical checks only. Nobody has looked at or listened to this asset; review it before merging."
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
    elif kind == "model":
        if set(spec) != {"max_triangles", "max_bytes", "textures"}:
            raise FactoryError("GLB spec must contain max_triangles, max_bytes and textures.")
        model.validate_spec(**spec)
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


def limit_for(kind):
    return {"image": image.MAX_BYTES, "model": model.MAX_BYTES}.get(kind, audio.MAX_BYTES)


def automation_check(item, provider):
    """What the operator approved for generation without a person."""
    auto = item["automation"]
    name = auto.get("generator") if isinstance(auto, dict) else None
    if not isinstance(name, str) or name not in PROVIDER or PROVIDER[name] != provider:
        raise FactoryError("Automation must name the generator of the feature's provider.")
    fields = {"codex": set(), "command": {"program", "env", "seconds", "max_starts"}, "comfyui": {"url", "workflow", "prompt_node", "seed_node", "output_node"},
              "tripo": {"model", "max_credits"}}[name] | {"generator", "review"}
    if set(auto) != fields or auto["review"] not in REVIEWS:
        raise FactoryError("Invalid automation fields.")
    if (name == "codex" and item["kind"] == "model") or (name == "tripo" and item["kind"] != "model"):
        raise FactoryError("Codex makes images and sound, Tripo makes 3D models.")
    for pinned in {"comfyui": ["workflow"], "command": ["program"]}.get(name, []):
        if not isinstance(auto[pinned], dict) or set(auto[pinned]) != {"path", "sha256"}:
            raise FactoryError(f"Pin the {pinned} by path and sha256.")
        source_path(auto[pinned]["path"])
        sha(auto[pinned]["sha256"])
    if name == "command":
        if not isinstance(auto["env"], list) or any(not isinstance(n, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", n) for n in auto["env"]):
            raise FactoryError("env lists variable names, never values.")
        if (type(auto["seconds"]) is not int or not 1 <= auto["seconds"] <= 3600
                or type(auto["max_starts"]) is not int or not 1 <= auto["max_starts"] <= MAX_ATTEMPTS):
            raise FactoryError("Program limits: 1–3600 seconds and 1–3 starts.")
    if name == "comfyui":
        generators.loopback(auto["url"])
        for key in ("prompt_node", "seed_node"):
            if not isinstance(auto[key], list) or len(auto[key]) != 2:
                raise FactoryError("Workflow nodes are [node ID, input name].")
            [text(v, 100) for v in auto[key]]
        text(auto["output_node"], 100)
        if item["references"]:
            raise FactoryError("Put reference files in the ComfyUI workflow itself.")
    elif name == "tripo":
        text(auto["model"], 100)
        if type(auto["max_credits"]) is not int or not 1 <= auto["max_credits"] <= 10000:
            raise FactoryError("max_credits must be 1–10000.")
        if len(item["prompt"]) > 1024:
            raise FactoryError("Tripo prompts are limited to 1024 characters.")


def validate_manifest(data, state):
    if not isinstance(data, dict) or not {"assets"} <= set(data) <= {"assets", "paid_credits"}:
        raise FactoryError("Asset manifest must contain assets, and paid_credits only for a paid generator.")
    assets = data["assets"]
    if not isinstance(assets, list) or not 1 <= len(assets) <= MAX_ASSETS:
        raise FactoryError("Invalid asset count.")
    ids, paths = set(), []
    for item in assets:
        if not isinstance(item, dict) or set(item) - {"automation"} != {"id", "feature", "kind", "target", "prompt", "rights_notes", "references", "spec"}:
            raise FactoryError("Invalid asset fields.")
        aid = asset_id(item["id"])
        if aid in ids:
            raise FactoryError("Duplicate asset ID.")
        ids.add(aid)
        task, _ = scheduler.get_task(state, item["feature"])
        if task.get("kind") != "asset":
            raise FactoryError("Asset must belong to an explicit asset feature.")
        kind = item["kind"]
        if not isinstance(kind, str) or kind not in KINDS:
            raise FactoryError("Unknown asset kind.")
        target = wt.path_scope(item["target"])
        if (wt.protected(target) or not any(wt.within(target, scope) for scope in task["paths"])
                or not target.endswith(SUFFIX[kind])
                or any(wt.overlaps(target, prior) for prior in paths)):
            raise FactoryError("Asset target is protected, duplicated, outside scope or wrong format.")
        paths.append(target)
        text(item["prompt"], 8192)
        text(item["rights_notes"])
        spec_check(kind, item["spec"])
        refs = item["references"]
        if not isinstance(refs, list) or len(refs) > {"image": 5, "model": 1}.get(kind, 0):
            raise FactoryError("Up to five approved image references, one for a 3D model; sound is text-only.")
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) != {"path", "sha256"}:
                raise FactoryError("Invalid reference.")
            source_path(ref["path"])
            sha(ref["sha256"])
        if "automation" in item:
            automation_check(item, task["provider"])
        elif task["provider"] not in ("chatgpt", "other") or (kind == "model" and task["provider"] != "other"):
            raise FactoryError("This provider needs automation; files from other tools use provider other.")
    paid = [i["automation"]["max_credits"] for i in assets if i.get("automation", {}).get("generator") == "tripo"]
    total = data.get("paid_credits")
    if bool(paid) != ("paid_credits" in data) or (paid and (type(total) is not int or not max(paid) <= total <= 100000)):
        raise FactoryError("A paid generator needs paid_credits: the approved total for this store, and nothing else may set it.")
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
        if data["features"][item["feature"]]["provider"] != "chatgpt":
            raise FactoryError("Only ChatGPT assets have a prompt packet.")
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
    return folder / "candidates" / item["id"] / str(len(rec["attempts"])) / ("asset" + SUFFIX[item["kind"]])


def mechanical(item, path):
    try:
        gate = {"image": image, "model": model}.get(item["kind"], audio)
        return gate.check(path, **item["spec"])
    except (FactoryError, OSError, ValueError, TypeError, EOFError, wave.Error, zlib.error):
        return {"status": "failed", "sha256": None, "failures": ["invalid_or_unsupported_file"]}


def ingest(root, aid, source, surface, session_ref, subscription_confirmed, original=None, conversion=None):
    if surface not in SURFACES or (surface in SUBSCRIPTION) != (subscription_confirmed is True):
        raise FactoryError("Operator must attest subscription-only built-in generation, for that surface only.")
    return accept(root, aid, source, surface, session_ref, original, conversion)


def accept(root, aid, source, surface, session_ref, original=None, conversion=None, generated=False):
    """Copy one candidate into the private store and run the mechanical gate."""
    text(session_ref, 1000)
    if (original is None) != (conversion is None):
        raise FactoryError("Conversion requires original download and conversion note.")
    if conversion is not None:
        text(conversion)
    with locked(root) as (folder, data):
        item, rec = get(data, aid)
        supplied = surface == "operator_supplied"
        # An operator's own file is always a way forward, also after every generation failed.
        ready = ("generating",) if generated else ("requested", "deferred", "rejected") if supplied else ("awaiting_generation",)
        if rec["status"] not in ready or len(rec["attempts"]) >= MAX_ATTEMPTS * (2 if supplied else 1):
            raise FactoryError("No outstanding approved generation request.")
        if item["kind"] != "image" and surface == "codex_interactive":
            raise FactoryError("Sound CLI route not verified; use ChatGPT web/desktop.")
        parent = folder / "candidates" / aid
        parent.mkdir(mode=0o700, exist_ok=True)
        scheduler.private_root(parent)
        attempt = parent / str(len(rec["attempts"]) + 1)
        if attempt.exists():  # left by an interruption before it was recorded; keep it for inspection
            attempt.rename(parent / f"{attempt.name}.unrecorded-{secrets.token_hex(4)}")
        attempt.mkdir(mode=0o700)
        path = attempt / ("asset" + SUFFIX[item["kind"]])
        limit = limit_for(item["kind"])
        # Durable candidate intent: a crash/partial file cannot be reused.
        record = {"sha256": None, "source": ("factory_generated" if generated else "operator_supplied" if supplied
                                               else "chatgpt_builtin_operator_attested"),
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
            if generated and rec.get("paid"):
                rec["paid"][-1]["done"] = True  # the paid result arrived and was judged
            rec.update(status="review_pending" if valid else "rejected",
                       reason="" if valid else "Mechanical validation failed.")
        except (FactoryError, OSError, ValueError):
            if generated:  # this computer failed, not the result: a paid one is fetched again, not bought again
                rec["attempts"].pop()
                rec.update(status="generating" if open_paid(rec) else "deferred", reason="Storing the result failed.")
                save(folder, data)
                return {"id": aid, "status": "deferred", "reason": rec["reason"]}
            rec.update(status="rejected", reason="Ingest failed; candidate retained for inspection.")
        save(folder, data)
        return {"id": aid, "status": rec["status"], "candidate": len(rec["attempts"]),
                "sha256": record["sha256"], "check": record["check"]}


def open_paid(rec):
    """The paid request whose result has neither arrived nor been given up, if any."""
    paid = rec.get("paid") or [None]
    return paid[-1] if paid[-1] and not paid[-1]["done"] else None


def abandon(root, aid, evidence, not_charged=False):
    """Operator only. The locks prove that no generation or import is running any more."""
    text(evidence)
    with generating(root), locked(root) as (folder, data):
        _, rec = get(data, aid)
        if rec["status"] not in ("ingesting", "generating"):
            raise FactoryError("Only an interrupted generation or import can be abandoned.")
        request_open = open_paid(rec)
        if not_charged and not request_open:
            raise FactoryError("There is no open paid request.")
        if request_open and (rec["status"] == "generating" or not_charged):
            request_open["done"] = True
            if not_charged:
                request_open["credits"] = 0
        rec.update(status="rejected", reason="Interrupted; candidate retained for inspection.", review_evidence=evidence)
        save(folder, data)
        return {"id": aid, "status": "abandoned"}


@contextmanager
def generating(root):
    """One generation at a time per store; readers of the store are not blocked."""
    fd = os.open(folder_for(root) / "generate.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FactoryError("Another generation is running.") from None
        yield


def committed(data):
    """Credits used, counting the full limit wherever the real number is unknown."""
    return sum(p["max"] if p["credits"] is None else p["credits"]
               for rec in data["records"].values() for p in rec.get("paid", []))


def start(root, aid):
    """Returns the item and the ID of a paid task to resume. The caller holds the generation lock."""
    with locked(root) as (folder, data):
        item, rec = get(data, aid)
        plan = item.get("automation")
        if plan is None:
            raise FactoryError("The operator did not approve automatic generation for this asset.")
        status, request_open = rec["status"], open_paid(rec)
        if status == "ingesting" and rec["attempts"][-1]["source"] == "factory_generated":
            rec["attempts"].pop()  # killed while storing; its folder is kept and the result is made or fetched again
        elif status not in ("requested", "deferred", "rejected", "generating"):
            raise FactoryError("Asset is not ready for a new generation.")
        if request_open and not request_open["task_id"]:
            raise FactoryError("A paid request was interrupted. Check the Tripo dashboard, then use abandon.")
        if not request_open:
            if status == "generating" and rec.get("launched") and plan["generator"] == "command":
                raise FactoryError("The program was interrupted and may have been charged. Check, then use abandon.")
            if rec.get("starts", 0) >= plan.get("max_starts", MAX_ATTEMPTS) or len(rec["attempts"]) >= MAX_ATTEMPTS:
                raise FactoryError("Generation limit reached; operator must review.")
            if plan["generator"] == "tripo" and committed(data) + plan["max_credits"] > data["manifest"]["paid_credits"]:
                raise FactoryError("The approved credit total would be exceeded; nothing was requested.")
            rec["launched"] = False
        rec.update(status="generating", reason="", review_evidence=None)
        save(folder, data)
        return item, request_open["task_id"] if request_open else None


def generate(root, aid):
    """One generation by the approved generator, then the mechanical gate."""
    with generating(root):
        item, task = start(root, aid)

        def note(launched=False, **paid):
            """Saved before the generator goes on. Only a real launch uses up an attempt."""
            with locked(root) as (folder, data):
                rec = get(data, aid)[1]
                if launched:
                    rec.update(launched=True, starts=rec.get("starts", 0) + 1)
                    if item["automation"]["generator"] == "tripo":
                        rec.setdefault("paid", []).append({"task_id": None, "credits": None, "done": False,
                                                           "max": item["automation"]["max_credits"]})
                if paid:
                    rec["paid"][-1].update(paid)
                save(folder, data)

        with tempfile.TemporaryDirectory(prefix="factory-asset-") as staging:
            staging = Path(staging).resolve()
            try:
                inputs = [(r, staging / f"reference-{n}.png") for n, r in enumerate(item["references"], 1)]
                if "workflow" in item["automation"]:
                    inputs.append((item["automation"]["workflow"], staging / "workflow.json"))
                for source, copy in inputs if task is None else ():
                    with copy.open("xb") as out:
                        if hash_copy(source["path"], image.MAX_BYTES, out) != source["sha256"]:
                            raise FactoryError("An approved input file changed.")
                program = item["automation"].get("program")
                if program and hash_copy(program["path"], image.MAX_BYTES) != program["sha256"]:
                    raise FactoryError("The approved program changed.")
                references = [copy for source, copy in inputs if copy.suffix == ".png"]
                run = generators.GENERATORS[item["automation"]["generator"]]
                made = run(item, references, staging, note, **({"task": task} if task else {}))
            except (FactoryError, OSError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, FactoryError) else "Generation failed on this computer."
                with locked(root) as (folder, data):
                    rec = get(data, aid)[1]
                    # Decided from the saved record, not from the error: an open paid request is never replaced.
                    rec.update(status="generating" if open_paid(rec) else "deferred", reason=reason)
                    save(folder, data)
                return {"id": aid, "status": "deferred", "reason": reason}
            return accept(root, aid, made["path"], made["surface"], made["session_ref"],
                          made.get("original"), made.get("conversion"), generated=True)


def auto(root, feature, max_pending_reviews=3):
    """Generate, check and publish one feature. Stops instead of guessing; never merges."""
    wt.feature_id(feature)
    with locked(root) as (_, data):
        items = [i for i in data["manifest"]["assets"] if i["feature"] == feature]
    if not items:
        raise FactoryError("No assets for this feature.")
    waiting = []
    for item in items:
        aid = item["id"]
        while True:
            with locked(root) as (_, data):
                rec = get(data, aid)[1]
            if rec["status"] in ("approved", "submitted"):
                break
            if "automation" not in item:
                waiting.append({"id": aid, "waiting_for": "a file from the operator"})
                break
            if rec["status"] == "review_pending":
                if item["automation"]["review"] != "before_merge":
                    waiting.append({"id": aid, "waiting_for": "the operator's review"})
                    break
                review(root, aid, rec["attempts"][-1]["sha256"], UNSEEN, True, unseen=True)
                continue
            if rec["status"] in ("rejected", "deferred") and rec.get("starts", 0) >= item["automation"].get("max_starts", MAX_ATTEMPTS):
                waiting.append({"id": aid, "waiting_for": "the operator: no attempts are left", "reason": rec["reason"]})
                break
            result = generate(root, aid)
            if result["status"] == "deferred":
                waiting.append({"id": aid, "waiting_for": "the generator", "reason": result["reason"]})
                break
    if waiting:
        return {"status": "waiting", "feature": feature, "waiting": waiting}
    return publish(root, feature, max_pending_reviews)


def verify_candidate(folder, item, rec, expected):
    path = candidate_file(folder, item, rec)
    sha(expected)
    latest = rec["attempts"][-1]
    check = mechanical(item, path)
    if (latest["sha256"] != expected or check["status"] != "checked"
            or check["sha256"] != expected):
        raise FactoryError("Candidate changed or failed its mechanical gate.")
    return path


def review(root, aid, expected, evidence, approved, unseen=False):
    text(evidence)
    with locked(root) as (folder, data):
        item, rec = get(data, aid)
        late = rec["status"] in ("approved", "submitted") and rec.get("human_review_pending")
        if rec["status"] != "review_pending" and not late:
            raise FactoryError("Only checked candidates that nobody has reviewed can be reviewed.")
        verify_candidate(folder, item, rec, expected)
        if rec["status"] == "submitted":
            if not approved:
                raise FactoryError("This asset is already on the work branch: do not accept the feature in the scheduler.")
            rec.update(human_review_pending=False, review_evidence=evidence)
            save(folder, data)
            return {"id": aid, "status": "submitted", "sha256": expected}
        rec.update(status="approved" if approved else "rejected",
                   approved_sha256=expected if approved else None,
                   review_evidence=evidence, human_review_pending=unseen, reason="" if approved else "Visual/listening review rejected.")
        save(folder, data)
        return {"id": aid, "status": rec["status"], "sha256": rec["approved_sha256"]}


def finish(folder, data, feature, candidates, unseen, head):
    for item, _, _ in candidates:
        data["records"][item["id"]]["status"] = "submitted"
    save(folder, data)
    return {"status": "submitted", "feature": feature, "head": head, "assets": [x[0]["id"] for x in candidates],
            "human_review_pending": unseen, "gate2_required": True}


def publish(root, feature, max_pending_reviews=3):
    wt.feature_id(feature)
    if type(max_pending_reviews) is not int or not 1 <= max_pending_reviews <= 3:
        raise FactoryError("Review limit must be 1–3.")
    with common.launcher_lock(root):
        with locked(root) as (folder, data):
            items = [x for x in data["manifest"]["assets"] if x["feature"] == feature]
            if not items:
                raise FactoryError("No assets for this feature.")
            candidates, unseen = [], []
            for item in items:
                rec = data["records"][item["id"]]
                if rec["status"] not in ("approved", "submitted"):
                    raise FactoryError("All feature assets need explicit review approval.")
                path = verify_candidate(folder, item, rec, rec["approved_sha256"])
                candidates.append((item, path, rec["approved_sha256"]))
                if rec.get("human_review_pending"):
                    unseen.append(item["id"])
            with scheduler.locked(root) as state:
                task, _ = scheduler.get_task(state, feature)
                if state["repo"] != data["repo"] or task != data["features"][feature]:
                    raise FactoryError("Feature scope/base changed; fresh operator approval required.")
                record, repo = state["records"][feature], Path(state["repo"])
                if record["status"] in ("submitted", "accepted"):  # repeated, or killed just after submission
                    for item, _, expected in candidates:
                        blob = wt.git(repo, "cat-file", "blob", record["head"] + ":" + item["target"])
                        if hashlib.sha256(blob).hexdigest() != expected:
                            raise FactoryError("The submitted commit does not hold the approved assets.")
                    return finish(folder, data, feature, candidates, unseen, record["head"])
                if any(data["records"][item["id"]]["status"] == "submitted" for item, _, _ in candidates):
                    raise FactoryError("Submitted assets, but the scheduler does not agree; operator must reconcile.")
                if sum(r["status"] in ("submitted", "running", "provisioning")
                       for r in state["records"].values()) >= max_pending_reviews:
                    raise FactoryError("Pending review limit reached.")
                # Never overwrite existing tracked assets. Check base before claim.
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
                            actual = hash_copy(path, limit_for(item["kind"]), out)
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
                    wt.git(worktree, "commit", "-m", "Factory asset checkpoint " + feature
                           + (" (not yet seen by a person: " + ", ".join(unseen) + ")" if unseen else ""), hooks=True)
                    head = wt.verify_checkout(repo, root, feature, task["base"])
                    for item, _, expected in candidates:
                        blob = wt.git(worktree, "cat-file", "blob", head + ":" + item["target"])
                        if hashlib.sha256(blob).hexdigest() != expected:
                            raise FactoryError("Committed asset differs from approved bytes.")
                    scheduler.submit(root, state, feature, claim["lease"], head,
                        "Asset receipts in private assets/state.json; verify project Gate 2."
                        + (" NOT reviewed by a person yet: " + ", ".join(unseen) + "." if unseen else ""))
                except (FactoryError, OSError, ValueError):
                    scheduler.block(root, state, feature, claim["lease"], "Asset publication failed; preserve worktree; operator reconciliation.")
                    raise
                head = state["records"][feature]["head"]
            return finish(folder, data, feature, candidates, unseen, head)


def report(root):
    with locked(root) as (_, data):
        return {"assets": [{"id": item["id"], "feature": item["feature"], "kind": item["kind"],
                            "target": item["target"], "status": data["records"][item["id"]]["status"],
                            "attempts": len(data["records"][item["id"]]["attempts"]),
                            "approved_sha256": data["records"][item["id"]]["approved_sha256"],
                            "human_review_pending": data["records"][item["id"]].get("human_review_pending", False)}
                           for item in data["manifest"]["assets"]],
                "paid_credits": {"approved": data["manifest"].get("paid_credits", 0), "committed": committed(data),
                                 "assumed": sum(p["max"] for rec in data["records"].values() for p in rec.get("paid", [])
                                                if p["credits"] is None)}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("init")
    a.add_argument("--manifest", required=True, type=Path)
    a = sub.add_parser("request")
    a.add_argument("--asset", required=True)
    a = sub.add_parser("generate", help="Generate one asset with its approved generator and check it.")
    a.add_argument("--asset", required=True)
    a = sub.add_parser("auto", help="Generate, check and publish a feature's assets to its work branch.")
    a.add_argument("--feature", required=True)
    a.add_argument("--max-pending-reviews", type=int, default=3)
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
    a.add_argument("--not-charged", action="store_true", help="The paid service's own page shows no charge for it.")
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
        elif args.command == "generate":
            result = generate(root, args.asset)
        elif args.command == "auto":
            result = auto(root, args.feature, args.max_pending_reviews)
        elif args.command == "defer":
            result = defer(root, args.asset, args.reason)
        elif args.command == "ingest":
            result = ingest(root, args.asset, args.input, args.surface, args.session_ref,
                            args.subscription_only_confirmed, args.original, args.conversion)
        elif args.command in ("approve", "reject"):
            result = review(root, args.asset, args.sha256, args.evidence, args.command == "approve")
        elif args.command == "abandon":
            result = abandon(root, args.asset, args.evidence, args.not_charged)
        elif args.command == "publish":
            result = publish(root, args.feature, args.max_pending_reviews)
        else:
            result = report(root)
        print(json.dumps(result, ensure_ascii=False))
        return 2 if result.get("status") in ("rejected", "deferred", "waiting") and args.command != "defer" else 0
    except (FactoryError, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "blocked", "detail": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
