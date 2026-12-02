# Stage 9 (v11) — Local Audit Findings (Slither 0.11.6, 1 Dec 2026)

> This file holds **both** the local pre-audit (Slither + manual deposit
> review, below) **and** the QCAI Stage 9 dashboard result: **72/100, HIGH,
> 1 Dec 2026** (7 findings, text in `REPORT.txt`). The dashboard run is now
> complete; the PDF export is still to be archived in this directory.

- Bundle: `sweeft-combined.sol` (152,958 bytes, 7 files incl. the new
  `SweeftDepositVault.sol`), generated from HEAD `9478b20`.
- Scope: `contracts/src/` — 7 files, 15 contracts analyzed, 102 detectors,
  **100 results**.
- Tests: Foundry **227/227 passed** at audit time.

## What is new in v11 vs Stage 8

- New contract `SweeftDepositVault` (+ `SweeftDepositVaultFactory`): a
  per-user vault whose native bank balance only its owner (or its trusted
  master `router`) can pull. A front-runner cannot claim another user's
  deposit because the deposit's instance *is* the user's personal address.
- Each master (Vault, Marketplace, DisputeBoard, DAO2) gained a one-shot
  `setDepositFactory`, a `bindDeposit()` pull-then-credit, and non-payable
  twins (`fundFromDeposit`, `purchaseFromDeposit`,
  `purchaseWithQuoteFromDeposit`, `stakeFromDeposit`,
  `openDisputeFromDeposit`, `appealFromDeposit`, `proposeFromDeposit`,
  `castVoteFromDeposit`). The twins delegate to the same internal logic the
  payable paths use; they hold no new value-transfer primitive of their own.

## Deposit-vault findings (manual review, D-series)

| ID | Severity | Location | Finding | Verdict |
|---|---|---|---|---|
| D-1 | HIGH? → **Low** | `SweeftDepositVault.sol:60` `checkpointBaseline()` | Unguarded baseline reset — anyone can call | **No fund impact.** `_lastSeenBalance` is never read for access control or accounting; `pullTo` always forwards the *full* balance. Hygiene only. Fix in v12: gate to owner/router. No behavior change on live v11. |
| D-2 | MEDIUM → **Low** | `SweeftDepositVault.sol:49` `pullTo` | State write (`_lastSeenBalance`) after external call — Slither `reentrancy-eth`/`reentrancy-events` | **Benign, same class as Stage 7.** Loaded `pulled = balance` *before* the call, so a re-entered `pullTo` sees balance 0 and pulls 0 (masters additionally revert on 0 credit). The post-call write is a tracker, not a gate. Fix in v12: `CEI` + `nonReentrant` for defense in depth. |
| D-3 | LOW | `SweeftDepositVault.sol:49` zero-value pull | `pullTo` allows a 0-value pull | **Gated at masters.** All four `bindDeposit()` implementations revert on `credited == 0`. Direct zero-pull wastes gas only. Fix in v12: revert on 0 in `pullTo` itself. |
| D-4 | LOW | `SweeftDepositVault.sol:35` ctor | No zero-check on `_owner`/`_router` (Slither `missing-zero-check` ×3 incl. factory `masterVault`) | **By construction.** Only the factory constructs vaults, and the factory is deployed once with a nonzero master. A zero-owner vault created directly would only ever be pullable by its router. Fix in v12: zero-checks. |
| D-5 | INFO | `SweeftDepositVault.sol:2` | `pragma solidity 0.8.24` exact vs `^0.8.24` elsewhere | Consistency only. Fix in v12. |

No fund-loss path found in the deposit surface: the vault can only release
its own balance, only to a caller-chosen destination, only while
`msg.sender == owner || msg.sender == router`; attribution is by address
identity, and every master re-checks the displayed credit against the pulled
amount before booking it.

## Slither summary (100 results)

| Detector | Count | Verdict |
|---|---|---|
| `timestamp` | 29 | By design (deadline/expiry comparisons only; no timestamp randomness). Carried from all prior stages. |
| `low-level-calls` | 13 | **+1 vs v10: `SweeftDepositVault.pullTo`.** All sites are checked-`ok` pulls/pays with credit fallbacks; the new one requires `ok` and reverts otherwise. |
| `reentrancy-events` | 12 | Event emission after state writes in existing paths; carried. |
| `reentrancy-benign` | 9 | Carried from v10 (pull/credit patterns, CEI applied at gates). |
| `divide-before-multiply` | 6 | Accepted rounding (see Stage 7); dust < voters wei per dispute. |
| `events-maths` / `events-access` | 7 | Info; carried. |
| `unused-return` | 5 | `algorithmId` ignored for buyer/carrier keys, enforced for verifiers (Stage 7 verdict); `pqcVerify` rejects non-ML-DSA-87 itself. |
| `missing-zero-check` | 5 | **+3 new from `SweeftDepositVault` (D-4 above).** Rest carried. |
| `shadowing-local` | 4 | Info; carried. |
| `cyclomatic-complexity` | 3 | **+1 new: `purchaseWithQuoteFromDeposit` (14).** Same structure as the audited `purchaseWithQuote`; thin twin, not new logic. |
| `arbitrary-send-eth` | 2 | Same 2 by-design sites as Stage 7 (board `_send`, DAO `_payTreasury`); vault settlement remains credits-only with zero external calls. |
| `reentrancy-eth` / `reentrancy-no-eth` | 2 | Existing `SweeftDAO2.execute` CEI false positive + new `pullTo` D-2. |
| `pragma` / `assembly` / `unused-state` | 3 | Same carried items (exact-pragma `SweeftDepositVault`, `SweeftDAO` inline asm, `CHOICE_ABSTAIN` in deprecated DAO). |

**Deltas vs Stage 8 attributable to v11 code:** D-1…D-5, +1 low-level-call
site, +3 missing-zero-checks, +1 cyclomatic-complexity twin — all
Low/Info, none a fund-loss path. Everything else is carried from Stages
1–8 dispositions in `docs/AUDIT.md`.

## Regression coverage

- Deposit twins: Foundry `SweeftDepositVault` / `*FromDeposit` suites
  included in the 227 passing tests (native E2E `tools/e2e_vertical_v11.py`
  covers the live vertical incl. `bindDeposit` → `purchaseFromDeposit`).
- Credits-only / no-reentrancy: `SweeftVault` settlement suites +
  `SweeftVault.invariant.t.sol` (unchanged from Stage 8).
- DAO execute CEI + allowlist: `SweeftDAO2.t.sol`, `SweeftGovernance.t.sol`.

## QCAI Stage 9 mapping (72/100, HIGH, 1 Dec 2026; report in `REPORT.txt`)

Same template family as Stages 7–8. Score 78 → 72; the new `setDepositFactory`
is folded into the pre-existing access-control flag, which is also why the
risk label reads HIGH (Stage 8's same class read MEDIUM). No fund-loss path
was found; the deposit surface drew no new flag class.

| ID | Severity | Location | Finding | Verdict |
|---|---|---|---|---|
| Q9-1 | HIGH | `SweeftVault.sol:release()` / `_settleRelease` | Potential reentrancy in funds release path | **False positive (Q7-3/Q8-4 same class).** `release`/`refundAfterDeadline` are `nonReentrant`; `escrowNonce`/`released`/`status` are written **before** `_settleRelease`, which is credits-only (`_creditFees`/`_credit` — zero external calls). The only money-out call is `withdrawCredits` (CEI zero-before-call + checked `ok`). |
| Q9-2 | HIGH | `SweeftVault.sol:setDisputeBoard/setMarketplace/setDepositFactory` | Missing access control on critical functions | **False positive (Q8-1 same class, now +1 setter).** All three are `onlyDeployer` one-shot wirings with zero-check + `AlreadyWired` (`SweeftVault.sol:252-256,307-320`). Vault/board/DAO `setDepositFactory` variants are `onlyDeployer`/`onlyOwner` equally. The known one-shot rewiring limitation (README) is unchanged. |
| Q9-3 | MEDIUM | `SweeftVault.sol:_feeForAmount()` | Potential overflow in fee calculation | **Already fixed (Stage 5, Q8-2).** Explicit `bps ≤ MAX_FEE_BPS` + `amount > max/bps` check (`SweeftVault.sol:743-749`) under Solidity 0.8 checked math; `invariant_feeSplitsAddToFee` pins arithmetic. |
| Q9-4 | MEDIUM | `SweeftVault.sol:withdrawCredits/_requirePqcSignature/_requireCarrierSignature/_requireVerifierSignature` | Unchecked return values | **Already fixed.** `withdrawCredits` checks `(ok,)` and reverts on failure; PQC checks call the precompiles through typed interfaces and revert on `false`/failure — no unchecked low-level return remains in Vault. |
| Q9-5 | MEDIUM | `SweeftVault.sol:attestEvidence/_verifierThreshold` | Potential oracle manipulation | **Acknowledged control (unchanged).** Verifiers are DAO-governed + M-of-N (1 on testnet, configurable); carrier attestations bind `(escrow, carrier, status, nonce, freshness)` and only `DELIVERED` blocks refund. Multi-source validation is the DAO governance layer, not missing plumbing. |
| Q9-6 | LOW | `SweeftDisputeBoard.sol:_drawPanel()` | Unbounded loop | **Already fixed (Q8-5).** Hard-bounded at `MAX_DRAW_ATTEMPTS = 128` (`SweeftDisputeBoard.sol:786-818`); worst case is 128 iterations regardless of pool size. `test_DrawPanel_Bounded`. |
| Q9-7 | LOW | `SweeftVault.sol` | Missing ERC standards | **Not applicable by design** (escrow vault, no token balance). |

**Reading the 78 → 72 drop:** the v11 delta (deposit vault + twins) introduced
no new flag class; the score move is the same one-HIGH template being
re-flagged with the new setter name attached. The pre-audit D-1…D-5 items
remain Low/Info hygiene for v12 — the QCAI run did not promote any of them,
which corroborates the manual triage.
