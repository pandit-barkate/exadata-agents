# Exadata image and OS patching (same major release)
Always: image_version, cluster_status, grid_version, os_health, staged_patches. On-prem also cell_image_versions, cell_health and cell_griddisks.
Database nodes: patchmgr as root from a driving host that is not being updated, using a group file.
  ./patchmgr --dbnodes <group file> --precheck --repo <iso zip> --target_version <version>
  ./patchmgr --dbnodes <group file> --upgrade --repo <iso zip> --target_version <version> --rolling
Because the driving node cannot update itself, use one plan for the other nodes and a second change for the last node, or a driving host outside the cluster.
Storage cells, on-prem only:
  ./patchmgr -cells <group file> -reset_force
  ./patchmgr -cells <group file> -patch_check_prereq -rolling
  ./patchmgr -cells <group file> -patch -rolling
Every grid disk must be ONLINE with deactivation outcome Yes before starting. Rolling cell patching reduces redundancy while each cell is down: check disk group redundancy and time needed. Do not patch cells and database nodes at the same time.
ExaCS: Oracle patches storage servers and switches. The customer updates only the guest VM image, normally from the OCI console or API. If that is the right path, use need_info to tell the DBA to run the precheck there.
A step that reboots its own host loses its tracking. Never do this.
