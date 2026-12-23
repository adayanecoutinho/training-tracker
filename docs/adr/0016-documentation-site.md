---
description: "A documentation site with Starlight on GitHub Pages, built from an explicit list of five Markdown files in this repository; operation notes and Portuguese documents stay out."
---

# 0016. A documentation site with Starlight on GitHub Pages

Status: accepted, 2026-12-23. Follows [ADR 025 of personal-brain](https://github.com/adayanecoutinho/personal-brain/blob/main/docs/adr/025-documentation-site.md), which compares the options and is not repeated here.

## Context

The README was the product page, the reference and the manual at the same time. The two related projects, personal-brain and mcp-gateway, already have a site built from their own Markdown files, and the three are read together.

Two things are different here. Part of `docs/` is in Portuguese, for the people and agents who work on the code. And the `deploy-*.md` files are operation notes that name suppliers.

## Decision

1. **Same model:** Starlight in `site/`, built and published by one workflow, with the Markdown files of this repository as the only copy of the text.
2. **The pages are an explicit list:** Overview (`docs/overview.md`), Demo (`docs/demo.md`), Architecture (`ARCHITECTURE.md`), Key decisions (`docs/decisions.md`) and Quality (`docs/quality.md`). The workflow fails if the build has any other page.
3. **Everything else stays on GitHub.** The `deploy-*.md` files and the documents in Portuguese are not on the list. The ADRs are not either. A link to one of them opens GitHub.
4. **Fictional data only** in text, diagrams, images and outputs.
5. **Every number names its source.** `scripts/check_overview_numbers.py` runs in the site workflow and fails when the Overview and Quality pages disagree.
6. **The four pages in `docs/` keep the `description` front matter** of this repository, and the site uses it. They are exempt from the limit of 60 lines, because each one is a page to read from start to end.

## Alternatives considered

- **Publish all of `docs/`.** Rejected: it mixes languages and puts operation notes next to the product pages.
- **One site for the three projects.** Rejected: each text would live away from its code.

## Consequences

- The repository gains a Node toolchain, used only by `site/`. The container image does not change.
- The site code is a copy, so a fix has to be repeated in the other two projects.
- The number check keeps two pages equal. It does not prove them: they are updated by hand from a CI run.
- Publishing needs GitHub Pages turned on once by the owner. Until then, the publishing job fails on `main`.
- Leaving the site means deleting `site/`, its workflow and the script.
