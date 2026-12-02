# Sweeft submission video script — silent, caption-only (3 minutes max)

**Supersedes:** `docs/archive/submission-video-script-2026-12-01-pre-v11.md` (same scenes, plus the live v11 native vertical added as Scene 3b). Total runtime: **2:50** at 1280×800, no audio, burned-in captions. Playwright screen-recorded, anonymous browser (no wallet), `waitUntil: 'domcontentloaded'`, 700 ms settle. Warm Render ~2 min before capture (ephemeral SQLite self-seeds from chain).

Hashes on screen must match live `docs/deployments.md` (v11) and `README.md` claims — all verified 1–2 Dec 2026.

## Scene 1 — Opening (0:00–0:15, 15s)
`goto(BASE + '/')`; wait for "The whole deal, secured on-chain."; scroll hero → vault stats; hold 3 s on seeded totals (160 listings / 21 escrows).
Caption: "Sweeft secures the whole deal — where you buy/sell, how you pay/get paid, and how items are received/sent. Post-quantum proof at every leg."
Label: "01 · THE DEAL"

## Scene 2 — Problem + lifecycle (0:15–0:40, 25s)
Scroll to `#story`; let the 4 steps auto-advance; pause on step 4 ("Seller gets 0.098 of 0.1 QOR" after the 2% fee).
Caption: "Ordinary marketplaces leave payment and shipping to trust. Sweeft makes the chain decide: escrow enforces payment, signed attestations prove delivery, the buyer's ML-DSA-87 signature authorizes release."
Label: "02 · ONE TRADE, EVERY LEG PROVEN"

## Scene 3 — Where you buy/sell (0:40–1:05, 25s)
`goto(BASE + '/marketplace/')`; click listing **#105 MacBook Pro 14**; scroll to quote/buy area. Then `goto(BASE + '/proof/tx/0xb1ddf102d2bc65061ecfb231ce5fa3e1a023608c0c7b05c0b302a28a3aa6345b/')` — the v10 discounted quote settlement (0.05 vs 0.06 QOR). Keep as the seller-quote proof; it remains the clearest quote record on-chain.
Caption: "Venue: on-chain listings. The seller's AI negotiates inside a floor/target mandate; the seller signs the discounted price as an ML-DSA-87 quote — the chain settles it (0.05 vs 0.06 asking, live tx shown)."
Label: "03 · WHERE YOU BUY/SELL"

## Scene 3b — v11 native vertical (1:05–1:25, 20s) — NEW
`goto(BASE + '/verify/?tx=35d72ddbb83ac223a83c68c11f63c9f2423ac3623b89a43e6218246286e2dd39')` (native-lane `purchaseFromDeposit`, kind + sold-state live). Then show `/proof/tx/0x84fa…` introlabel only if time allows — do not extend past 1:25.
Caption: "v11 split-fund native lane: the buyer's deposit vault binds into the master ledger — every browser action is QoreX `signAndBroadcast` (hybrid `MsgCrossVMCall`), no EVM windows. Native `purchaseFromDeposit` decodes to listing sold on chain."
Label: "03B · V11 NATIVE LANE"

## Scene 4 — How you pay / get paid (1:25–1:50, 25s)
`goto(BASE + '/proof/escrow/1/')` (Completed, PQ nonce, fee split); then `goto(BASE + '/verify/?tx=0x84faffae2324ba1ec62718a5ea5a35d1010398f039dfbf4266ac49bd06e45139/')` (result + PQ checks live).
Caption: "Payment rail: release and refund need the buyer's ML-DSA-87 signature verified on-chain (pqcVerify). A stolen classical key moves nothing. Check any tx yourself at /verify/ — no mocks."
Label: "04 · HOW YOU PAY / GET PAID"

## Scene 5 — How items are received/sent (1:50–2:15, 25s)
`/proof/escrow/1/` attested flags; then `/drill/` (3 attack classes, refused status 0).
Caption: "Delivery is proven, not promised. Carrier signs a tracking payload the Vault verifies on-chain; DAO verifiers add a second layer. Only real proof blocks a refund. Non-carrier, wrong-key and tampered attacks revert."
Label: "05 · HOW ITEMS MOVE"

## Scene 6 — Mandate-capped AI (2:15–2:35, 20s)
`goto(BASE + '/#ai-assistant')`; hold on chat box (Demo mode / Model connected). Open `/api/ai/seller-mandate/105/quote/` in a tab (needs_seller_signature=true). Optional: `/api/wallet/verify/` PQ-login proof tx `F6FEC2DCB424B0CAFE9FFC8263409F3C733245F7905CE94F13367BF86E3A6990` (1 Dec Render run).
Caption: "AI negotiates and can buy inside a mandate you create (per-tx + daily caps, enforced in code before the agent may act). It cannot release funds, attest, or loosen its own limits — the wallet signs, the contract decides."
Label: "06 · AI INSIDE A MANDATE"

## Scene 7 — When it breaks (2:35–2:50, 15s)
`/governance/` short hold; `/security/` scroll to the gates table.
Caption: "Backstop: stake-weighted DAO (timelock + guardian veto) owns the rules; disputes draw a random staked panel with appeal to a larger panel. No one moves escrowed funds without the buyer's PQ signature."
Label: "07 · BACKSTOP"

## Scene 8 — Closing card (2:50–2:58, 8s)
Plain centered card (no nav): title, vault (EVM only), demo URL.
Caption: "Sweeft — post-quantum commerce on QoreChain. Live on Diana (EVM 9800). Vault 0xE0Cf…cb48c (v11). Demo: https://sweeft-qorechain.onrender.com/"
Label: none.

## Master checklist (before upload)
- [ ] Duration ≤ 3:00 (target 2:58); 720p+; captions readable at 480p
- [ ] No wallet link, private key, seed phrase, or token visible anywhere
- [ ] Every hash matches live `docs/deployments.md`: v11 vault `0xE0Cf…cb48c`, v10 quote `0xb1ddf102…`, native `35d72ddd…`, release `0x84faffa…`, login `F6FEC2DC…`
- [ ] YouTube Unlisted (not Public); link in submission form + `docs/deployments.md` + README demo badge
- [ ] Demo reachable on Render URL (warm ~2 min before capture — first boot self-seeds)
