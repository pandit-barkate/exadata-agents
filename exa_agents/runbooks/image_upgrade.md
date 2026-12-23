# Exadata image upgrade (new major release)
Follow image patching, and in addition:
Confirm the upgrade path from the current image is supported, and that Grid and database versions are supported on the target image. If evidence does not show this, ask the DBA to confirm it from the target release README.
A new major Oracle Linux version needs custom RPMs listed and removed or replaced. Include the full patchmgr precheck as a separate step.
Patchmgr takes a backup of the database node by default. Do not use --nobackup.
Rollback of a database node: patchmgr --dbnodes <group file> --rollback.
ExaCS: guest VM image major upgrades are started from the OCI console or API. Storage and switches belong to Oracle.
