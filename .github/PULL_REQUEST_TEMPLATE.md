<!--
There is no CI on this repo. The suite includes tests that build and run the
Docker image (see the `test` stage in Dockerfile), which needs a Docker-capable
runner this project doesn't have set up -- so tests are run by hand, not
enforced by a bot. Please run them yourself before opening the PR:

    .venv/bin/python -m pytest

If you touched the note editor, also see CONTRIBUTING.md for the WebKit
harness -- editor bugs that only show up in real WebKit are the ones that
have shipped twice.
-->

## What this changes and why

## How it was tested

- [ ] `.venv/bin/python -m pytest` passes
- [ ] (if the note editor changed) the WebKit harness in `tools/webkit/` was run
