# VSIX verification and publishing checklist

## Prepare a candidate

- Record the release owner, Git commit, extension version, target OS and architecture.
- Confirm that the Marketplace publisher account controls the publisher and extension ID in `package.json`. Confirm version availability with the release owner.
- Choose a specific CGC release tag. Obtain and verify its engine asset independently. Keep the original filename. Use a clean checkout so the package does not pick up binaries for a previous build.
- From `extensions/vscode`, set `CGC_BINARY_TAG` to that tag in the build environment and leave `CGC_BINARY_SKIP` unset. Build on the target platform or set `CGC_BINARY_PLATFORM` and `CGC_BINARY_ARCH` for the intended platform.

```sh
npm ci
npm run compile
node --test "out/testing/*.test.js"
python scripts/test_check_package.py
npm run package:vsix
```

Check the resulting package against the independently verified release asset.
For a Windows build, replace both example paths with the actual files.

```sh
python scripts/check-package.py path/to/candidate.vsix path/to/cgc-windows.exe
```

The check compares extension metadata and the packaged executable bytes.
It cannot establish the origin of the reference file or launch the extension.

## Test the installation

- On a clean target machine, confirm that no external `cgc` is on PATH. Use a fresh VS Code profile with no `cgc.executable` override.
- Install the candidate using **Extensions → Install from VSIX**. Reload the window and open a small local test workspace.
- Run **CGC: Open Command Center**. In **Output → CodeGraphContext**, confirm the bundled executable path and a successful MCP handshake. On Windows, check that the path is inside the installed extension and ends in `bin\cgc-windows.exe`.
- Run **CGC: Run Indexing Wizard**, select **Index only**, then use **CGC: Show Call Graph** on a function with a known caller. Reload and confirm the graph is accessible again.
- Record the platform, VS Code version, extension version, engine tag and smoke test result. Remove private paths and credentials from evidence.

## Release

- The release owner reviews the evidence for every advertised platform, confirms the previous installable VSIX is available for rollback and approves publication of the tested artifact.
- Publish through the authorized publisher account. Verify the public listing, version and fresh Marketplace installation. Keep the listing URL and the smoke test results in the release record.
