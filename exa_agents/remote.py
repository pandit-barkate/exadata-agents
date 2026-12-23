import base64
import subprocess
import time

from .config import clip, redact

SUDO = "sudo -n -H -u {user} bash -s"

# Starts a step in the background so a dropped SSH session cannot kill it.
# mkdir is atomic: starting the same job twice only attaches to the first one.
START = """set -eu
root="$HOME/.exa_agents"; job="$root/{job}"
mkdir -p "$root"; chmod 700 "$root"
if mkdir "$job" 2>/dev/null; then
  echo '{script}' | base64 -d > "$job/cmd.sh"
  nohup setsid bash -c 'echo $$ > "$1/pid"; bash "$1/cmd.sh" > "$1/out" 2>&1 < /dev/null; echo $? > "$1/rc.tmp"; mv "$1/rc.tmp" "$1/rc"' _ "$job" < /dev/null > /dev/null 2>&1 &
  echo started
else
  echo attached
fi
"""

POLL = """job="$HOME/.exa_agents/{job}"
if [ ! -d "$job" ]; then echo missing
elif [ -f "$job/rc" ]; then echo "done $(cat "$job/rc")"
elif [ ! -s "$job/pid" ]; then echo starting
elif kill -0 "$(cat "$job/pid")" 2>/dev/null; then echo running
elif [ -f "$job/rc" ]; then echo "done $(cat "$job/rc")"
else echo lost
fi
"""

OUTPUT = 'cat "$HOME/.exa_agents/{job}/out" 2>/dev/null | tail -c 200000; true'


class RemoteError(Exception):
    """The host could not be reached. The step may still be running there."""


class StepFailed(Exception):
    def __init__(self, message, output="", still_running=False):
        super().__init__(message)
        self.output = output
        self.still_running = still_running


class Remote:
    poll_seconds = 15
    start_grace_seconds = 120

    def __init__(self, inventory, checks):
        self.inventory = inventory
        self.checks = checks

    def argv(self, host, user):
        target = self.inventory.cluster_of(host)["nodes"][host]["ssh"]
        return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30",
                "--", target, SUDO.format(user=user)]

    def shell(self, host, user, script, timeout=180):
        try:
            p = subprocess.run(self.argv(host, user), input=script, capture_output=True, text=True,
                               errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RemoteError(f"{host}: no answer in {timeout}s")
        if p.returncode == 255:
            raise RemoteError(f"{host}: {p.stderr.strip()[-500:]}")
        return p.returncode, p.stdout, p.stderr

    def render_check(self, name, host, db):
        check = self.checks.get(name)
        if not check:
            raise ValueError(f"unknown check {name!r}")
        cluster = self.inventory.cluster_of(host)
        if cluster["platform"] not in check.get("platforms", ["onprem", "exacs"]):
            raise ValueError(f"check {name} is not for {cluster['platform']}")
        env = check["env"]
        if env == "db":
            if db in ("", "none", "grid"):
                raise ValueError(f"check {name} needs a database")
            env = db
        script = self.inventory.environment(host, env)
        if "sql" in check:
            script += ("sqlplus -s -L / as sysdba <<'EOSQL'\nwhenever sqlerror exit failure\n"
                       "set pages 500 lines 250 tab off trimspool on\n" + check["sql"] + "\nexit\nEOSQL\n")
        else:
            command = check["command"].replace("{cell_group}", cluster.get("cell_group", ""))
            if check["env"] == "db":
                command = command.replace("{db_unique_name}", cluster["databases"][db]["db_unique_name"])
            script += command + "\n"
        return self.inventory.user(host, check["role"]), script

    def run_check(self, name, host, db=""):
        """Run one read-only catalog check. Problems are returned as evidence, not raised."""
        result = {"check": name, "host": host, "db": db, "time": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime())}
        try:
            user, script = self.render_check(name, host, db)
            encoded = base64.b64encode(script.encode()).decode()
            rc, out, err = self.shell(host, user, f'timeout 150 bash -c "$(echo {encoded} | base64 -d)" < /dev/null\n')
            result.update(rc=rc, output=clip(redact(out + (f"\nstderr:\n{err}" if err.strip() else ""))))
        except (ValueError, RemoteError) as e:
            result.update(rc=-1, output=f"check could not run: {e}")
        return result

    def run_job(self, host, user, script, job, timeout_minutes, log=print):
        """Run an approved step, or attach to it if it was already started. Returns its output."""
        encoded = base64.b64encode(script.encode()).decode()
        rc, out, err = self.shell(host, user, START.format(job=job, script=encoded))
        if rc != 0:
            raise StepFailed(f"could not start on {host}: {(out + err).strip()[-500:]}")
        begun = time.monotonic()
        while True:
            try:
                state = self.shell(host, user, POLL.format(job=job))[1].strip()
            except RemoteError as e:
                log(f"  connection problem, will keep trying: {e}")
                state = "unreachable"
            elapsed = time.monotonic() - begun
            if state.startswith("done"):
                output = self.job_output(host, user, job)
                if state != "done 0":
                    raise StepFailed(f"exit code {state[5:]}", output)
                return output
            if state in ("lost", "missing", "") or (state == "starting" and elapsed > self.start_grace_seconds):
                raise StepFailed("the step stopped without an exit code (host reboot or kill?). "
                                 "Check the host before doing anything else.", self.job_output(host, user, job))
            if elapsed > timeout_minutes * 60:
                raise StepFailed(f"not finished after {timeout_minutes} minutes. IT MAY STILL BE RUNNING on {host}, "
                                 f"job {job}.", self.job_output(host, user, job), still_running=True)
            time.sleep(self.poll_seconds)

    def job_output(self, host, user, job):
        try:
            return clip(redact(self.shell(host, user, OUTPUT.format(job=job))[1]))
        except RemoteError as e:
            return f"[output not available: {e}]"
