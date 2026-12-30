# Installing and upgrading

Run `python install/install.py` from the repository root to install the Fusion add-in, diagnostic script and server environment. Start Periscope in Fusion and register the server as described in the [quick start](../README.md).

For an existing installation, keep the previous checkout for rollback. Confirm which clone the MCP client launches and back up any custom files inside the installed Periscope and PeriscopeDump folders. The installer replaces these directories. Stop the add-in, update that clone, run `python install/install.py --sync` if dependencies are already present, and run Periscope again. Sync refreshes the installed code and keeps the existing token. Restart the MCP client so it discovers the updated schemas.

Run `python install/verify.py --probe` on an open Design. It checks the local bridge and samples the first root body's topology if available. On a Drawing it tests metadata and PDF capture. Use `--save` only with a private destination. To roll back, restore the previous checkout, repeat the sync and reload both processes. Check both versions with `fusion_health`.

For Claude Desktop, `python install/build_mcpb.py` builds a local launcher with absolute paths. Install the regenerated bundle after moving the clone or updating the tool list. Keep the bundle local.
