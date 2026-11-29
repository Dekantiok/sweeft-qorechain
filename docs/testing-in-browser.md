# Test Sweeft in the browser (Diana testnet)

Everything runs on **QoreChain Diana** (Cosmos chain `qorechain-diana`).
You need the **QoreX** browser wallet and one of the demo accounts.
The Cosmos lane invokes the same contracts; no EVM windows required.

## 1. Start the app

```bash
cd /root/projects/sweeft-qorechain
sudo service postgresql start        # if not running
.venv/bin/python manage.py runserver 127.0.0.1:8001
```

Open **http://127.0.0.1:8001** — the nav shows a **Connect wallet** button.

## 2. Get a wallet account

The demo accounts are derived from the testnet mnemonic in `.env`
(`SWEEFT_DEPLOYER_MNEMONIC`). **Testnet only — never reuse this phrase
anywhere else.**

| Index | Role | QoreChain address |
|---|---|---|
| 0 | buyer / deployer | `qor1…` (same account as `0xcaF82Bd8EBd87634eFb610aE63a7bCf1CE3ac87D`) |
| 1 | seller | `qor1…` (same account as `0x8508BF11b1C2D225c1727F4C7b75B5e3d3C84cB0`) |
| 2 | oracle verifier | `0x9E9745aABd5706291C0D4CA2FD2022B832a875c8` |
| 3–5 | dispute resolvers | `0xe075…cA54`, `0x3726…677e`, `0xB0BD…9646` |

Import the mnemonic into **QoreX** (create/restore wallet in the extension).
The `qor1…` and `0x…` forms are the same account; Sweeft shows **qor1…**
throughout.

Check which account you need per action:

- **Buying** — buyer (index 0)
- **Listing** and **marking delivered** — seller (index 1)
- **Raising a dispute** — buyer or seller of that escrow
- **Joining/voting on the board** — any staked resolver (already staked)

## 3. Connect — QoreX native only

**Connect is QoreX-native-only** in the shipped UI: the Connect button runs the
QoreX ML-DSA-87 login immediately (no wallet picker). Connected addresses are
shown in **qor1…** form throughout Sweeft.

**QoreX native signs everything.** Every on-chain action calls
`SweeftWallet.sendNativeBySpec`, which prepares a server-side
`MsgCrossVMCall` and hands it to `window.qorex.native.signAndBroadcast`.
The Cosmos lane invokes the same contracts; no EVM windows required.
`sendNativeBySpec` otherwise throws a clear error
("QoreX native wallet not detected"). **QoreX signs logins, releases, and
all transactions; that is the only way money moves.**

### QoreX says the network does not match

QoreX only signs for the network it is **set to**, and it never switches
itself. In the Chrome extension too: **Settings → tap the version number
7 times** to enter developer mode, then the testnet (Diana) button appears.
On the mobile app: **Settings → "Use testnet (developers)"**.

## 4. No EVM windows in user flows

Browser users never open authorization windows. Every page submits through
the native lane (`MsgCrossVMCall` + `signAndBroadcast`), which needs only
QOR for gas. Scoped authorization windows remain only as a testnet-only
relayer/tooling fallback (see `tools/qor_account.py`); they are not part
of any user journey.

Balance low? Transfer QOR from the buyer account (or the faucet, once per 24h
at https://dashboard.qorechain.io/faucet).

## 5. What to try

1. **Marketplace** — open `/marketplace/`, press *Refresh from chain*, open a
   listing, **Buy with escrow** (buyer’s wallet, price goes into the Vault).
2. **Release** — on `/escrow/<id>/` press **Sign release in QoreX**. This one
   is signed with the **ML-DSA-87 post-quantum key**, so it requires the QoreX
   wallet (`signArbitrary`). Without QoreX you can still run the scripted
   release: `.venv/bin/python tools/e2e_django_relay.py`
3. **Disputes** — on a funded escrow press **Raise dispute** (buyer or seller
   wallet). Then open `/disputes/`, and with a staked resolver wallet
   **Join board** → **Vote** → **Claim resolver reward**.
4. **Governance** — `/governance/` shows executed proposals; the registry,
   vault and dispute board are owned by DAO v2.
5. **Dashboard** — `/dashboard/` shows everything projected from chain events;
   *Refresh from chain* pulls the latest blocks.

## 6. Native submissions (the only path — every page uses this)

Every on-chain action (create listing, purchase, create escrow, deliver /
confirm / withdraw, raise dispute, stake / unstake / withdraw, vote, claim,
DAO withdraw) goes through the native lane:

```js
const hash = await SweeftWallet.sendNativeBySpec(
  marketplaceAddress, "purchase", [listingId, deadline, maxPrice, hashBytes32],
  { contract: "SweeftMarketplace", valueQor: "1.5", memo: "buy" }
);
```

`bytes32` values (`metadataHash`, …) are passed as `"0x…"` 64-hex strings;
the prepare endpoint (`_coerce_args` in `apps/participants/wallet.py`)
already coerces them to 32-byte values and ABI-encodes. Native
`sendNativeBySpec` is the only submission path; no template calls any
contract-lane helper.

`sendNativeBySpec(to, fn, args, opts)` POSTs to
`POST /api/wallet/native/prepare/` (`{to_evm, fn_name, contract_name, args,
value_qor?, memo?}`), which:

1. requires a connected session wallet (401 otherwise) and builds the
   `MsgCrossVMCall` with `sender` = the session wallet's qor address —
   never a client-supplied address;
2. ABI-encodes `fn(*args)` from the bundled ABIs in
   `integrations/qorechain/abi/` (address, uint256/uint64/uint8, bool,
   bytes32/bytes4/bytes, string);
3. simulates gas server-side (`auto_fee` over a throwaway probe signed by
   the server's deployer account — the chain refuses unsigned simulation).

The response `{chain_id, messages: [{typeUrl, value}], memo, gasLimit}`
is passed straight to `window.qorex.native.signAndBroadcast`, which signs
with the wallet's ML-DSA-87 key and broadcasts. If server-side simulation
fails, `gas_limit` falls back to 1,000,000 and `gas_estimated: false` is set.

## Troubleshooting

| Symptom | Fix |
|---|---|
| “QoreX native wallet not detected” | Install/enable QoreX and reload — native signing is the only submission path |
| Transactions land but pages look stale | Press *Refresh from chain* — the indexer runs ~8 blocks behind the tip |
| Faucet says wait | Once per 24h per address; transfer QOR from the buyer account instead |
