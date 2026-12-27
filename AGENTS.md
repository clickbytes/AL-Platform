# Working on AL Platform

Read README.md and docs/ARCHITECTURE.md before changing integration boundaries. Follow component instructions inside each submodule.

## GitHub Issues

GitHub Issues is the source of truth for work. Find or create the owning issue, assign it and comment when starting, reaching a milestone or encountering a blocker. Include context, scope, files, acceptance criteria and verification. Use platform epics with native sub-issues across repositories for larger goals. Link existing issues instead of duplicating them.

Keep plans, progress and experiment evidence in issues. Document behavior and architecture in Git. Write README files in English. Exclude credentials, private paths, account details and terminal output from public records.

## Delivery

Verify repository identity before commits and authenticated GitHub writes in each repository. Keep the terminal independently buildable. Publish verified component commits before updating the parent gitlink. Review the staged submodule diff and verify a clean recursive clone for pin changes. Push verified changes, check remote SHAs and comment with evidence and outstanding limits before closing issues.

Run tests headlessly. Use an isolated desktop or VM for visible UI scenarios. Keep build output outside checkouts. Never discard local submodule work to align a pin.
