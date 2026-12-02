# Pre-submission checklist — Build Before Q-Day (Post-Quantum dApp)

Derived from https://build.qorechain.io/prizes (rules as published 29 Nov 2026;
re-check before submitting — "rules may still change").

**Timeline:** submit by **2 Dec 2026, 23:59 UTC** · checks Dec 3–5 · jury Dec 6–15 ·
winners announced **16 Dec** (live demo show) · prizes paid Dec 17–22 in stablecoin.
**Category prizes:** 1st $1,500 · 2nd $750 · 3rd $500 (jury-scored, rubric + 48h change request for finalists).

## 1. Submission checks (fail = disqualified, regardless of quality)

- [ ] Public GitHub repo under MIT/Apache-2.0 — ✅ MIT `LICENSE`, repo public
- [ ] README with build/run info — ✅ (labeled LIVE/RECORDED/SEEDED numbers)
- [ ] **Video ≤ 3 minutes** — script ✅ (`docs/submission-video-script.md`, 2:50 target, v11 vault, updated claims). **Film + upload: OPEN** — no video file in repo yet. Record from the script, upload (YouTube/unlisted), link wherever the submission form asks.
- [ ] Testnet addresses listed — ✅ (`docs/deployments.md` v11 stack, `render.yaml`, README)
- [ ] Registration complete for **every team member**: GitHub + X + QoreX testnet address connected — **VERIFY on build.qorechain.io/me** (cannot be checked from the repo)
- [ ] Kit/template/library credits in README — **ADDED** `## Credits` section (see below); confirm the submission form's credit field matches
- [ ] Built during the event, original work — ✅ git history Nov 2026; remove any leftover reference-project names (done: Meridian/Darwin/Pocket Drop scrubbed, Nov 29)
- [ ] Team size 1–3 for this category — ✅ (solo)
- [ ] **Commit + push before Dec 2** — main is pushed to `origin/main` (1 Dec, README + v11 hardening current). Keep pushing; checks inspect the submitted repo.

## 2. Category main requirements

- [x] `pqcVerify` on sensitive actions — release/refund/carrier/verifier/quote, domain-separated, per-escrow nonces
- [x] QCAI audit — **nine stages**, Stage 9: **72/100 HIGH on live v11** (PDF `docs/audit/stage-9/QoreChain_Audit_Contract_1796130453802.pdf` + mapping in `docs/AUDIT.md`); Stage 8 78/100 MEDIUM on live v10. No new fund-loss path; all 7 findings false-positive/already-fixed/config control.
- [x] Foundry tests — **227 passing**, incl. adversarial + invariant suites; **197 Django tests**
- [x] Scoped EVM window — `integrations/qorechain/window.py` (4000 blocks / 160 txs / 20 QOR cap), relayer/testnet-only
- [x] **Jury Q&A one-liner ready** (finalists get a 48h change request — answer fast): "The window bounds only the testnet relayer gas-payer; browser users sign natively via QoreX `signAndBroadcast` — funds move bank-lane into personal deposit vaults (`bindDeposit` + non-payable twins), and every movement out is `pqcVerify`-gated on-chain with per-escrow nonces."

## 3. Polish judges see first (fix before Dec 2)

- [ ] **Build page profile is stale** — `/p/sweeft` still says "136 tests, Stage 6, MetaMask EVM lane". Sync with `docs/BUILD_PAGE_UPDATE.md` (paste-ready v11 copy). Judge impressions form there before opening the repo.
- [ ] Video closing card: v11 vault `0xE0Cf…cb48c` ✅ in script (v10 `0x7B6e…` retired)
- [x] Demo warm-up (verified 1 Dec: home 200, 145 active listings, 16 escrows indexed; one-click `demo-run` settled live, listing #84 at 0.02125 QOR). Render demo self-seeds on boot (SQLite ephemeral; backfill rebuilds the catalog from chain — open it once before judging windows). `SWEEFT_DEPLOYER_MNEMONIC` confirmed set (live `demo-run` 200). QoreX must be in **Testnet (Diana)** mode (note already in UI)
- [x] `/verify/`, `/drill/`, `/proof/` judge path re-tested end-to-end from a clean browser (Nov 29: verify-500 resolved, drill badge = 223/0; Dec 1: native-lane txs verify with live PQ checks, proof page normalizes pasted hashes, AI-buyer confirm reads REST+RPC)

## 4. Social proof gap vs. Pocket Drop (closes the 1st-place gap)

- [ ] **Public claim pool**: run a small public pool (e.g. 10 × 0.5 QOR) + X call inviting outside testers; list external claims with tx hashes at `/proof/` (Pocket Drop's "/proof/testers" pattern). Sweeft currently has **zero outside users** — seeded, honestly labeled, but judges count it.
- [ ] **People's Choice (Dec 6–15, $500/$300/$200)**: 0 votes today. Team members can't vote for their own project; eligible = mainnet wallet ≥10 QOR, 3 votes each, hidden counts. Announce the vote link (build.qorechain.io/p/sweeft) to your channels before Dec 6.

## 5. Special awards (stacked on top of category prize)

- [x] **Best AI-Native Build ($500)** — `AI_USAGE.md` present and current; AI-native tick Verified on project page. Competitors: Pocket Drop, Clainova (also verified) — keep AI_USAGE.md updated with the Nov 29 workflow if it changes.
- [~] **Q-Day Survivor ($200 ×5)** — drill was Nov 18 (register by Nov 17). Keeper log `docs/proofs/keeper-2026-11-23.md` suggests participation; **verify the drill registration + proof on the project page** — it cannot be fixed retroactively if missed.
- [ ] **Regional (NG/MEA, $200)** — only if no other prize. Confirm the country picked on the project form is set (NG/MEA). If Sweeft wins a category prize, this award passes to the next-eligible project in the region — nothing to do.
- [ ] **Top-Quality ($250 ×7)** — only if no other prize; needs jury score ≥ 70 + all checks passed. Automatic — no action.

## 6. Money details

- Prizes paid in stablecoin Dec 17–22; organiser may ask for payout details after Dec 16. Keep the registered email/current.
- Sanctions/eligibility: standard — nothing to do unless applicable.
