# Database issue
Tablespace full: check tablespace_usage, datafiles and asm_diskgroups. Compare against max size, not current size. Smallfile: add a datafile or raise maxsize. Bigfile: resize or raise maxsize; a datafile cannot be added. Confirm the disk group has usable space (Usable_file_MB, not Free_MB) first. Switch to the right PDB with alter session set container.
FRA full: check recovery_area, rman_backups and dataguard_status. Never delete archive logs at OS level. Delete only with RMAN and only logs that are backed up and applied on standbys. Raising db_recovery_file_dest_size is the quick reversible option if the disk group has space.
Blocking: identify the final blocker. Killing a session is a business decision: ask with need_info unless the ticket or DBA notes already authorise it.
Instance or service down: check cluster_status, alert_log and crs_alert_log before any restart. Find why it went down.
Performance: check active_waits, resource_limits, os_health. Do not change parameters without evidence. On Exadata on-prem also check cell_health.
ORA-600 or ORA-7445: collect evidence and use need_info to recommend an Oracle SR. Do not guess a patch.
