# Fusion add-in

Fusion loads the manifest and calls the add-in entry point. The installer places the extractor beside the bridge so Fusion can import it without a separate Python environment. Run on Startup keeps the local connector available when Fusion launches.

The bridge accepts authenticated reads on loopback. Its listener delegates each request to the Fusion thread. Stop and run Periscope after updating the installed Python modules so old imports and event handlers are released. No design needs to be saved or reopened.
