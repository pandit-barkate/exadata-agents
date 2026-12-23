# Grid upgrade
The target version must be given in the ticket or notes. If it is missing, use need_info.
Always: grid_version, grid_patches, cluster_status, asm_diskgroups, os_health, image_version. Confirm the Exadata image and all database versions are supported with the target Grid release; if evidence does not show this, ask the DBA to confirm it from My Oracle Support.
On-prem: new home, out-of-place. Run cluvfy stage -pre crsinst -upgrade -rolling as the grid user, then gridSetup.sh in silent mode with a response file staged by the DBA, then rootupgrade.sh as root on the first node, then the others in order, then the config tools step.
ExaCS: as root, dbaascli grid upgrade --version <version> --executePrereqs, then without --executePrereqs. Confirm with exacs_syntax. --resume continues a failed run and --revert undoes it.
Do not change disk group compatibility in the same change: that cannot be reversed.
After: active version is the target on all nodes, upgrade state NORMAL, all resources online.
