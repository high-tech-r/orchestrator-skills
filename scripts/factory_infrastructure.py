"""Operator-owned IaC staging ledger: Terraform/OpenTofu saved plans, Ansible check.

No provider installation, import, destroy, production apply, or automatic retry.
Trusted source, provider credentials and state are outside coding workers.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time

import factory_common as common
import factory_worktree as wt
from factory_worktree import FactoryError

ENGINES = {"terraform", "tofu", "ansible-playbook"}
CREDENTIALS = {"CLOUDFLARE_API_TOKEN", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "GOOGLE_APPLICATION_CREDENTIALS", "ARM_CLIENT_ID", "ARM_CLIENT_SECRET", "ARM_TENANT_ID", "ARM_SUBSCRIPTION_ID", "SSH_AUTH_SOCK"}
BASE = {"id", "engine", "executable", "executable_sha256", "commit", "directory", "environment", "credential_env", "timeout_seconds"}
STATES = {"draft", "planning", "planned", "no_changes", "check_completed", "blocked", "approved", "applying", "applied_unverified", "verified", "recovery_required", "withdrawn"}
MAX_OUTPUT = 16 * 1024 * 1024
MAX_SOURCE_FILES = 10000
GRACE_SECONDS = 300  # after an interrupt an engine finishes resources in progress
MAX_SOURCE_BYTES = 256 * 1024 * 1024


def now(): return datetime.now(timezone.utc)


def match(value, pattern, label):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise FactoryError("Invalid " + label + ".")
    return value


def digest(data): return hashlib.sha256(data).hexdigest()


def fingerprint(value): return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def canonical_file(value):
    if not isinstance(value, str): raise FactoryError("Expected path string.")
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path or not path.is_file() or not stat.S_ISREG(path.lstat().st_mode):
        raise FactoryError("Use an absolute canonical regular file.")
    return path


def file_hash(path, max_bytes=512 * 1024 * 1024):
    path = canonical_file(str(path))
    h = hashlib.sha256(); total = 0
    with path.open("rb") as f:
        for part in iter(lambda: f.read(1024 * 1024), b""):
            total += len(part)
            if total > max_bytes: raise FactoryError("File size exceeds limit.")
            h.update(part)
    return h.hexdigest()


def plan(value):
    if not isinstance(value, dict) or value.get("engine") not in ENGINES:
        raise FactoryError("Unknown infrastructure engine.")
    expected = BASE | ({"inventory", "playbook"} if value["engine"] == "ansible-playbook" else {"data_dir", "workspace"})
    if set(value) != expected or value["environment"] != "staging":
        raise FactoryError("Require exact staging-only manifest fields.")
    match(value["id"], r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", "change ID")
    match(value["commit"], r"[a-f0-9]{40}", "commit")
    match(value["executable_sha256"], r"[a-f0-9]{64}", "engine SHA256")
    if not isinstance(value["executable"], str) or not Path(value["executable"]).is_absolute():
        raise FactoryError("Require absolute trusted engine executable.")
    wt.path_scope(value["directory"])
    if type(value["timeout_seconds"]) is not int or not 10 <= value["timeout_seconds"] <= 1800:
        raise FactoryError("Timeout must be 10–1800 seconds.")
    creds = value["credential_env"]
    if not isinstance(creds, list) or any(not isinstance(c, str) or c not in CREDENTIALS for c in creds) or len(set(creds)) != len(creds):
        raise FactoryError("Credential names must be in fixed allowlist.")
    if value["engine"] == "ansible-playbook":
        wt.path_scope(value["inventory"]); wt.path_scope(value["playbook"])
    else:
        if value["workspace"] != "staging" or not isinstance(value["data_dir"], str) or not Path(value["data_dir"]).is_absolute():
            raise FactoryError("Use separately initialized staging workspace and private external TF_DATA_DIR.")
    return value


def event(record, action, evidence=None):
    if evidence is not None: common.nonempty(evidence)
    record["events"].append({"at": now().isoformat(), "action": action, "evidence": evidence})


def require(record, *allowed):
    if record["state"] not in allowed:
        raise FactoryError("State does not allow action; no retry or forced apply.")


def init(root, value):
    wt.canonical_dir(root, require_exists=False); value=plan(value)
    root.mkdir(mode=0o700)
    common.write_state(root, {"schema":1,"plan":value,"fingerprint":fingerprint(value),"state":"draft","source_sha256":None,
                              "saved_plan_sha256":None,"summary":None,"approved_until":None,"events":[]})


@contextmanager
def locked(root):
    with common.launcher_lock(root):
        record=common.read_json(root/"state.json")
        if not isinstance(record, dict) or record.get("schema") != 1 or record.get("state") not in STATES or fingerprint(plan(record["plan"])) != record.get("fingerprint"):
            raise FactoryError("Infrastructure ledger drift.")
        yield record


def disjoint(a,b):
    if a == b or a.is_relative_to(b) or b.is_relative_to(a):
        raise FactoryError("Repository, ledger and engine data directory must be disjoint.")


def verify_source(repo, root, value):
    wt.verify_repo(repo, root)
    if not wt.clean(repo) or wt.git_text(repo,"rev-parse","HEAD") != value["commit"]:
        raise FactoryError("Use clean checkout of exact approved commit.")
    work=wt.canonical_dir(repo/value["directory"])
    # Require the IaC directory to contain ONLY tracked regular files. No ignored
    # tfvars, local state, hidden generated config, symlinks or submodules.
    raw=wt.git(repo,"ls-tree","-r","-z",value["commit"],"--",value["directory"])
    tracked={}; total=0
    for item in raw.split(b"\0"):
        if not item: continue
        meta,name=item.split(b"\t",1); mode,kind,blob=meta.split()
        rel=wt.path_scope(name.decode("utf-8")); path=repo/rel
        if kind != b"blob" or mode not in (b"100644",b"100755") or not path.is_relative_to(work):
            raise FactoryError("Unsupported tracked IaC entry.")
        if path.name.startswith(".env") or path.name.endswith((".tfstate", ".tfstate.backup", ".pem", ".key")) or ".terraform" in path.parts:
            raise FactoryError("Credentials/state must be outside checked-out IaC files.")
        canonical_file(str(path)); info=path.lstat()
        if info.st_nlink != 1: raise FactoryError("Linked IaC file refused.")
        total+=info.st_size
        if total>MAX_SOURCE_BYTES or len(tracked)>=MAX_SOURCE_FILES: raise FactoryError("IaC source exceeds bound.")
        # Git status alone may hide assume-unchanged/skip-worktree entries.
        body=path.read_bytes()
        if body != wt.git(repo,"cat-file","blob",blob.decode("ascii")):
            raise FactoryError("IaC bytes differ from exact committed blob.")
        tracked[rel]=digest(body)
    if not tracked: raise FactoryError("Empty tracked IaC directory.")
    actual=set()
    def walk_error(exc): raise FactoryError("Cannot inspect full IaC directory.") from exc
    for base,dirs,files in os.walk(work,followlinks=False,onerror=walk_error):
        for n in dirs:
            p=Path(base)/n
            if p.is_symlink(): raise FactoryError("Symlink in IaC directory.")
        for n in files:
            path=Path(base)/n; canonical_file(str(path)); actual.add(path.relative_to(repo).as_posix())
            if len(actual)>MAX_SOURCE_FILES: raise FactoryError("Too many IaC files.")
    if actual!=set(tracked): raise FactoryError("Untracked/ignored files in IaC directory; keep state and inputs external.")
    if value["engine"]=="ansible-playbook":
        for k in ("inventory","playbook"):
            if (work/value[k]).relative_to(repo).as_posix() not in tracked: raise FactoryError("Inventory/playbook must be tracked.")
    else:
        if (work/".terraform.lock.hcl").relative_to(repo).as_posix() not in tracked:
            raise FactoryError("Require tracked provider lock file.")
        data=wt.canonical_dir(Path(value["data_dir"])); common.private_root(data); disjoint(data,repo); disjoint(data,root)
    exe=canonical_file(value["executable"])
    if not os.access(exe,os.X_OK) or file_hash(exe)!=value["executable_sha256"]:
        raise FactoryError("Engine executable digest mismatch.")
    return work, fingerprint(tracked)


def supervise(process, seconds):
    """Wait for the engine. Returns why it had to be interrupted, or None.

    It is asked once to stop, so that it can save its state and release its lock.
    Further Ctrl-C only waits; nothing but the grace period forces the end.
    """
    with common.stop_signals(signal.SIGINT, signal.SIGTERM, signal.SIGHUP) as signals:
        end = time.monotonic() + seconds
        while process.poll() is None and not signals and time.monotonic() < end:
            time.sleep(0.1)
        if process.poll() is not None and not signals:
            return None
        reason = "was interrupted by " + signal.Signals(signals[0]).name if signals else "exceeded its time limit"
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                print(f"Engine {reason}; waiting up to {GRACE_SECONDS} s for it to save its state. Do not kill it.", file=sys.stderr, flush=True)
            except OSError:
                reason += " (terminal closed)"
        try:
            process.wait(GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            reason += " and had to be killed"
        return reason


class Engine:
    def __init__(self,value,work,root):
        self.value=value;self.work=work;self.root=root
        self.env={k:v for k,v in os.environ.items() if k in {"PATH","HOME","USER","LOGNAME","LANG","LC_ALL","XDG_CONFIG_HOME"} | set(value["credential_env"])}
        if value["engine"]=="ansible-playbook":
            self.env["ANSIBLE_HOST_KEY_CHECKING"]="True"
            self.env["ANSIBLE_NOCOLOR"]="1"
        else:
            self.env.update(TF_IN_AUTOMATION="1",TF_INPUT="0",TF_DATA_DIR=value["data_dir"])

    def run(self,args,log=None,allowed=(0,)):
        # Raw logs are potentially sensitive. Never print/return them to report.
        # Saved logs are private, exclusive, no arbitrary caller path.
        with tempfile.TemporaryFile(dir=self.root) as out, tempfile.TemporaryFile(dir=self.root) as err:
            try:
                # Own session: a second interrupt from the terminal would make the engine give up at once.
                p=subprocess.Popen([self.value["executable"],*args],cwd=self.work,env=self.env,stdin=subprocess.DEVNULL,
                                   stdout=out,stderr=err,start_new_session=True)
            except OSError:
                raise FactoryError("Engine operation unavailable/uncertain; inspect backend/host.") from None
            reason=supervise(p,self.value["timeout_seconds"])
            if reason: raise FactoryError(f"Engine {reason}; inspect backend/host.")
            out.seek(0); err.seek(0); body=out.read(MAX_OUTPUT+1); errors=err.read(MAX_OUTPUT+1)
            if len(body)>MAX_OUTPUT or len(errors)>MAX_OUTPUT: raise FactoryError("Engine output over limit; reconcile.")
            if log is not None:
                for suffix,data in (("stdout",body),("stderr",errors)):
                    target=self.root/(log+"."+suffix)
                    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                    with os.fdopen(fd,"wb") as f: f.write(data)
            if p.returncode not in allowed: raise FactoryError("Engine command failed; private inspection required.")
            return p.returncode,body

    def workspace(self):
        _,data=self.run(["workspace","show"])
        if data.strip()!=b"staging": raise FactoryError("Active IaC workspace is not staging.")

    def terraform_plan(self,path):
        self.workspace()
        self.run(["validate","-no-color"],"validate")
        code,_=self.run(["plan","-input=false","-no-color","-lock=true","-lock-timeout=30s","-detailed-exitcode","-out="+str(path)],"plan",allowed=(0,2))
        if not path.is_file() or path.is_symlink(): raise FactoryError("Engine did not produce regular saved plan.")
        path.chmod(0o600)
        _,body=self.run(["show","-json",str(path)])
        try: value=json.loads(body)
        except (ValueError,UnicodeError): raise FactoryError("Invalid plan JSON.") from None
        return code,value

    def terraform_apply(self,path):
        self.workspace()
        self.run(["apply","-input=false","-no-color","-lock=true","-lock-timeout=30s",str(path)],"apply")

    def ansible_check(self):
        args=["--inventory",self.value["inventory"],"--limit","staging",self.value["playbook"]]
        self.run(["--syntax-check",*args],"syntax")
        self.run(["--check","--diff",*args],"check")


def summarize(value,code):
    # Strict known action vectors. No actual address, names or values in summary.
    if not isinstance(value,dict) or not isinstance(value.get("format_version"),str) or value["format_version"].split(".")[0]!="1":
        raise FactoryError("Unsupported plan JSON format.")
    counts={n:0 for n in ("create","update","read","no-op","delete","replace","other")}
    blocked=set()
    if value.get("errored") or value.get("complete") is False or value.get("deferred_changes") or value.get("applyable") is False and code==2:
        blocked.add("incomplete_or_not_applyable")
    if value.get("action_invocations") or value.get("resource_actions"):
        blocked.add("provider_action_invocations")
    if any(isinstance(c,dict) and c.get("status") in ("fail","error") for c in (value.get("checks") or [])):
        blocked.add("failed_checks")
    changes=value.get("resource_changes",[]); outputs=value.get("output_changes",{})
    if not isinstance(changes,list) or not isinstance(outputs,dict): raise FactoryError("Invalid plan change arrays.")
    for item in changes:
        if not isinstance(item,dict) or not isinstance(item.get("change"),dict): raise FactoryError("Invalid resource change.")
        change=item["change"]; actions=change.get("actions")
        if item.get("previous_address") or item.get("deposed") or change.get("importing") is not None or item.get("importing") is not None:
            blocked.add("move_import_or_deposed")
        if actions in (["delete","create"],["create","delete"]): key="replace"
        elif isinstance(actions,list) and len(actions)==1 and actions[0] in ("create","update","read","no-op","delete"): key=actions[0]
        else: key="other"
        counts[key]+=1
        if key in ("delete","replace","other"): blocked.add("destructive_or_unknown_action")
    output_changes=0
    for change in outputs.values():
        if not isinstance(change,dict): raise FactoryError("Invalid output change.")
        actions=change.get("actions")
        if actions not in (["no-op"],["create"],["update"]): blocked.add("destructive_or_unknown_output")
        if actions!=["no-op"]: output_changes+=1
    if value.get("resource_drift"): blocked.add("external_drift_requires_reconciliation")
    changes_count=counts["create"]+counts["update"]+counts["delete"]+counts["replace"]+counts["other"]+output_changes
    if (code==0 and changes_count) or (code==2 and not changes_count): blocked.add("exit_code_summary_mismatch")
    return {"resource_counts":counts,"output_changes":output_changes,"blocked_reasons":sorted(blocked),"exit_code":code}


def prepare(root,record,repo,engine_factory=Engine):
    require(record,"draft"); value=record["plan"]
    work,source=verify_source(repo,root,value)
    record["source_sha256"]=source;record["state"]="planning";event(record,"plan_intent");common.write_state(root,record)
    try:
        engine=engine_factory(value,work,root)
        if value["engine"]=="ansible-playbook":
            engine.ansible_check();record["summary"]={"check_exit":0,"simulation_only":True};record["state"]="check_completed"
        else:
            path=root/"saved.plan"
            if path.exists() or path.is_symlink(): raise FactoryError("Existing saved plan refused.")
            code,raw=engine.terraform_plan(path);summary=summarize(raw,code)
            record["saved_plan_sha256"]=file_hash(path);record["summary"]=summary
            record["state"]="blocked" if summary["blocked_reasons"] else ("no_changes" if code==0 else "planned")
            if code not in (0,2): raise FactoryError("Invalid plan exit status.")
        # Source modifications while executing never become approved plans.
        if verify_source(repo,root,value)[1]!=source: raise FactoryError("Source changed during plan/check.")
        event(record,"plan_or_check_observed")
    except Exception:
        record["state"]="recovery_required";event(record,"plan_or_check_uncertain");common.write_state(root,record);raise
    common.write_state(root,record)


def approve(record,sha,evidence):
    require(record,"planned")
    if record["summary"]["blocked_reasons"] or sha!=record["saved_plan_sha256"]: raise FactoryError("Approve exact safe saved-plan digest only.")
    event(record,"operator_reviewed_exact_plan_and_staging_scope",evidence)
    record["approved_until"]=(now()+timedelta(hours=24)).isoformat();record["state"]="approved"


def apply(root,record,repo,engine_factory=Engine):
    require(record,"approved"); value=record["plan"]
    if value["engine"]=="ansible-playbook" or now()>=datetime.fromisoformat(record["approved_until"]): raise FactoryError("No authorized apply.")
    work,source=verify_source(repo,root,value);path=root/"saved.plan"
    if source!=record["source_sha256"] or file_hash(path)!=record["saved_plan_sha256"]: raise FactoryError("Source/saved-plan drift.")
    record["state"]="applying";event(record,"apply_intent");common.write_state(root,record)
    try:
        engine_factory(value,work,root).terraform_apply(path)
        record["state"]="applied_unverified";event(record,"engine_apply_completed_not_health_verified")
    except Exception:
        record["state"]="recovery_required";event(record,"apply_uncertain_never_retry");common.write_state(root,record);raise
    common.write_state(root,record)


def confirm(record,evidence):
    require(record,"applied_unverified");event(record,"operator_verified_actual_infrastructure",evidence);record["state"]="verified"


def withdraw(record,evidence):
    require(record,"draft","planning","planned","no_changes","check_completed","blocked","approved","applying","applied_unverified","recovery_required")
    event(record,"operator_reconciled_and_withdrew_no_automatic_rollback",evidence);record["state"]="withdrawn"


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--root",type=Path,required=True);sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("init").add_argument("--manifest",type=Path,required=True)
    sub.add_parser("report")
    for cmd in ("plan","apply"):
        a=sub.add_parser(cmd);a.add_argument("--repo",type=Path,required=True);a.add_argument("--operator-confirmation",action="store_true",required=True)
    for cmd in ("approve","confirm","withdraw"):
        a=sub.add_parser(cmd);a.add_argument("--evidence",required=True);a.add_argument("--human-confirmation",action="store_true",required=True)
        if cmd=="approve": a.add_argument("--sha256",required=True)
    args=p.parse_args(argv)
    try:
        if args.command=="init": init(args.root,common.read_json(args.manifest,16384));return 0
        with locked(args.root) as record:
            c=args.command
            if c=="report": print(json.dumps(record,ensure_ascii=False,indent=2));return 0
            if c=="plan": prepare(args.root,record,args.repo)
            elif c=="apply": apply(args.root,record,args.repo)
            elif c=="approve": approve(record,args.sha256,args.evidence)
            elif c=="confirm": confirm(record,args.evidence)
            else: withdraw(record,args.evidence)
            common.write_state(args.root,record)
            print(json.dumps({"state":record["state"],"summary":record["summary"],"saved_plan_sha256":record["saved_plan_sha256"]},ensure_ascii=False))
            return 2 if record["state"] in ("blocked","recovery_required") else 0
    except (FactoryError,OSError,ValueError,KeyError,TypeError) as exc:
        print(f"Infrastructure operation refused: {exc}",file=sys.stderr);return 2


if __name__=="__main__": sys.exit(main())
