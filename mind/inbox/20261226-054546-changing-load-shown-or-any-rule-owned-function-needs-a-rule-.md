---
id: changing-load-shown-or-any-rule-owned-function-needs-a-rule-
title: Changing load_shown or any rule-owned function needs a rule version bump; a new proof rule needs a selector
kind: gotcha
evidence: CODE-CHECKED
created: 2026-12-26
verified: 2026-12-26
---
proof/rules.py owners are pinned per rule in test_detector_version_pin.py. load_shown is owned by resolver_beats_combined. A rule-scoped change: add a Shown flag plus Rule(applies=...), pin it, re-pin the floor hash (X233, 2026-12-26, branch work/de/x87-serve-yearend).
