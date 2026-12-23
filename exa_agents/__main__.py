import argparse
import shutil
import sys
import time
from pathlib import Path

from . import config as cfg
from . import demo
from .agents import AgentError, Claude
from .orchestrator import CaseError, Orchestrator
from .policy import plan_hash
from .records import Records, plan_text, status_text
from .remote import Remote
from .servicenow import ServiceNow, ServiceNowError


def build(path):
    config = cfg.load(path)
    records = config.get("records", {})
    return Orchestrator(config, Claude(config.get("claude", {})), ServiceNow(config["servicenow"]),
                        Remote(config["inventory"], cfg.load_checks()),
                        Records(config["base"] / records.get("directory", "records"), records.get("git_remote", "")))


def approve(orch, number, change=""):
    """Approval needs a person at a terminal who has seen this exact plan."""
    case = orch.open_case(number, "awaiting_approval")
    digest = plan_hash(orch.inventory, case)
    print(plan_text(case, orch.inventory))
    if not sys.stdin.isatty():
        raise CaseError("approval must be typed in a terminal")
    print(f"Mode: {orch.config['mode']}. To run exactly these steps, type: approve {digest[:8]}")
    if input("> ").strip() != f"approve {digest[:8]}":
        print("Not approved. Nothing was changed.")
        return
    orch.approve(number, digest, change)
    orch.advance(number)


def check_setup(orch):
    """Test every connection without changing anything."""
    def test(name, action):
        try:
            print(f"ok    {name}: {action()}")
        except Exception as e:
            print(f"FAIL  {name}: {e}")
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
    test("claude", lambda: orch.llm.ask("setup", "Answer in the schema.", "Set ok to true.", schema))
    test("servicenow", lambda: f"{len(orch.snow.new_tickets())} matching tickets")
    if orch.records.remote:
        test("github", lambda: orch.records.git("ls-remote", "origin") and "reachable")
    for host in orch.inventory.host_cluster:
        for role in ("oracle", "grid", "root"):
            user = orch.inventory.user(host, role)

            def login(host=host, user=user):
                rc, out, err = orch.remote.shell(host, user, "id -un\n", 40)
                if rc or out.strip() != user:
                    raise RuntimeError((err or out).strip()[-300:])
                return "login and sudo work"
            test(f"{host} as {user}", login)


def run_demo(use_claude, scenario):
    directory = Path("demo_records")
    if directory.exists():
        shutil.rmtree(directory)
    if scenario == "image_patch":
        (snow, remote), use_claude = demo.image_patch(), True
    else:
        snow, remote = demo.DemoServiceNow(), demo.DemoRemote
    orch = Orchestrator(demo.CONFIG, Claude({}) if use_claude else demo.DemoClaude(), snow,
                        remote(demo.CONFIG["inventory"], cfg.load_checks()), Records(directory))
    orch.run_all()
    number = snow.ticket["number"]
    if orch.records.load(number)["stage"] == "awaiting_approval":
        approve(orch, number, "CHG0040012" if scenario == "image_patch" else "")
    print(status_text(orch.records.all()))
    print(f"Records are in {directory.resolve()}")


def main():
    parser = argparse.ArgumentParser(prog="exa_agents")
    parser.add_argument("--config", default="config.toml")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("demo", help="practice run, nothing real is contacted")
    p.add_argument("--claude", action="store_true", help="use real Claude answers on the simulated Exadata")
    p.add_argument("--scenario", choices=["tablespace", "image_patch"], default="tablespace",
                   help="image_patch: node image update fails, always uses real Claude")
    sub.add_parser("check", help="test Claude, ServiceNow, GitHub and SSH access")
    p = sub.add_parser("run", help="pick up tickets and work on them")
    p.add_argument("--every", type=int, metavar="MINUTES", help="keep running")
    sub.add_parser("status", help="show all tickets")
    for name, text in (("show", "show the plan"), ("approve", "read and approve a plan"), ("reject", "close without action"),
                       ("retry", "diagnose again, with a note"), ("resume", "continue a blocked ticket where it stopped")):
        p = sub.add_parser(name, help=text)
        p.add_argument("number")
        if name == "approve":
            p.add_argument("--change", default="", help="ServiceNow change number")
        if name == "reject":
            p.add_argument("--reason", required=True)
        if name == "retry":
            p.add_argument("--note", default="")
    args = parser.parse_args()

    if args.cmd == "demo":
        return run_demo(args.claude, args.scenario)
    orch = build(args.config)
    if args.cmd == "check":
        check_setup(orch)
    elif args.cmd == "run":
        while True:
            orch.run_all()
            if not args.every:
                break
            time.sleep(args.every * 60)
        print(status_text(orch.records.all()))
    elif args.cmd == "status":
        print(status_text(orch.records.all()))
    elif args.cmd == "show":
        case = orch.open_case(args.number)
        print(f"Stage: {case['stage']}\nDetail: {case['message']}\n")
        if case["plan"]:
            print(plan_text(case, orch.inventory))
    elif args.cmd == "approve":
        approve(orch, args.number, args.change)
    elif args.cmd == "reject":
        orch.reject(args.number, args.reason)
    elif args.cmd == "retry":
        orch.retry(args.number, args.note)
        orch.advance(args.number)
    elif args.cmd == "resume":
        orch.resume(args.number)
        orch.advance(args.number)


if __name__ == "__main__":
    try:
        main()
    except (cfg.ConfigError, CaseError, ServiceNowError, AgentError) as e:
        sys.exit(f"Error: {e}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped. A step already started on a server keeps running there; run again to attach to it.")
