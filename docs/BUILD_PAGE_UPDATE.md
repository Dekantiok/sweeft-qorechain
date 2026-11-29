# Build-page update — paste-ready profile for build.qorechain.io/p/sweeft

**Why:** the live build page still shows the old copy ("136 tests, Stage 6, MetaMask EVM lane,
vault 0x820C…"). Judges land there before the repo. Sync the project page with the text below
(About + How it's made + Numbers). The profile is also summarized in `docs/PROJECT_PROFILE.md`.
**Note:** build.qorechain.io has no in-repo sync — update it from the project dashboard/“My space”.

## About (paste)

Sweeft secures the whole deal, not just the money. Ordinary marketplaces tell you what to buy and leave the hard parts — how to pay safely, how to get paid, how the item actually reaches you — to trust, DMs and hope. Sweeft replaces that trust with post-quantum proof at every leg of the trade:

- **Where you buy/sell.** On-chain listings with pinned prices and metadata hashes, QoreX post-quantum login, and AI agents that negotiate price inside a floor/target mandate — the seller signs the agreed price as an ML-DSA-87 quote (`purchaseWithQuote`) before anything moves.
- **How you pay / get paid.** Escrow is only the enforcement rail: the buyer's funds are locked in the Vault, and every movement out — release, refund — needs the buyer's ML-DSA-87 signature verified on-chain by `pqcVerify`. A stolen classical key moves nothing. Fees and treasury are frozen at funding, so later governance can't rewrite an in-flight deal.
- **How items are received/sent.** Delivery is proven, not promised: the carrier signs a canonical tracking payload the Vault verifies on-chain, and DAO-approved verifiers add a second evidence layer. Only real proof of delivery blocks a buyer's refund — no fake "shipped" status can lose the buyer their money.
- **When it breaks.** Either side can raise a dispute to a randomly drawn staked resolver panel (slashing for non-voters), with a real appeal to a larger 5-resolver panel. Governance is a stake-weighted DAO (timelock + guardian veto) that owns the vault, registry and board — so the rules themselves can't be captured.

Every leg is verifiable by anyone: proof pages decode any transaction or escrow into plain English, the API is public and read-only, and wrong-key / tampered-amount attacks revert on testnet with receipts linked. `tools/reverify.py` re-checks every recorded hash: 223 passed, 0 failed.

Live on QoreChain Diana (EVM chain 9800). Vault (v10): `0x7B6ecF4a3038ecd2c0C9a028dE68bcA44081Cdbc` (qor form: `qor10dhv7j3s8rkd9sxf5q5du69u53qgrndum75vu5`). Full contract list in `docs/deployments.md`. Every browser action runs on the native lane (QoreX `signAndBroadcast`, hybrid `MsgCrossVMCall`) — no EVM windows in the user path. All test tokens are valueless.

## How it's made (paste)

Contracts (Solidity, Foundry, 6 contracts, **198 tests passing**, incl. invariant/fuzz/adversarial suites):
- **SweeftVault.** Escrow with PQ-gated release and refund. Per-escrow nonces stop replay. Fee/treasury frozen at creation so later governance cannot move in-flight money. Credits-only settlement (pull payments) — no re-entrancy surface while paying out.
- **SweeftMarketplace.** On-chain listings pin price + metadata hash; `purchaseWithQuote` settles against a seller-signed ML-DSA-87 quote.
- **SweeftOracleRegistry.** DAO-governed verifier allowlist, configurable M-of-N threshold (1 on testnet), keyVersion pinned to ML-DSA-87.
- **SweeftDisputeBoard.** Random staked panels (committed future-block seed), 5-resolver appeals, slashing, proof-based expiry.
- **SweeftDAO2.** Stake-weighted votes (QOR escrowed per vote), allowlisted targets, stake quorum, 2-day timelock, proposer bond, guardian veto. Owns vault/registry/board.

App: Django monolith; chain is the source of truth, DB is a projection. QoreX login = ML-DSA-87 challenge against the registered key. **Every browser action runs natively** (QoreX native `signAndBroadcast`, hybrid-signed `MsgCrossVMCall`) — no MetaMask, no EVM windows in the UI; `sync_native` indexes native calls. AI assistant via the Meta Model API through server-side tools; the model can never supply a wallet or authorize spending; without `MODEL_API_KEY` it runs in an explicitly labeled demo mode.

Quality gates: 119 Django tests (incl. replay-safety, mandate, verify-page regression) + CI (Foundry, Django, Slither/pip-audit). **QCAI audit: 78/100 MEDIUM on live v10 (Stage 8, 28 Nov 2026)** — every finding mapped in `docs/AUDIT.md`; report PDF in-repo. Reusable packages ship with the repo: Foundry contracts, a Python client, and a read-only MCP server.

Stack: Solidity + Foundry, Django, PostgreSQL (SQLite demo), QoreChain Diana (EVM 9800), QoreX native only.

Live data is seeded team-wallet testnet activity (106 listings, 21 escrows across all lifecycle states — the app labels it "Seeded demo"), with native-lane listing #105 (`E9398EDE…d985D`) and the discounted quote settlement #2 (0.05 vs 0.06 QOR, `0xb1ddf102…`) proven on-chain.

## Numbers — already embedded, no separate field

The project page has no stats field (only About + How it's made render). The key
figures are already woven into the copy above: 106 listings / 21 escrows, 198+119 tests,
223/223 reverify, QCAI 78/100, native listing #105, quote settlement #2. If the edit form
offers a short-description/tagline field, use: "Post-quantum commerce on QoreChain — PQ-gated
escrow, on-chain listings, oracle attestations, staked disputes, stake-weighted DAO, and a
mandate-capped AI. Live on Diana (testnet)."

## After pasting
- [ ] Confirm the page no longer mentions MetaMask/136 tests/Stage 6
- [ ] Confirm category = Post-Quantum dApp, AI-native tick on, country set (NG/MEA), testnet address + GitHub + X connected
- [ ] Confirm the demo URL and repo link still resolve
