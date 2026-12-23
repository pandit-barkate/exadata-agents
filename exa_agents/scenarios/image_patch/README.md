# Scenario: rolling image update of a database node fails, 25.2.12 to 25.2.15

Made-up logs in the style of patchmgr. Not from a real system, and not checked against real 25.2 output. Build dates and file names are invented.

Files are named check.host.txt. A file ending in .after.txt is used once the simulated upgrade has succeeded. Edit them, or replace patchmgr_log.exadb01.txt with your own cleaned log, to try other failures. simulate_step in demo.py knows only this failure.
