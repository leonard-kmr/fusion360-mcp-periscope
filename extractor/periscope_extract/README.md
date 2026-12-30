# Evaluated geometry and document reads

The Fusion add-in calls this package on the main thread. Each request turns live Fusion objects into plain data, using only the standard library and Fusion. No request stores a proxy for the next one.

Body discovery reads the root collection before checking occurrence proxies. A proxy must agree with the requested occurrence path. Keep assembly coordinates separate from component coordinates. A topology query resolves exactly one body, scans indexed faces or edges, and reads only the requested descriptors. Offsets advance across filtered and unreadable entries. Warnings indicate gaps even when the final page has no continuation.

A selection has no Fusion revision identifier. Its cursor checks the ordered entities, their context and picked points, and the active document on each continuation. If the check cannot finish within the budget, the caller gets an explicit limitation.

The [inspection skill](../../skills/periscope/SKILL.md) explains how to compose these results into measurements.
