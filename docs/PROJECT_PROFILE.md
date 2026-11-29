# Sweeft — project profile (for build.qorechain.io)

**Tagline:** Sweeft secures the whole deal — where you buy/sell, how you pay/get paid, and how items are received/sent — with post-quantum proof at every leg.

**Category:** Post-Quantum dApp

**Live demo:** https://sweeft-qorechain.onrender.com — Try the demo → /proof → /verify

## What it does

Sweeft secures the whole deal, not just the money. Ordinary marketplaces tell you what to buy and leave how to pay safely, how to get paid, and how the item reaches you to trust. Sweeft puts post-quantum proof on all three legs: **where you buy/sell** (on-chain listings, PQ login, AI negotiation settled by a seller-signed ML-DSA-87 quote); **how you pay/get paid** (escrow as the enforcement rail — every release/refund needs the buyer's ML-DSA-87 signature verified by `pqcVerify`, fees frozen at funding); **how items are received/sent** (carrier-signed tracking payloads + DAO-verifier evidence, verified on-chain — only real proof of delivery blocks a refund). Disputes go to a staked, randomly drawn resolver panel with real appeal to a 5-resolver panel; governance is a stake-weighted DAO (timelock + guardian veto) that owns vault, registry and board.

## Why it's post-quantum

Every fund-movement authorization — buyer release, refund, carrier attestation, verifier attestation, seller quote, buyer dispute bonds — is an ML-DSA-87 (FIPS 204) signature verified **on-chain** through QoreChain's `pqcVerify` precompile against chain-registered keys (`pqcKeyStatus`, 0x…0a02), with domain-separated messages (`sweeft-release-v1`, `sweeft-carrier-v2`, `sweeft-verifier-v1`, `sweeft-quote-v1`) and per-escrow nonces. A leaked classical (secp256k1) key moves nothing. Browser submissions travel the **native Cosmos lane** (hybrid-signed `MsgCrossVMCall` via QoreX `signAndBroadcast`) — no EVM windows in the user path.

## AI mandate

Buyer budgets (per-tx + daily caps) and seller mandates (floor/target/strategy, auto-accept) are enforced deterministically in code, never by the model. The agent drafts and negotiates; the wallet signs. Prompt-injection posture: tool output is delimited as untrusted data, wallet is server-injected, counters are banded so the floor can't be extracted. Enforcement boundary: the buyer mandate is a Django pre-check (`tool_check_mandate`) — there is no per-user mandate on-chain for the browser path; the on-chain hard gates are the contract PQ signatures (release/refund need the buyer's ML-DSA-87, so the agent alone cannot move escrowed funds), and the authenticator spending window covers the testnet relayer path only. Without `MODEL_API_KEY` the assistant runs in an explicitly labeled demo mode (deterministic stub that really searches listings).

## Evidence

- 106 seeded listings (87 active / 19 sold, physical/digital/services) on v10 marketplace, 21 escrows across all lifecycle states, mixed team wallets
- `tools/reverify.py` re-reads every recorded hash → **223 passed, 0 failed** (14 release + 21 create + 21 fund + 106 listing + 56 docs + 5 bytecode; native-lane listings checked via Cosmos REST)
- Independent attack drill: 5/5 live eth_call refusals (classical-only release, recipient manipulation, carrier replay, verifier replay, cross-chain reuse) + wrongful-key/tampered-amount from `tools/qday_attack_demo.py`
- QCAI audit: **78/100 MEDIUM** on live v10 (Stage 8, 28 Nov 2026), mapped in `docs/AUDIT.md`

## Numbers

- 106 listings (87 active / 19 sold), 21 escrows
- 198 Foundry + 119 Django tests; 223/223 reverify
- Native-lane listing proven live (#105, `E9398EDE…d985D`), quote settlement (#2, 0.05 vs 0.06 asking, `0xb1dd…`)

## Links

- Demo: https://sweeft-qorechain.onrender.com
- Proofs: /proof · /verify · /drill
- Repo: https://github.com/Dekantiok/sweeft-qorechain
