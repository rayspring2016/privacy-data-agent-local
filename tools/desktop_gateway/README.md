# Desktop gateway maintenance reference

These files preserve the Hook and broker changes used by the existing macOS deployment. They are maintenance references, not a standalone gateway installer. The existing trusted deployment must supply the pinned runtime and manifest, sandbox vendor, document_gateway, and other supporting modules. Client executables are discovered locally; no personal paths or business data are bundled.

Run Hook tests with HOOK_PATH pointing to the installed desktop_hook.py. A copied reference directory alone cannot run the sandbox integration test. The generic application installer does not enable or trust these Hooks.
