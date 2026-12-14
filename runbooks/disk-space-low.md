# NodeDiskSpaceLow

A node's filesystem is above 85% used.

## Check
- Which node and mount: `node_filesystem_avail_bytes / node_filesystem_size_bytes`
- Large container logs or unused images: `crictl images`, `du -sh /var/log/*`

## Fix
- Prune unused images: `crictl rmi --prune`
- Rotate or truncate runaway logs, then fix the app that writes them
- If it keeps happening, increase the node volume size
