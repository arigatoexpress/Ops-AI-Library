# Changelog

## 2026-12-14 - Consolidate starter-kit into starter-kits/wrong-day-lates and check starter-kit links

- Removed redundant v1.0 `starter-kit/` folder after migrating its unique worked synthetic walkthrough to `starter-kits/wrong-day-lates/06-synthetic-example.md` and preserving the black-swan checklist + candidate correlation pairs table inside `03-correlation-matrix-framework.md`.
- Fixed broken relative companion links (`../` -> `../../`) inside `starter-kits/wrong-day-lates/README.md` and `05-measurement-plan.md`.
- Upgraded `scripts/check-docs.mjs` to validate relative Markdown links across `README.md`, `MAINTAINER.md`, and `starter-kits/**/*.md` and forbid reintroducing a duplicate `starter-kit/` root directory.

## 2026-10-06 - Exact prompt count in the docs check

- `scripts/check-docs.mjs` requires exactly 49 prompts and required IDs P00, P01, P08, P20, and P44–P48. The success line for those IDs prints only when every required ID is present.
- Owner ruling 2026-10-05 stands: `travis-vscode-repo/` stays. The secret-filename scan still skips only that prefix. Nothing under that folder is deleted.

## 2026-10-05 - CI least privilege and secret-filename scope

- Secret-filename scan skips the `travis-vscode-repo/` path prefix only and still fails on secret-like filenames everywhere else. A self-test in `scripts/check-docs.mjs` proves that with a temporary tree that is not committed.
- CI permissions are `contents: read`. The workflow runs the prompt-index builder and fails if `prompts/prompts.json` or `prompts/explorer.html` drift. Contributors run `node scripts/build-prompt-index.mjs` locally and commit the result.
- The builder keeps the existing `generated` date when the prompt payload is unchanged, so a date-only rewrite does not look like drift.

## 2026-10-01 - v1.1 Starter-kit index sync (post-merge fixes)

- Fixed `scripts/build-prompt-index.mjs` to index `prompts/late-arrival-and-service-recovery.md` so P45–P48 rebuild into `prompts.json` and the Prompt Explorer (the v2.2 catalog rows were previously invisible to the rebuild script)
- Patched `scripts/check-docs.mjs` to require `starter-kits/wrong-day-lates/README.md` and to verify P45–P48 in `prompts.json`
- Bumped starter-kit README to v1.1
- CI on the merged PRs (#6 starter kit, #7 master plan) was green; these fixes close the rebuild gap the CI did not catch because `check-docs.mjs` did not yet require the starter-kit path

## 2026-10-01 - v2.2 Late-arrival & service-recovery baseline

- Added P45–P48 (wrong-day late framing, right-day late framing, service recovery plan draft, late-arrival after-action) in prompts/late-arrival-and-service-recovery.md — modular, synthetic-only, evidence-first
- Added docs/wrong-day-lates-baseline.md: design principles, copy-ready Gemini Enterprise configuration block, mapping to existing prompts (P32, P01, P04), SharePoint integration notes, and suggested next steps for the AI Efficiency Group
- Updated prompts/CATALOG.md to 49 prompts; first-week set now includes P45/P46
- Added docs/weekly-meeting-2026-10-01.md as today's meeting brief
- Preserved all existing prompts, Travis Long concept attributions, governance docs, and SharePoint templates untouched
- No proprietary FedEx data used; no deploys; public repo only holds templates and synthetic standards

## 2026-09-03 - v2.1 Smith Agent and one-shot demo release

- Integrated and attributed Travis Long's Smith Agent baseline: ARR qualification, GPS proof, OODA adaptation, and the Analyst/Planner/Operator/Auditor loop
- Added a source-aware SharePoint contribution register covering checklist, TLH Survey, OTS draft, Preload BI links, ROM integration, and existing concept documents
- Added a Google AI Studio one-shot prompt for a unified synthetic control-tower demo spanning Zero-Click, ACT, EAVA, VRAA, Smith Agent, inspections, TLH, OTS-style reporting, and resource governance
- Added a reproducible synthetic-data standard with provenance, evidence classes, public-reference sources, scale, and invariant tests
- Added the September 3 meeting run-of-show and decision asks
- Removed the accidentally duplicated `travis-vscode-repo/` subtree, including stale live-system scripts and real-looking contact examples; valid concepts remain in the governed portfolio and history remains in Git

## 2026-08-27 - v2.0 Concept portfolio and meeting release

- Integrated and attributed Travis Long's Virtual Ride-Along Agent, Zero-Click Compliance Agent, EAVA, and ACT proposals
- Added a common evidence envelope, action ladder, architecture boundaries, validation gates, and current Google platform terminology
- Replaced root-level Zero-Click scripts with a synthetic, deterministic, Drafts-only prototype and unit tests
- Removed real employee/contact examples from the current tree; public fixtures now use placeholders and `.invalid` addresses
- Rebuilt the README around manager adoption, concept incubation, governance, and clear product/runtime boundaries
- Added the August 27 weekly-meeting brief and Gemini Enterprise interview story, master prompt, and measurement plan
- Kept uploaded facility/KPI source data out of the public repository

## 2026-08-06 — v1.4 SharePoint page template

- **`sharepoint/ops-ai-library-page-template.html`** — ready-to-upload manager page (hero, safe use, 6 starters, Copy buttons)
- Native SharePoint rebuild recipe + Teams Website tab instructions
- README / sharepoint docs point blank sites at the HTML template first

## 2026-08-06 — v1.3 Quality pass

- Prompt Explorer upgrades (sensitivity scan, placeholders, keyboard nav)
- Offline hub, print pack, sample outputs, agent checklist, check-docs

## 2026-08-06 — v1.2 Manager UX pass

- Offline Prompt Explorer + prompts.json + build script
- FAQ, Teams announcement, workshop, data cards

## 2026-08-06 — v1.1 Adoption pass

- Demos, wallet card, catalog, SharePoint paste pack, PA flow specs

## 2026-08-06 — v1.0 Initial

- Prompt library, souls, governance, playbooks
