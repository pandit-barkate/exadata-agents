# Exadata agents

Picks up ServiceNow tickets for Exadata (on-prem and ExaCS), finds the cause, proposes a fix, waits for your approval, runs it, validates it and updates the ticket. Every stage is saved to GitHub.

| Agent | What it does | Uses Claude |
|---|---|---|
| Orchestrator | Moves tickets through the stages, saves to GitHub, shows status | no |
| Issue | Runs read-only checks, finds root cause, writes the plan | yes |
| Verify | Fixed safety rules, then an independent review. Then waits for you | yes |
| Executor | Runs exactly the approved steps, stops at the first failure | no |
| Validator | Runs checks after the change, decides if it is fixed, writes the RCA | yes |
| Update ticket | Adds the work note, optionally resolves the incident | no |

## Needs

A Linux jump host with Python 3.11 or later, git, ssh, and Claude Code logged in. No Python packages. Claude calls use your Claude plan's limits, or API billing if Claude Code is logged in that way. A free ServiceNow developer instance is enough for testing.

## Start

Practice run, nothing real is contacted:

    python3 -m exa_agents demo
    python3 -m exa_agents demo --claude
    python3 -m exa_agents demo --scenario image_patch

image_patch is a failed database node image update, 25.2.12 to 25.2.15, with made-up patchmgr logs in exa_agents/scenarios/image_patch. It uses real Claude.

Real setup:

    cp config.example.toml config.toml      (edit it)
    export SNOW_USER=... SNOW_PASSWORD=...
    python3 -m exa_agents check
    python3 -m exa_agents run --every 5

In a second terminal:

    python3 -m exa_agents status
    python3 -m exa_agents show INC0012345
    python3 -m exa_agents approve INC0012345
    python3 -m exa_agents approve INC0012345 --change CHG0012345
    python3 -m exa_agents reject INC0012345 --reason "duplicate"
    python3 -m exa_agents retry INC0012345 --note "target RU is 19.25, patch staged in /u01/patches"
    python3 -m exa_agents resume INC0012345

retry makes a new diagnosis and plan. resume continues where it stopped; a step that was already started is attached to, never run again.

## Order for going live

1. demo
2. mode dry_run with a test cluster. Real tickets and real read-only checks, but no changes and no ticket updates.
3. mode live on a test cluster only in the inventory
4. mode live, production, database issues first. Patching last.

## Safety

- Before approval, agents can run only the read-only checks in exa_agents/checks.toml.
- Claude gets no tools. It never sees SSH targets or passwords, and cannot run anything itself.
- Approval is typed in a terminal and covers one exact plan. If a command, host or home changes, it is void.
- Patching and upgrades need a ServiceNow change in Implement state, and start only inside its window. The window is checked at the start, not between steps.
- One change at a time per cluster.
- Steps run in the background on the server, so a lost SSH connection does not kill a patch.
- Rollback is never automatic. A failed step stops the run and shows you the rollback.
- The safety rules in policy.py catch known mistakes only. Your reading of the plan is the real control.

## Before using it on real systems

- Ticket text, database names, logs and command output are sent to Claude and saved in the GitHub repo. Get your company's and customer's approval, and keep the repo private. Password patterns are removed, but this is not perfect.
- The SSH user needs passwordless sudo to oracle, grid and root. Protect the jump host accordingly.
- Test the entries in checks.toml on your versions. They have not been run on a real Exadata.
- After an out-of-place patch or upgrade, update grid_home or oracle_home in config.toml.
- Compare the runbooks with your own standards and current My Oracle Support notes, and edit them. The agents follow what is written there.

## Files

- exa_agents/checks.toml: read-only checks, add your own
- exa_agents/runbooks: how your team does each kind of work
- exa_agents/prompts: instructions for each agent
- records/TICKET: plan.md, rca.md and state.json for each ticket; records/STATUS.md lists all

Tests: python3 -m unittest tests.test_agents
