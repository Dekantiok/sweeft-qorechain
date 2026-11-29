# Sweeft — project profile (for build.qorechain.io)

**Tagline:** A post-quantum escrow marketplace on QoreChain. AI agents negotiate price, the seller's key signs the deal, the chain verifies it.

**Category:** Post-Quantum dApp

**Live demo:** https://sweeft-qorechain.onrender.com — Try the demo → /proof → /verify

## What it does

Buyers fund escrow on Diana; carriers and verifiers prove delivery with ML-DSA-87 signatures; the seller's AI representative negotiates price within a floor/target mandate and auto-accepts at target; the seller signs the discounted price as a signed quote (`purchaseWithQuote`); the chain verifies it with `pqcVerify` and settles. Disputes go to a staked, randomly drawn resolver panel (committed future-block seed) with real appeal to a 5-resolver panel. Governance is stake-weighted DAO whose votes are PQ-signed.

## Why it's post-quantum

Every fund-movement authorization — buyer release, refund, carrier attestation, verifier attestation, seller quote, buyer dispute bonds — is an ML-DSA-87 (FIPS 204) signature verified **on-chain** through QoreChain's `pqcVerify` precompile against chain-registered keys (`pqcKeyStatus`, 0x…0a02), with domain-separated messages (`sweeft-release-v1`, `sweeft-carrier-v2`, `sweeft-verifier-v1`, `sweeft-quote-v1`) and per-escrow nonces. A leaked classical (secp256k1) key moves nothing. Browser submissions travel the **native Cosmos lane** (hybrid-signed `MsgCrossVMCall` via QoreX `signAndBroadcast`) — no EVM windows in the user path.

## AI mandate

Buyer budgets (per-tx + daily caps) and seller mandates (floor/target/strategy, auto-accept) are enforced deterministically in code, never by the model. The agent drafts and negotiates; the wallet signs. Prompt-injection posture: tool output is delimited as untrusted data, wallet is server-injected, counters are banded so the floor can't be extracted.

## Evidence

- 100 seeded products (physical/digital/services) on v10 marketplace, 17 escrows across all lifecycle states, mixed team wallets
- 221–793 honest checks: `tools/reverify.py` re-reads every recorded hash → **221 passed, 0 failed**
- Independent attack drill: 5/5 live eth_call refusals (classical-only release, recipient manipulation, carrier replay, verifier replay, cross-chain reuse) + wrongful-key/tampered-amount from `tools/qday_attack_demo.py`
- QCAI audit: **78/100 MEDIUM** on live v10 (Stage 8, 28 Nov 2026), mapped in `docs/AUDIT.md`

## Numbers

- 106 on-chain listings (86 active / 18+ sold), 21 escrows
- 198 Foundry + 106 Django tests; 221/221 reverify
- Native-lane listing proven live (#105, `E9398EDE…d985D`), quote settlement (#2, 0.05 vs 0.06 asking, `0xb1dd…`)

## Links

- Demo: https://sweeft-qorechain.onrender.com
- Proofs: /proof · /verify · /drill
- Repo: https://github.com/Dekantiok/sweeft-qorechain
