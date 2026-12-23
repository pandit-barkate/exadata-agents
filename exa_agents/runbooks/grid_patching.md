# Grid patching
Always: grid_version, grid_patches, cluster_status, asm_diskgroups, os_health, staged_patches. The cluster upgrade state must be NORMAL. On-prem also check cell_griddisks.
On-prem: rolling, one node at a time. Run opatchauto apply <patch dir> -oh <grid home> -analyze as root on every node first, then apply on node 1, check the cluster, then node 2. Prefer out-of-place if a new Grid home is staged.
ExaCS: as root on one node, dbaascli grid patch --targetVersion <version> --executePrereqs, then the same without --executePrereqs. Confirm with exacs_syntax. A failed run is continued with --resume, not restarted.
Services relocate during rolling patching. Say in impact that sessions without Application Continuity will be disconnected.
After: same patch level on all nodes, upgrade state NORMAL, all resources online.
