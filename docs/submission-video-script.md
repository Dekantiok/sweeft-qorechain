# Sweeft submission video script — silent, caption-only (3 minutes max)

Format. Playwright screen-recorded, **no audio**. Every scene carries a burned-in
caption bar (bottom, large type) + a scene label (top-left). One take per scene,
stitched in order. Total runtime: **2:50**. Resolution 1280×800. Real testnet
data only. Captions are written to be read cold (judges may watch muted).

Recorder setup: `recordVideo` context (1280×800), anonymous browser (no wallet),
`waitUntil: 'domcontentloaded'`, 700ms settle between actions. Caption banner
injected via `page.evaluate` before each scene (fixed, bottom, 72px, white on
black/85). Scene label top-left, small caps.

## Scene 1 — Opening (0:00–0:15, 15s)

Action. `goto(BASE + '/')`; wait for "The whole deal, secured on-chain.";
scroll hero top → vault stats line, hold 3s on the seeded totals line (160 listings / 21 escrows).
Caption: "Sweeft secures the whole deal — where you buy/sell, how you pay/get paid,
and how items are received/sent. Post-quantum proof at every leg."
Label: "01 · THE DEAL"

## Scene 2 — Problem + lifecycle (0:15–0:40, 25s)

Action. `goto(BASE + '/#ai-assistant')` no — scroll to `#story` section;
let the 4 steps auto-advance; pause 3s on step 4 ("Seller gets 0.098 of 0.1 QOR"
after the 2% fee).
Caption: "Ordinary marketplaces leave payment and shipping to trust.
Sweeft makes the chain decide: escrow enforces payment, signed attestations
prove delivery, the buyer's ML-DSA-87 signature authorizes release."
Label: "02 · ONE TRADE, EVERY LEG PROVEN"

## Scene 3 — Where you buy/sell (0:40–1:05, 25s)

Action. `goto(BASE + '/marketplace/')`; click listing **#105 MacBook Pro 14**;
on detail, scroll to the quote/buy area; show the seller-signed quote proof link.
Then `goto(BASE + '/proof/tx/0xb1ddf102d2bc65061ecfb231ce5fa3e1a023608c0c7b05c0b302a28a3aa6345b/')`
(the 0.05 vs 0.06 QOR discounted quote settlement).
Caption: "Venue: on-chain listings. The seller's AI negotiates inside a
floor/target mandate; the seller signs the discounted price as an ML-DSA-87
quote — the chain settles it (0.05 vs 0.06 asking, live tx shown)."
Label: "03 · WHERE YOU BUY/SELL"

## Scene 4 — How you pay / get paid (1:05–1:30, 25s)

Action. `goto(BASE + '/proof/escrow/1/')` (Completed, PQ nonce, fee split);
then `goto(BASE + '/verify/?tx=0x84faffae2324ba1ec62718a5ea5a35d1010398f039dfbf4266ac49bd06e45139/')`
(result + PQ checks render live).
Caption: "Payment rail: release and refund need the buyer's ML-DSA-87 signature
verified on-chain (pqcVerify). A stolen classical key moves nothing.
Check any tx yourself at /verify/ — no mocks."
Label: "04 · HOW YOU PAY / GET PAID"

## Scene 5 — How items are received/sent (1:30–1:55, 25s)

Action. `goto(BASE + '/proof/escrow/1/')` back (hold on the attested/delivered
flags); then `goto(BASE + '/drill/')` (3 attack classes, refused status 0).
Caption: "Delivery is proven, not promised. Carrier signs a tracking payload
the Vault verifies on-chain; DAO verifiers add a second layer. Only real
proof blocks a refund. Non-carrier, wrong-key and tampered attacks revert."
Label: "05 · HOW ITEMS MOVE"

## Scene 6 — Mandate-capped AI (1:55–2:20, 25s)

Action. `goto(BASE + '/#ai-assistant')`; scroll to the chat box (label shows
"Model connected" or "Demo mode"); type nothing — hold; then open
`/api/ai/seller-mandate/105/quote/` in a tab (JSON: needs_seller_signature=true).
Caption: "AI negotiates and can buy inside a mandate you create (per-tx +
daily caps, enforced in code before the agent may act). It cannot release
funds, attest, or loosen its own limits — the wallet signs, the contract
decides. Seller quotes likewise need the seller's wallet signature."
Label: "06 · AI INSIDE A MANDATE"

## Scene 7 — When it breaks (2:20–2:45, 25s)

Action. `goto(BASE + '/governance/')` short hold; `goto(BASE + '/security/')`
(scroll the gates table); end with the security-page gates.
Caption: "Backstop: stake-weighted DAO (timelock + guardian veto) owns the
rules; disputes draw a random staked panel with appeal to a larger panel.
No one moves escrowed funds without the buyer's PQ signature."
Label: "07 · BACKSTOP"

## Scene 8 — Closing card (2:45–2:55, 10s)

Action. Replace page content with a plain centered card (no nav): the title,
vault address (EVM only), demo URL. Hold full 10s, no cursor moves.
Caption: "Sweeft — post-quantum commerce on QoreChain.
Live on Diana (EVM 9800). Vault 0xE0Cf…cb48c (v11). Demo:
https://sweeft-qorechain.onrender.com/"
Label: none.

## Master checklist (before upload)

- [ ] Duration ≤ 3:00 (target 2:50); 720p+; captions readable at 480p
- [ ] No wallet link, private key, seed phrase, or token visible anywhere
- [ ] Every hash/address on screen matches live README claims (v11 vault 0xE0Cf…,
      quote 0xb1ddf102…, release 0x84faffa…)
- [ ] YouTube Unlisted (not Public); link placed where the submission form asks
- [ ] Demo reachable on the Render URL (warm it ~2 min before upload — first
      boot self-seeds from chain)
