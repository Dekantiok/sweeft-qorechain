# Sweeft

<p align="center">
  <a href="https://build.qorechain.io/p/sweeft"><img src="https://build.qorechain.io/badge/sweeft.svg" alt="Built on QoreChain"></a>
</p>

<p align="center">
  <a href="#check-our-claims"><img src="https://github.com/Dekantiok/sweeft-qorechain/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="#licence"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a href="#check-our-claims"><img src="https://img.shields.io/badge/Tests-227%20Foundry%20+%20213%20Django-green" alt="Tests: 227 Foundry + 213 Django"></a>
  <a href="#check-our-claims"><img src="https://img.shields.io/badge/reverify-223%20passed,%200%20failed-blue" alt="Reverify: 223 checks, 0 failed"></a>
  <a href="#status-live-v11-on-diana"><img src="https://img.shields.io/badge/QCAI%20audit-78%2F100%20MEDIUM-orange" alt="QCAI audit: 78/100 MEDIUM"></a>
  <a href="#qorechain-testnet-diana"><img src="https://img.shields.io/badge/Network-QoreChain%20Diana%20testnet%20--%20EVM%209800-lightgrey" alt="Network: QoreChain Diana testnet, EVM 9800"></a>
</p>

**Securing the whole deal on QoreChain: where you buy/sell, how you pay/get paid, and how items are received/sent — with post-quantum proof at every leg.**

Sweeft is built for a problem ordinary marketplaces don't solve: they show you what to buy, but you work out payment and shipping on trust. Sweeft secures all three legs of the trade:

- **Where you buy/sell.** On-chain listings with pinned prices, post-quantum login, and AI agents that negotiate price (the seller signs the agreed price as an ML-DSA-87 quote) — the venue itself is verifiable.
- **How you pay / get paid.** Escrow is only the enforcement rail: funds lock in the Vault and every movement out needs the buyer's ML-DSA-87 signature (`pqcVerify`). A stolen classical key moves nothing.
- **How items are received/sent.** The carrier signs a tracking payload the Vault verifies on-chain, and DAO-approved verifiers add a second evidence layer. Only real proof of delivery blocks a refund.

> Built for **Build Before Q-Day** (QoreChain Developer Fest) — Post-Quantum dApp category.
> Testnet only (QoreChain Diana, EVM chain ID `9800`, Cosmos chain `qorechain-diana`). Test tokens have no value.

## Status: live v11 on Diana

- **Live on Diana: v11** — deployed 30 November 2026 (`docs/deployments.md`). **Split-fund native lane**: personal deposit vaults + `bindDeposit` + non-payable twins (`stakeFromDeposit`, `purchaseFromDeposit`, `fundFromDeposit`, `proposeFromDeposit`, `castVoteFromDeposit`) so judges can test every feature with their own wallet. Seller AI reps with floor/target auto-accept negotiate discounts verified by ML-DSA-87 quote signatures on-chain (`purchaseWithQuote`). Live proof: full native vertical (create → buy → attest → confirm → PQ release → **Completed**, script `tools/e2e_vertical_v11.py`) and live demo settlement listing #2 at **0.05 QOR**, tx `0xb1ddf102d2bc65061ecfb231ce5fa3e1a023608c0c7b05c0b302a28a3aa6345b` (v10 era, still listed as proof).
- **Superseded: v10/v9/v8/v7/v6/v5** — previous live stacks (v10: seller-agent quotes; still settleable there). Full per-version addresses and E2E evidence: `docs/deployments.md`.
- **Audit scope:** Stage 3 (78/100) v5; Stage 4 (72/100) v6; Stage 5 (72/100) patched v6; Stage 6 (72/100) v8; Stage 7 (78/100, HIGH) v9; **Stage 8 (78/100, MEDIUM) live v10**, audited 28 Nov 2026 (`docs/audit/stage-8/`, mapped in `docs/AUDIT.md`). **v11 is unaudited** — QCAI Stage 9 follows the live native E2E.
- **Demo data:** the marketplace below is **seeded multi-actor testnet activity** (`tools/seed_marketplace_100.py`), not organic commerce. The app says so on the marketplace page ("Seeded demo — multi-actor testnet activity").
- **December 2026 hardening (live):** escrows created *inside* deposit-funded purchases are indexed (the indexer synthesizes `EscrowCreated`/`EscrowFunded` from `getEscrow`, with a reconcile pass plus on-demand repair on each escrow page); escrow **release submits directly from the buyer's wallet** over the native lane (no server relayer needed); `/verify/` and `/proof/tx/` decode **native-lane (Cosmos) transactions** and re-run the PQ checks; the AI buyer only offers **chain-active** listings and reports outcomes via popup toasts; the AI-buyer confirm reads through REST with consensus-RPC fallback and survives malformed endpoint config; white-button contrast and the frosted nav were fixed and the stylesheet rebuilt.

## Try it in 60 seconds

Open these on any running instance (localhost `:8001`, or the Render demo from [`render.yaml`](render.yaml)):

| # | Open | What you should see |
|---|---|---|
| 1 | `/proof/tx/0x84faffae2324ba1ec62718a5ea5a35d1010398f039dfbf4266ac49bd06e45139/` | **SEEDED release** (escrow #1, block 10916420): the bare contract-lane transaction plus the replay warning — direct-lane transactions carry no ML-DSA-87 layer; safety comes from the in-contract `pqcVerify` check. The Cosmos lane invokes the same contracts. |
| 2 | `/proof/escrow/1/` | Live contract state for escrow #1 (**Completed**): buyer/seller, amount, delivered/receipt/attested flags, PQ nonce, and the created/released transaction links. Everything on the page is read live from chain. |
| 3 | `/verify/` — paste the same hash, or any bare native-lane hash | Public PQ verification form (EVM and native Cosmos lanes). Regression-tested with decoded events (`tests/test_verify_page.py::VerifyPageTests::test_verify_page_renders_decoded_events`; native lane in `tests/test_verify_native.py`). |
| 4 | `/drill/` | Independent attack drill: 3 attack classes (wrong ML-DSA-87 key, tampered amount, non-carrier attestation) and their on-chain refusals (status 0), keeper log 2026-11-23. Try to replay the released signature yourself — the page explains why it fails. |

> [!NOTE]
> Every number in this README carries a label. **LIVE** is read from Diana (RPC / chain state) when you check it. **RECORDED** comes from a file in this repo, written by a named script on the date shown. **SEEDED** means team test wallets created it (`tools/seed_marketplace_100.py`); it is never counted as external users. Pictures are **ILLUSTRATION** — they show the UI, they are not data.

## Every number, labeled

| Figure | Value | Label | How to check |
|---|---|---|---|
| Marketplace listings | **160** total: 141 active, 19 sold | **SEEDED** | `GET /api/v1/listings/` (`count`: 160) on any instance; seeded catalog + native-lane listings (#107–160 via one-click demo + AI-buyer batches, team wallets). Verified 30 Nov 2026 against the local DB. |
| Escrows | **21**: 10 completed, 5 funded, 4 release_eligible, 2 disputed | **SEEDED** | `GET /api/v1/escrows/` (`count`: 21); same seeder. The v11 staging stack runs its own lanes; judge demo settlements appear here after the next seed. |
| Disputes | **2** (both `resolved`) | **SEEDED** | `GET /api/v1/disputes/`; one dispute comes from the seeder, the other from the recorded E2E run (`docs/deployments.md`). |
| DAO proposals | **2** (1 executed) | **SEEDED** + **RECORDED** | `GET /api/v1/proposals/`; the executed one ("Migrate verifier governance to DAO v2") has its execution tx in `docs/deployments.md`. |
| Platform fee | **2%** (`feeBps = 200`), split 70% treasury / 30% dispute pool | **LIVE** | `cast call $SWEEFT_VAULT_ADDRESS "feeBps()(uint256)" --rpc-url diana` → `200`. Verified 29 Nov 2026. |
| Verifier threshold | **M-of-N = 1** on testnet | **LIVE** | `cast call $SWEEFT_ORACLE_REGISTRY_ADDRESS "threshold()(uint256)" --rpc-url diana` → `1`. |
| On-chain verifier | `0x9E9745aABd5706291C0D4CA2FD2022B832a875c8`, `isVerifier = true`, `keyVersion = 1` (ML-DSA-87) | **LIVE** | `cast call` against the v11 staging registry `0x126dF3BB0bC256A0Fc5B9dD9c5b77d0152E16760` (commands in [Check our claims](#check-our-claims)). |
| Demo Carrier | `0xd2908Fd85fc5D5141AD2Bdd3913394245236Ec41`, `isCarrier = true` | **LIVE** | `cast call $SWEEFT_VAULT_ADDRESS "isCarrier(address)(bool)" $SWEEFT_CARRIER_ADDRESS --rpc-url diana` → `true`. |
| QCAI audit (v10) | **78/100, MEDIUM** (Stage 8, 28 Nov 2026) | **RECORDED** | `docs/audit/stage-8/QoreChain_Audit_Contract_1795867840392.pdf`; mapping in `docs/AUDIT.md`. Older stages: 78/100 (v5), 72/100 (v6–v8), 78/100 HIGH (v9) — score history in `docs/AUDIT.md`. **v11 is unaudited** (Stage 9 pending). |
| Test suite | **227 Foundry + 213 Django**, all passing | **RECORDED** | `cd contracts && forge test` → `227 tests passed, 0 failed`; `.venv/bin/python manage.py test tests/` → `Ran 213 tests … OK`. Both run 1 Dec 2026. |
| Re-verification | **223 passed, 0 failed** | **RECORDED** | `.venv/bin/python tools/reverify.py` (29 Nov 2026), breakdown: 14 release_tx + 21 create_tx + 21 fund_tx + 0 refund_tx + 106 listing created_tx (104 EVM + 2 native-lane via Cosmos REST) + 56 docs hashes + 5 contract bytecode. Exit code 0. Current live/demo proofs include the native v11 vertical (see claims). |
| Seller quote settlement | **0.05 vs 0.06 QOR** (listing #2, v10 era) | **RECORDED** | `docs/deployments.md` v10 section; tx `0xb1ddf102…` — see [Check our claims](#check-our-claims). |
| Landing-page totals | "87 listings live · 10 escrows settled · 10.5143 QOR released on Diana" | **SEEDED** (projection) | Rendered live from the same seeded DB (`apps/marketplace/views.py`: active listings + completed escrows); totals follow the DB, treat as demo figures, not chain totals. |

What is deliberately **not** in this table: external user counts (there are none — all activity is seeded), TVL, coverage percentages (`forge coverage` cannot compile this stack — the vault's via-IR stack depth fails the coverage build, so no coverage percentage is claimed; test count + invariant coverage are the evidence).

## Screens

All screenshots are of the local app (Django dev server on `127.0.0.1:8001`), taken 29 Nov 2026 with Playwright from an anonymous browser (no wallet connected). The script lives at `/tmp/opencode/sweeft-screens.mjs` on the dev machine; rerun it against any instance to reproduce. Screenshot captions quote the hero copy of the current template — if the hero changed, re-capture before trusting the compare. Shots predate the December UI fixes (white-button contrast, frosted nav, buyer toasts, "Receipt (tx proof)" link).

| | |
|---|---|
| ![Landing page, desktop 1280×800](docs/readme/screens/landing-desktop.png) | ![Landing page, phone 390×844](docs/readme/screens/landing-phone.png) |
| **Landing.** "The whole deal, secured on-chain." The three-legs grid (venue, payment, delivery), plus the seeded totals (labeled above). | **Landing on a phone.** Same page at 390×844. |
| ![Marketplace, desktop](docs/readme/screens/marketplace-desktop.png) | ![Marketplace, phone](docs/readme/screens/marketplace-phone.png) |
| **Marketplace.** Seeded catalog (Desk Organiser Oak #103, Smart Plug #100, …) with the on-page "Seeded demo" banner. | **Marketplace on a phone.** |
| ![Verify page](docs/readme/screens/verify-page.png) | ![Proof page for a seeded release hash](docs/readme/screens/proof-tx.png) |
| **Verify.** The seeded release hash (`0x84fa…`) pasted in: the result block and live PQ checks render (buyer ML-DSA-87, carrier/verifier signatures, registration, settlement) — the `/verify/` 500 fixed 29 Nov 2026 is visible passing here. | **Proof of a seeded release** (escrow #1 release `0x84fa…`): contract-level facts, the honest "no ML-DSA-87 layer on direct-lane txs" label, and the replay warning. |
| ![Escrow proof](docs/readme/screens/proof-escrow.png) | ![Attack drill](docs/readme/screens/drill.png) |
| **Escrow proof #1.** Completed escrow: live contract state, attested flags, PQ nonce 1, created/released tx links. | **Attack drill.** Three own-force attack classes, all refused (status 0); keeper log 2026-11-23. |

## End-to-end workflow (v11, live on Diana)

One deal, three secured legs — venue, payment, delivery — plus a backstop when it breaks:

1. **Venue (where).** AI searches listings and negotiates against the seller floor; the seller's agent (`SellerAgentMandate` — floor/target/strategy, auto-accept) counters inside a band without leaking the floor, and the seller signs a discounted ML-DSA-87 quote (`sweeft-quote-v1`, per-(listing,buyer) nonce, expiry, price ≤ asking). The buyer sets an AI budget (per-tx + daily cap) and optionally enables **Autopilot** — the AI can only draft or, with Autopilot opted in, submit a pre-signed release inside the budget. The wallet still signs (no signature, no movement).
2. **Payment + delivery (how you pay/get paid; how items move).** **Buyer** funds the escrow; the seller ships. A **carrier** signs a domain-separated `sweeft-carrier-v2` delivery attestation and a **verifier** signs `sweeft-verifier-v1` evidence — both ML-DSA-87, verified on-chain against chain-registered keys (`pqcKeyStatus` → `pqcVerify`).
3. **Backstop (when it breaks).** **Disputes** draw a random staked panel from a committed future-block seed; either party can appeal to a larger 5-resolver panel.
4. **Settlement** is PQ-authorized: the buyer's ML-DSA-87 release signature is checked by `pqcVerify`; funds are credited (2% fee, 70% treasury / 30% dispute pool) and withdrawn via `withdrawCredits`. The buyer submits `release()` directly from their wallet over the native lane — no server relayer in the path.

Verify any transaction live at `/proof/tx/<hash>/` (no mocks). Attack reproduction: `tools/qday_attack_demo.py` (5 LIVE Diana eth_call attacks + 1 local Django mandate test; Foundry local sims in `contracts/test/SweeftQDayAttacks.t.sol`).

## Architecture

**Django coordinates the application. Smart contracts enforce the deal's rules — venue, payment, delivery. QoreChain provides the blockchain infrastructure.** AI assists and can act as a delegated buyer under a bounded mandate — Django enforces per-transaction and rolling daily caps in code, and the contract PQ gates are the hard cap. The agent never holds the authority to move funds outside that mandate.

```
Browser / QoreX            Django (modular monolith)           QoreChain Diana
──────────────────              ─────────────────────────           ───────────────
Marketplace UI    ────────▶  apps/marketplace (indexer view)
Escrow detail     ────────▶  apps/escrow   (lifecycle mirror)
Oracle dashboard  ────────▶  apps/oracle   (evidence + attest)
AI assistant      ────────▶  apps/ai       (draft/execute w/ mandate)
                             integrations/qorechain ──────────▶ SweeftMarketplace.sol
                                                                SweeftVault.sol
                                                                SweeftOracleRegistry.sol
                                                                SweeftDAO2.sol
```

- **On-chain source of truth**: listings, prices, purchase state, escrow state, fulfilment attestations, verifier registry, DAO proposals.
- **Off-chain**: listing metadata (hash-anchored on-chain), evidence documents, search index, notifications, AI conversations.

## Components

Components by leg: **venue** (Sweeft Market, Sweeft AI), **payment** (Sweeft Vault), **delivery** (Sweeft Oracle, Logistics), **backstop** (Dispute Board, Sweeft DAO, Sweeft Cred).

| Component | Purpose | Status |
|---|---|---|
| **Sweeft Market** | On-chain listings + Django discovery/search | v5: listings pin price + metadata hash at purchase; seller fees re-checked on price updates; v10: `purchaseWithQuote` settles against a seller-signed ML-DSA-87 quote; v11 adds native split-fund (`bindDeposit` + `purchaseFromDeposit`) so judges fund via their own wallet |
| **Sweeft Vault** | Escrow with PQ-gated release, 2% fee on release, carrier attestation | v5: deadline bounds, per-escrow nonce, fee/treasury snapshots, M-of-N verifier threshold, pull-payment fallback; v11 adds `fundFromDeposit` for native funding |
| **Sweeft Oracle** | Fulfilment evidence + verifier attestations | DAO-governed verifiers with a configurable M-of-N threshold |
| **Sweeft Cred** | Reputation from verified outcomes only | scoring live from indexed completions |
| **Sweeft AI** | Natural-language commerce, mandate-capped autonomous buying (Meta Model API) | chat wired; mandate enforced in code (per-tx + daily); Autopilot proven on testnet; seller-agent negotiation (floor/target auto-accept) verified on-chain; buyer picker serves chain-active listings only, with popup-toast outcomes |
| **Sweeft DAO** | Proposal registry; governs verifiers, fees and dispute parameters | v6 live: stake-weighted votes (QOR escrowed per vote, locked until final), bounded voting periods, (target,selector) allowlist, stake quorum (0.03 QOR, 0.05 critical for self-governance), 2-day timelock, proposer bond, guardian veto during the timelock, cancel/expire; owns registry/vault/board; v11 adds deposit-funded `proposeFromDeposit` / `castVoteFromDeposit` |
| **Dispute Board** | Staked resolver panels | v6 live: random panel drawn from the staked pool (20 QOR + 100% of escrow), non-voter slashing, raiser bond, fixed resolver fee from the bond for either outcome, real appeal to a 5-resolver panel (3-of-5) that can overturn and slash the first panel, proof-based permissionless expiry; v11 adds `bindDeposit` + `stakeFromDeposit` / `openDisputeFromDeposit` / `appealFromDeposit` so all funding works natively |
| **Logistics** | Verified physical delivery (carrier ML-DSA signatures on-chain) + digital goods | carrier attestation bound to (escrow, carrier, status, nonce); DELIVERED-only fulfilment; Demo Carrier is simulated |
| **Native lane (v11, the only browser path)** | Hybrid-signed `MsgCrossVMCall` execution (Cosmos lane invokes the same contracts). v11 split-fund: payable native calls are disabled by the chain ("cannot transfer funds") so user money moves over the **native bank lane** into per-user deposit vaults, then binds into master ledgers — all non-payable wallet calls | `integrations/qorechain/native_relayer.py`, per-user deposit vaults (`SweeftDepositVault.sol`); every browser action runs natively via `SweeftWallet.sendNativeBySpec` / `sendNativeBankSend` (`signAndBroadcast`); the indexer synthesizes projections from native calls (`sync_native` command), including escrows created inside deposit-funded purchases |

## Deployment: v11 (live) — contracts and role addresses

**Network:** QoreChain Diana (Cosmos chain `qorechain-diana`, EVM chain ID `9800`). **Explorer:** https://explore.qore.network (pick **Testnet** in the header). Note: the explorer only indexes the **Cosmos lane** (`/tx/<hash>` fails for `0x…` EVM hashes with `encoding/hex: invalid byte 'x'`). For EVM transactions, verify via `/proof/tx/<hash>/` or `/verify/?tx=<hash>` on this instance (both decode the EVM receipt), or any EVM JSON-RPC `eth_getTransactionReceipt` call.

| Role | Address | Notes |
|---|---|---|
| Deployer | `0xcaF82Bd8EBd87634eFb610aE63a7bCf1CE3ac87D` | deploy key holder for all versions |
| SweeftOracleRegistry (v11) | `0x126dF3BB0bC256A0Fc5B9dD9c5b77d0152E16760` | owner = deployer (DAO handover pending) |
| SweeftVault (v11) | `0xE0Cf8Ec42Fa21d69487DB41447cd7812660cb48c` | PQ-gated escrow + `fundFromDeposit` |
| SweeftMarketplace (v11) | `0xcCc3AE105000A47Ba5fdf874b7F4aAf99DB8eE49` | seller-signed quotes + `purchaseFromDeposit` |
| SweeftDisputeBoard (v11) | `0x9Ccc3218df9cbe24063F30e4f46Ec9778BB47772` | `bindDeposit` + stake/bond from deposits |
| SweeftDAO2 (v11) | `0xE1821AC3AdEf96eF75B7C9d047b8D641838981B4` | `proposeFromDeposit` + `castVoteFromDeposit` (DAO handover pending) |
| DepositVaultFactory (vault) | `0xAC76D0d922b12338187f0EaC456d20017fe0037d` | per-user native funding vaults (vault) |
| DepositVaultFactory (board) | `0x01C100887585E519552eeC405952D1fc8a656336` | per-user native funding vaults (board) |
| DepositVaultFactory (marketplace) | `0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c` | per-user native funding vaults (marketplace) |
| On-chain verifier | `0x9E9745aABd5706291C0D4CA2FD2022B832a875c8` | keyVersion 1 (ML-DSA-87) |
| Demo Carrier (`LOG-DEMO-001`) | `0xd2908Fd85fc5D5141AD2Bdd3913394245236Ec41` | `isCarrier = true` |
| Treasury | deployer (vault `treasury()` = deployer) | set at deploy (`DeployStack.s.sol`) |

History (v10 → v5) with full per-version addresses, wiring checks and E2E tables: [`docs/deployments.md`](docs/deployments.md). The v11 stack below supersedes v10 as the live demo stack; v10 contracts stay deployed and settleable. Seeded test-wallet roles (sellers / buyers / resolvers, mnemonic indices) are listed in `tools/seed_marketplace_100.py` — seeded, never presented as users.

## Check our claims

| Claim | Transaction / evidence | How to rerun |
|---|---|---|
| Discounted quote settlement (v10): listing #2 settled at 0.05 vs 0.06 asking via seller-signed ML-DSA-87 quote | `0xb1ddf102d2bc65061ecfb231ce5fa3e1a023608c0c7b05c0b302a28a3aa6345b` | `/proof/tx/0xb1dd…/` on any instance; `docs/deployments.md` v10 section |
| Live demo settlements (Render + local, Nov 30): listing #81 at 0.059238 QOR, listing #27 at 0.119107 QOR, both seller-ML-DSA-87 quote signatures re-verified by `/verify/` | `0x9d49e2b2a47fff345660caaebd9ac1d959cfe46b419e41cd8323dc252255fc54` (Render), `0xa74ee87627f558578b1577308e7fa212398d00bb1f62fc23d1142db43b442420` (local) | `/verify/?tx=…` shows kind `purchase_with_quote` with `seller_ml_dsa_quote_signature: True` |
| Native-lane purchase verification (Dec 1): a `purchaseFromDeposit` Cosmos tx decodes to kind, listing and sold-state with live PQ checks | `35d72ddbb83ac223a83c68c11f63c9f2423ac3623b89a43e6218246286e2dd39` (bare native hash) | `/verify/?tx=35d72ddb…` shows lane `native`, kind `purchase_from_deposit`, `listing_sold_on_chain: True` |
| v9 PQ-gated releases (escrows #0/#1, seller credited 0.098 QOR, Completed) | `0xd24afb1680f59de25bc22a0385bbd32d98f57d5838be35863f7e7dd6149118a8`, `0x0320db17d37d8f446e2d4a9ecc47c7fb885a011b8e42b2732ed95d2ec38f3617` | `/proof/tx/0xd24a…/`; `tools/e2e_marketplace.py` against v9 vault `0x21b8…862ce` |
| Wrong-key / tampered-amount releases refused (status 0) | `0xafde26a0345a35f26a9d231b289682a0069ead63465efd900f22b04394956361`, `0x10e2fb73ea43e311bb7ed67391a2a5bb7fbee7a6380788ac0c9e695526a16825` | `tools/e2e_attack.py`; Foundry sims in `contracts/test/SweeftQDayAttacks.t.sol` |
| Non-carrier carrier attestation refused (status 0) | `0x531f3ba7561f669e0480f7124cebbe5a41425a998282e48d4618eb8cd92d0a66` | `/drill/` (explorer link); keeper log `docs/proofs/keeper-2026-11-23.md` |
| Fee 2% / threshold 1 / verifier & carrier registration (v11) | — (chain reads) | `cast call $SWEEFT_VAULT_ADDRESS "feeBps()(uint256)" --rpc-url diana` → `200`; registry `threshold()` → `1`; `isVerifier($VERIFIER)` → `true`; `isCarrier($CARRIER)` → `true` |
| Every recorded hash still valid | — | `.venv/bin/python tools/reverify.py` → **223 passed, 0 failed** (29 Nov 2026). It calls `verify_transaction()` (`apps/blockchain/services/verify.py`) for every escrow/listing hash in the DB plus docs hashes (native-lane listings are checked via Cosmos REST). |
| Tests | — | `cd contracts && forge test` (227 pass); `.venv/bin/python manage.py test tests/` (213 pass) |

## Trust model

- Only the buyer can fund their escrow; only stored roles may act.
- Release requires the buyer's ML-DSA-87 signature over a message binding chain ID, contract, recipient, amount and a per-escrow nonce — verified on-chain by `pqcVerify`.
- A leaked classical (secp256k1) key alone cannot move escrowed funds: contract-lane transactions are labeled `classical`, and authorization lives in the contract's PQ check.
- **Escrow terms are frozen at funding**: the platform fee and treasury are snapshotted into the escrow at creation, so a later DAO change cannot alter an in-flight deal. Duplicate deposits and releases are rejected.
- **Bounded delivery windows**: creation rejects deadlines outside `[1 day, 90 days]`, so a buyer cannot set a past deadline to refund instantly.
- **Carrier attestation is bound** to `(carrier, escrow, tracking, status, nonce, freshness)` and only `DELIVERED` counts as fulfilment; any other status leaves the buyer's refund path open.
- **M-of-N verifier threshold**: one verifier can never, alone, mark an escrow attested and block the buyer's refund.
- **Pull-with-fallback payouts**: if a recipient rejects a transfer, the funds are credited for later withdrawal instead of bricking settlement; money paths are reentrancy-guarded.
- **Governance is hard to capture**: DAO proposals need an allowlisted `(target, selector)`, a 3-day minimum voting period, quorum, a 2-day timelock and a proposer bond; the DAO owns the registry, vault and board. In v6, votes are stake-weighted (QOR escrowed with the vote and locked until the proposal is final), self-governance calls need a higher stake quorum, and a guardian may veto during the timelock.
- **Disputes cost something**: resolvers stake proportionally to the escrow, non-voters are slashed, raisers post a bond, and expiry resolves by a deterministic rule rather than owner discretion. In v6 the panel is drawn randomly from the staked pool, resolvers are paid a fixed fee from the bond for either outcome, and either party can appeal the first decision to a larger panel (a successful appeal slashes the first panel).
- The AI agent acts only within an owner-granted mandate: Django enforces per-transaction and rolling daily caps **in code** (and refuses to spend with no active mandate), while the on-chain spending rule is the hard cap. The agent cannot release escrow, attest as an oracle, or vote in the DAO.
- AI output is never treated as authorization; the contract independently enforces its rules. Retrieved listing text is treated as untrusted data.

See `docs/AUDIT.md` for the finding-by-finding mapping (including the external review response and the v6 hardening notes) and `contracts/test/` for the regression suites (227 Foundry + 213 Django tests at the time of writing).

## Design decision: split-fund vaults (v11)

Escrow is the **payment rail**, not the product — the product is securing the whole deal (venue, payment, delivery). v11 refactors every payable touchpoint onto the split-fund pattern (personal deposit vault → `bindDeposit` → non-payable twin) so users need no EVM-window lane at all:

- **Payment rail:** user funds move over the *native bank lane* into a per-user deposit vault (their alone, un-claimable by others), then bind into master ledgers for every subsequent action.
- **Old single-call payable paths** stay on-chain for EVM-window users; the native paths are what the UI now uses.

The older decision (v10 era) was to keep the **EVM-funded vault** instead of a relayer-custody vault, because the relayer becomes liveness-critical. That design held while users could not fund natively; it is superseded by v11:

- Escrow funding is the broadest step — any wallet can deposit; what needs to be post-quantum is every fund *movement out* (release, refund, sale, attestation), and all of those are `pqcVerify`-gated on-chain
- The vault, not a server, holds escrowed funds — so "only the chain decides" stays true
- Escrowing into EVM contracts is the standard pattern for browser-accessible vaults, and keeps us fully inside the Post-Quantum dApp rules

The cost is one manual step: funding in-relayer/pre-funded ready accounts at submission time. All user wallet actions are native (`signAndBroadcast`, no EVM windows anywhere in the UI).

## Known issues

- **AI mandate boundary (what enforces what).** The buyer mandate (per-tx + rolling daily caps) is enforced **in Django code** before the agent may act (`apps/ai/services/tools.py::tool_check_mandate`, `apps/ai/models.py::Mandate`); there is no mandate check on-chain for the browser path — every browser action is signed by the user's wallet via QoreX native, so the wallet is the final gate. The on-chain hard caps are the contract PQ gates themselves: release/refund require the buyer's ML-DSA-87 signature (`pqcVerify`), so the agent alone can never move escrowed funds. The QoreChain authenticator spending window (`integrations/qorechain/window.py`, 4000 blocks / 160 txs / 20 QOR) is a scoped cap for the **testnet relayer path only** — browser users never use windows. "The on-chain spending rule is the hard cap" in older docs means these contract gates, not a per-user on-chain mandate.
- **AI demo mode without `MODEL_API_KEY`.** The assistant falls back to a deterministic stub (`apps/ai/services/orchestrator.py::_stub_response`) that really searches listings; the UI labels itself "Demo mode" vs "Model connected" (`templates/components/ai_chat.html`). No silent degradation.
- **Native lane (v11, the only browser path).** `integrations/qorechain/native_relayer.py` sends contract calls as hybrid-signed `MsgCrossVMCall` (the Cosmos lane invokes the same contracts). Payable-native calls are rejected by the chain (`the evm lane cannot transfer funds`), so v11 splits every payable flow through **personal deposit vaults**: the wallet native-pays its vault (`MsgSend`), binds into the master ledger, then spends via non-payable twins (`purchaseFromDeposit`, `stakeFromDeposit`, `fundFromDeposit`, …). Every browser action (create listing, purchase, create escrow, deliver/confirm/withdraw, open dispute, stake/unstake/withdraw, vote, claim, DAO withdraw-vote-stake) runs through the native signer (`SweeftWallet.sendNativeBySpec` / `sendNativeBankSend`, `signAndBroadcast`). The indexer synthesizes projections from native calls via the `sync_native` command (`apps/blockchain/services/native_sync.py`).
- **Seller quote sign-off needs the seller's wallet.** `purchaseWithQuote` requires a seller ML-DSA-87 quote over `sweeft-quote-v1|…|price=…|nonce=…|expiry=…`, which the seller must produce with their QoreX key (Django `/api/ai/seller-mandate/{set,status,quote/,quote/sign/}` prepares it; the agent proposes, the wallet signs). No wallet, no discounted settlement.
- **Contracts are immutable.** `SweeftVault.setDisputeBoard` / `setMarketplace` are one-shot and callable only by the deployer — after deployment the DAO cannot rewire those two addresses. They are wired once at deploy time in `DeployV6.s.sol` / `DeployStack.s.sol`. Any fix ships as a new version (v5→v11 history is the pattern).
- **Seeded demo, not organic.** All 160 listings, 21 escrows, 2 disputes and reputation are team-wallet activity from `tools/seed_marketplace_100.py` (v10-era EVM history) plus the v11 native inventory batches (team wallets). There are no external users to report, and seeded duplicates exist (e.g. listings #102/#103 "Desk Organiser Oak"). The landing-page totals come from this projection.
- Dispute panel randomness uses `block.prevrandao` (testnet-grade; a validator can bias it). A commit-reveal or VRF source is future work.
- The Demo Carrier is simulated; real carriers sign with their own keys (`docs/AUDIT.md` B-10).
- `forge coverage` cannot compile this stack (via-IR stack depth), so no coverage percentage is claimed.

## QoreChain testnet (Diana)

| | |
|---|---|
| Chain ID | `qorechain-diana` (EVM `9800`) |
| REST | `https://api-testnet.qore.host` |
| RPC | `https://rpc-testnet.qore.host` |
| EVM RPC | `https://evm-testnet.qore.host` |
| Explorer | `https://explore.qore.network` |
| Faucet | `https://dashboard.qorechain.io/faucet` |

PQC precompiles (testnet): `pqcVerify` at `0x…0a01`, `pqcKeyStatus` at `0x…0a02`.

## Quick start (development)

```bash
# 1. Environment
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in values

# 2. Database
createdb sweeft        # or use docker compose

# 3. Django
python manage.py migrate
python manage.py runserver
```

> The dev server (`--noreload`) caches templates — restart it after template edits, otherwise pages serve stale HTML.

### Contracts (Foundry)

```bash
cd contracts
forge build
forge test
```

## Public API (v1)

Read-only JSON for every component — no auth, rate-limited (5s per IP per endpoint), indexed data only (chain reads are cached):

```bash
curl /api/v1/                       # component + contract index
curl /api/v1/listings/?status=active
curl /api/v1/listings/0/
curl /api/v1/escrows/?seller=0x…&state=funded
curl /api/v1/escrows/3/              # includes live state + proof link
curl /api/v1/disputes/?state=final
curl /api/v1/proposals/
curl /api/v1/board/                  # live pool, windows, stake minimums
curl /api/v1/verifiers/              # verifiers with attested evidence
```

Units are explicit per field (`uqor` native, `wei` contract execution). Writes stay in the wallet UI via QoreX native. Full contract addresses are in the index response.

## Wallets — QoreX native only

Sweeft has one wallet path: **QoreX native**. The Cosmos lane invokes the
same contracts (`MsgCrossVMCall` + `signAndBroadcast`); no EVM windows
required.

| Capability | QoreX (native lane) |
|---|---|
| Post-quantum login (ML-DSA-87 challenge, verified against the key registered on chain) | ✅ |
| **Escrow release signature** (`signArbitrary` → `pqcVerify` on-chain) | ✅ |
| Buy / list / create escrow / raise disputes / vote / claim / stake / DAO (native `signAndBroadcast`) | ✅ (the only browser submission path) |
| Register PQ keys | ✅ (also via the QoreChain Dashboard) |

The post-quantum-critical steps are deliberately QoreX-only: only the wallet holds the ML-DSA-87 key, so the release authorization cannot be produced anywhere else. All browser actions use QoreX native signing; no other wallet is offered in the UI.

QoreX must be set to **Testnet (Diana)** for signing: mobile app → Settings → "Use testnet (developers)". QoreX never switches networks on a request's behalf.

## Fest verification

| Feature | Where it lives |
|---|---|
| QoreChain SDK + PQC kits | `requirements.txt` (`qorechain-sdk`, `qorechain-pqc`, `qorechain-qoresign`), used in `integrations/qorechain/` |
| Solidity PQC key status | `SweeftVault.sol:686,759`, `SweeftOracleRegistry.sol:114,133` call `pqcKeyStatus` (0x…0a02) |
| Solidity PQC signature check | `SweeftVault.sol` `_requirePqcSignature` calls `pqcVerify` (0x…0a01) on every release/refund |
| Smart accounts + spending rules | Relayer authorization windows, testnet-only (`integrations/qorechain/window.py`, 4000 blocks / 160 txs / 20 QOR cap) plus AI mandate caps (`apps/ai/`, per-tx + rolling daily, enforced in code). Browser users never use windows — the Cosmos lane invokes the same contracts |
| Hybrid ML-DSA-87 transactions | Relayer submits hybrid-signed `MsgCrossVMCall` (`apps/blockchain/services/relayer.py`) |
| MCP server | `packages/mcp/` (read-only Sweeft tools for agents) |
| QoreSign | `qorechain-qoresign`, `verify_message` in `apps/participants/wallet.py:106` |

## Integration paths for other builders

Beyond the REST API, Sweeft's components ship as reusable packages (see `packages/README.md`): Foundry contracts (`packages/contracts/`, import `SweeftVault`/`SweeftDisputeBoard`/… directly), a Python client (`packages/python/`, API reads + PQ message builders + mandate checks), and an MCP server (`packages/mcp/`, the AI tools exposed read-only to agents).

## Hosted demo (Render)

The repo ships a `render.yaml` (native Python env, WhiteNoise static, v11 contract addresses pre-filled). The demo runs on **SQLite** (ephemeral, so it rebuilds on every boot) and self-seeds from chain in the **background** (.Render fails deploys that hold no port open for ~2.5 min, so the seed never blocks the port check): the EVM backfill (`seed_from_chain --from-block 11028500`, the v11 deployment block) rebuilds the catalog from chain logs over the following ~10–20 min — the marketplace fills in progressively. `manage.py sync_native` picks up native-lane calls afterwards.

1. On Render: **New → Blueprint** (or Web Service) from this repo — it reads `render.yaml`.
2. Set the `sync: false` vars: `DJANGO_ALLOWED_HOSTS` (your `*.onrender.com` host), `DJANGO_CSRF_TRUSTED_ORIGINS` (`https://…`), `MODEL_API_KEY` (Meta Model API key for the AI assistant), and `SWEEFT_DEPLOYER_MNEMONIC` — the **testnet** team mnemonic. It powers the one-click AI-negotiation demo (team-run demo wallets only; browser users never need it). Without it the demo button returns `SWEEFT_DEPLOYER_MNEMONIC missing`. Never put a mainnet key here.
3. Deploy. `collectstatic` runs at build; `migrate` + chain seed run at start. Boot seeding backfills the full catalog from chain (read-only EVM logs, then one native pass), so the marketplace is never empty after a redeploy.

Verified locally: production settings (sqlite + gunicorn) serve pages, `/static/` (WhiteNoise) and `/api/v1/` with the CSP nonce header, and a fresh sqlite DB seeds 7 listings + 4 escrows from the v11 deployment block.

## Repository map

| Path | What it is |
|---|---|
| `apps/marketplace/`, `apps/escrow/`, `apps/oracle/`, `apps/governance/` | Django shop, escrow mirror, oracle UI, DAO/dispute UI |
| `apps/ai/` | Assistant, buyer mandate, seller-agent quotes (`SellerAgentMandate`) |
| `apps/api/` | Read-only public API (`/api/v1/…`) |
| `apps/blockchain/` | Chain reads, `verify_transaction()`, proof/verify pages, relayer |
| `apps/commerce/`, `apps/participants/`, `apps/reputation/`, `apps/logistics/`, `apps/notifications/` | Order model, wallets (QoreX + mobile), Cred scoring, carrier portal, alerts |
| `integrations/qorechain/` | SDK/PQC client, native relayer, key helpers |
| `contracts/src/` | `SweeftVault`, `SweeftMarketplace`, `SweeftOracleRegistry`, `SweeftDisputeBoard`, `SweeftDAO2` (+ legacy `SweeftDAO`) |
| `contracts/test/` | 227 Foundry tests incl. `SweeftQDayAttacks.t.sol`, invariant suite |
| `contracts/script/` | `DeployStack.s.sol`, `Handover.s.sol`, `DeployV6.s.sol` (v5–v8) |
| `tools/` | `reverify.py` (223 checks), `qday_attack_demo.py`, `e2e_*.py`, `seed_marketplace_100.py`, `qor_account.py` |
| `tests/` | 213 Django tests |
| `packages/` | Reusable contracts, Python client, MCP server |
| `docs/deployments.md` | Per-version contracts, roles, E2E evidence |
| `docs/AUDIT.md`, `docs/audit/stage-1…8/` | Audit mappings + QCAI PDFs |
| `docs/proofs/` | `tx-inventory.md`, keeper attack log |
| `docs/readme/screens/` | README screenshots (this page's images) |
| `templates/`, `static/` | Django templates, Tailwind CSS, listing metadata |
| `render.yaml`, `manage.py`, `requirements.txt` | Hosted demo blueprint, entry point, deps |

## Documentation

- [`docs/AUDIT.md`](docs/AUDIT.md) — QCAI audit (Stages 1–9; Stage 9 72/100 HIGH on v11, 1 Dec 2026) plus the response to the external security review (v5 hardening, finding by finding), adversarial test record, adversary tiers and known limitations
- [`docs/deployments.md`](docs/deployments.md) — testnet deployment record (v5–v11, roles, E2E evidence)
- [`docs/proofs/`](docs/proofs/) — live testnet transaction inventory (v5 + v11 appended 2 Dec) and the keeper attack log (hashes completed 2 Dec)
- [`docs/submission-video-script.md`](docs/submission-video-script.md) — submission video script (silent, caption-only, incl. v11 native vertical Scene 3b); pre-v11 version archived at `docs/archive/submission-video-script-2026-12-01-pre-v11.md`
- [`AI_USAGE.md`](AI_USAGE.md) — how AI was used during development
- [`docs/BUILD_PAGE_UPDATE.md`](docs/BUILD_PAGE_UPDATE.md) — canonical paste-ready profile for build.qorechain.io (Stage 9 current)
- [`docs/archive/`](docs/archive/README.md) — superseded pre-submission checklist + pre-Stage-9 profile (kept for history; do not paste from here)

## Credits

Sweeft is an original build for Build Before Q-Day. Libraries, kits and reference patterns used:

- QoreChain official kits/SDKs: `qorechain-sdk`, `qorechain-pqc`, `qorechain-qoresign` (PQC + hybrid-signature helpers), QoreX wallet integration
- Contract development: Foundry / forge-std; the Vault follows the QoreChain `QDayVault` reference pattern (see `AI_USAGE.md`)
- Backend: Django, PostgreSQL/SQLite, gunicorn + WhiteNoise, `web3.py`, `cosmpy`
- AI: Meta Model API (OpenAI-SDK-compatible client) for the commerce assistant
- Audits: QCAI automated reports (Stages 1–9, see `docs/AUDIT.md`; Stage 9 72/100 HIGH on v11)

## Licence

MIT — see [LICENSE](LICENSE).
