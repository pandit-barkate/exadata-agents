# Database patching (RU and one-off)
Always: db_patches, db_sqlpatch, db_invalid_objects, db_status, staged_patches, os_health. Grid must be at the same or a later RU than the database. If Data Guard exists, patch the standby first and run datapatch only on the primary after all homes are patched.
On-prem, preferred out-of-place: prepare a new home at the target RU, then move the database node by node with srvctl, then run datapatch once.
On-prem in-place: check the OPatch version against the patch README, run opatchauto apply <patch dir> -analyze as root, then opatchauto apply node by node (rolling).
ExaCS: use dbaascli as root, not opatch or opatchauto. Get syntax from exacs_syntax and the target from exacs_images. Run the command with --executePrereqs as its own step first. Moving a database to a home at the target RU is the lower-risk option.
After: datapatch status SUCCESS in db_sqlpatch, no new invalid objects, all instances and services up.
