# MCP interface

A local MCP client launches this package over stdio. The server describes read-only tools, passes named arguments to the authenticated Fusion bridge and returns its structured results. Keep stdout reserved for MCP. Diagnostic logs go to stderr.

Use a separate call for each page. The client preserves Fusion tokens verbatim and URL-encodes query arguments. Page positions belong to the same document, scope and filter. The bridge owns geometry, coordinate frames and units. The server embeds viewport images and Drawing PDFs as MCP content so the client never needs access to a temporary path.
