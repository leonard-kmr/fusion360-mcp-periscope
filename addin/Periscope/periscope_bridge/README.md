# From loopback HTTP to the Fusion thread

The listener authenticates each GET and uses a fixed route registry. The executor coordinates a custom event to run the operation on the Fusion thread. The operation resolves an open document, validates arguments and calls the extractor. HTTP workers must never inspect Fusion objects directly.

Body and topology reads follow the existing Design resolution rules. Selection and camera reads always describe the active UI. Duplicate exact document names are ambiguous. A stale selection cursor returns a bad request so the client can restart. Errors from one unreadable entity stay local to the result whenever a safe continuation exists.
