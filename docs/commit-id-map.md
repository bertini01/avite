# Commit ID map (history rewrite before publication)

Before the repository was first published (2026-11-30), its local history was rewritten once, with
the owner's approval, so that no personal information would be published:

- **Sample data:** personal-sounding demo identities and sample conversations in older commits
  (test fixtures, example scripts, an example prompt and early docs) were replaced with the
  fictional ones already used by the latest version: Sam, Jordan and Robin, and a neutral work
  message.
- **Author email:** the commit author email was replaced with the owner's GitHub no-reply address.

Code behaviour did not change. The rewritten latest commit differs from the original only in one
changelog line and one documentation table row, which quoted the removed sample text. All 693
tests pass on it.

Every commit ID changed. Notes written before publication, for example in `evaluation/` and some
`scripts/`, cite the **old** IDs. This table maps them (newest first):

| Old ID | New ID | Date | Commit |
|---|---|---|---|
| `4b2840e` | `5ea615e` | 2026-11-30 | Release polish: fictional demo identities and current product wording |
| `9e8b249` | `70c60e7` | 2026-11-30 | R4: portfolio presentation and release documentation |
| `27becbd` | `7203410` | 2026-11-30 | R3: reliability pass over 10 failure scenarios |
| `2b0d7e0` | `6f80ff8` | 2026-11-30 | R2 record: correct installer test count (26) and close the R1 pending note |
| `78313b9` | `b5130a4` | 2026-11-30 | R1: real-model validation through the window completed |
| `fb5898a` | `5c22db3` | 2026-11-29 | R2: setup and launch for Windows (no administrator rights) |
| `3331526` | `b4903a3` | 2026-11-29 | R1: desktop window over the unchanged core (real-model check pending) |
| `28144bd` | `c518186` | 2026-11-29 | Gold annotation tool: interactive, validated, human answers stored separately |
| `86d032f` | `7ab63b7` | 2026-11-29 | P3 design revision 3 and blank human gold-extraction templates |
| `e4aa1c8` | `dd6c13c` | 2026-11-29 | Fix passage splitter: no source text silently dropped |
| `13fc1e8` | `3dee480` | 2026-11-28 | P3 design revision 2 after PO decisions; isolation and context measured |
| `17267a4` | `6486bde` | 2026-11-28 | R3: separate human-reviewed label set (empty), in the PO's review order |
| `0809ed2` | `cb7d5c4` | 2026-11-28 | P3 investigation: structured extraction schema, examples, cost, tests |
| `7dc3fea` | `0075e15` | 2026-11-28 | Research output: mark automatic verdicts as unverified |
| `2c50b62` | `829cd45` | 2026-11-28 | R3: C50 order experiment through the production worker path |
| `65329b1` | `4e7b033` | 2026-11-28 | R3 post-validation investigation (no further engine changes) |
| `e72846c` | `7183eac` | 2026-11-28 | R3 P2: reference lists and citation entries are not evidence |
| `fe32fe4` | `be9d30a` | 2026-11-28 | R3 validation on real sources (no engine changes) |
| `9751fe4` | `a4ea9c6` | 2026-11-28 | Research R3: evidence extraction and comparison (local only) |
| `8f04cd4` | `7959c33` | 2026-11-27 | Research R2: intelligent source discovery (keyless) |
| `85cd872` | `3177201` | 2026-11-27 | Research R1: add sources by URL (zero-cost, keyless) |
| `1b2eeca` | `8ea8ea6` | 2026-11-27 | Docs: zero-cost research direction |
| `4965c13` | `96b22d3` | 2026-11-26 | Milestone 3: real-model fixes for message help |
| `2bdf6cd` | `52bea7b` | 2026-11-26 | Milestone 3: contacts and selected-message assistance |
| `5a9e2d5` | `97d3f9f` | 2026-11-26 | Benchmark-driven fixes (60-case eval) + cancel-during-load bug |
| `ae2f14b` | `4a960ad` | 2026-11-26 | Semantic memory: similarity informs, never blocks (calibrated) |
| `db533ca` | `7e31a56` | 2026-11-26 | Milestone 2: two-pass email drafting and semantic memory |
| `aebf4b9` | `fc3913b` | 2026-11-26 | Milestone 2: categorised memory with provenance |
| `448a2f5` | `f50a4cf` | 2026-11-26 | PO decisions: explicit opens run, WhatsApp desktop, visible memory override |
| `fb2e34f` | `9ea1f9f` | 2026-11-26 | Milestone 2: real-model hardening from on-device benchmarks |
| `bba6896` | `a234d0d` | 2026-11-26 | Milestone 2: model benchmark script, evaluation set, documentation |
| `eaca74d` | `d7b4bac` | 2026-11-26 | Milestone 2 (part 1): local model lifecycle and NL interpretation |
| `850c182` | `3de6ded` | 2026-11-26 | Milestone 1: draft editing, approval expiry, audit privacy |
| `0c11458` | `e44b5ff` | 2026-11-26 | Phase 1: Avite Core baseline |
