/**
 * Sweeft wallet — session login, QoreX (native only), and transaction helpers.
 *
 * The only wallet path in the browser is QoreX native:
 *  - QoreX native lane:  window.qorex.native  (ML-DSA-87 post-quantum signing)
 * The Cosmos lane invokes the same contracts; no EVM windows required.
 * There is no EVM-provider discovery (no EIP-6963 / window.ethereum) here.
 *
 * Login is a server session: the wallet signs a one-time challenge, the server
 * verifies (QoreX PQ signatures against the key registered on chain) and the
 * page reloads as connected.
 */
(function () {
    "use strict";

    const DIANA = {
        chainId: "qorechain-diana",
        chainName: "QoreChain Diana Testnet",
        nativeCurrency: { name: "QOR", symbol: "QOR", decimals: 6 },
        blockExplorerUrls: ["https://explore.qore.network"],
    };

    const state = { address: null, chainId: null };

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------

    function csrf() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.content : "";
    }

    function qorexNative() {
        return window.qorex && window.qorex.native ? window.qorex.native : null;
    }

    async function jsonPost(url, body) {
        const response = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
            body: JSON.stringify(body || {}),
        });
        const text = await response.text();
        try {
            return text ? JSON.parse(text) : {};
        } catch (e) {
            throw new Error(`${url} → HTTP ${response.status}`);
        }
    }

    function shortAddress(address) {
        return address ? address.slice(0, 6) + "…" + address.slice(-4) : "";
    }

    /** Ask QoreX to run on Testnet — the wallet has no programmatic switch, so
     *  surface precise guidance for the most common mismatch. */
    function qorexNetworkHint(errorMessage) {
        if (/does not match the active network/i.test(errorMessage || "")) {
            return (
                "Your QoreX wallet is on a different network (likely mainnet / Vladi). " +
                "Open the QoreX app, switch the network selector to Testnet (Diana) (extension: Settings → tap version 7 times for developer mode), " +
                "then press Connect again."
            );
        }
        return "";
    }

    // ------------------------------------------------------------------
    // Modal
    // ------------------------------------------------------------------

    function modal() {
        let el = document.getElementById("wallet-modal");
        if (el) return el;
        el = document.createElement("div");
        el.id = "wallet-modal";
        el.style.cssText =
            "position:fixed;inset:0;z-index:100;display:none;align-items:center;justify-content:center;" +
            "background:rgba(2,6,23,0.72);backdrop-filter:blur(4px)";
        el.innerHTML =
            '<div style="width:min(28rem,92vw);background:#0f172a;border:1px solid #1e293b;border-radius:16px;padding:20px">' +
            '<div style="display:flex;justify-content:space-between;align-items:center">' +
            '<div style="font-weight:700;color:#e2e8f0">Connect a wallet</div>' +
            '<button id="wallet-modal-close" style="color:#64748b;font-size:18px;line-height:1">×</button>' +
            "</div>" +
            '<div id="wallet-modal-body" style="margin-top:14px"></div>' +
            '<div id="wallet-modal-status" style="margin-top:12px;font-size:12px;line-height:1.6;color:#94a3b8"></div>' +
            "</div>";
        document.body.appendChild(el);
        el.addEventListener("click", (event) => {
            if (event.target === el) closeModal();
        });
        el.querySelector("#wallet-modal-close").addEventListener("click", closeModal);
        return el;
    }

    function optionButton(id, badge, title, subtitle, enabled) {
        // Rows stay clickable even when a wallet is not detected: clicking
        // re-runs discovery instead of doing nothing.
        return (
            `<button id="${id}" style="width:100%;text-align:left;display:flex;` +
            "gap:12px;align-items:center;border:1px solid #1e293b;border-radius:12px;padding:12px;margin-bottom:10px;" +
            "cursor:pointer;background:#0b1220;" +
            (enabled ? "" : "opacity:0.55;") +
            '">' +
            `<div style="width:36px;height:36px;border-radius:10px;background:#134e4a;color:#5eead4;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:13px">${badge}</div>` +
            `<div style="min-width:0"><div style="color:#e2e8f0;font-weight:600;font-size:14px">${title}</div>` +
            `<div style="color:#64748b;font-size:12px">${subtitle}</div></div>` +
            "</button>"
        );
    }

    async function renderOptions() {
        const body = modal().querySelector("#wallet-modal-body");
        const native = qorexNative();
        const hasNative = !!native;

        const capabilities = (native && native.capabilities) || [];
        // Newer wallet builds announce signAndBroadcast; older builds announce
        // signArbitrary. Accept either — the login attempt decides for real.
        const nativeSigningOk = hasNative && (
            capabilities.includes("signArbitrary") ||
            capabilities.includes("signAndBroadcast") ||
            capabilities.length === 0
        );
        const nativeHint = !hasNative
            ? "not detected — install the QoreX extension, then press this row"
            : !nativeSigningOk
              ? "detected — this build does not announce signing; update QoreX"
              : "ML-DSA-87 post-quantum login and signing";

        // QoreX-only (main path). The only supported connect is the
        // QoreX native ML-DSA-87 login.
        let html = optionButton("wallet-pick-qorex", "Q", "QoreX", nativeHint, hasNative && nativeSigningOk);

        body.innerHTML = html;

        // Wire the QoreX row: click auto-prompts the QoreX connection.
        const qorexRow = document.getElementById("wallet-pick-qorex");
        qorexRow.addEventListener("click", () => {
            if (hasNative && nativeSigningOk) connectQorex();
            else {
                status("Looking for QoreX again…");
                renderOptions().catch(() => {});
            }
        });
    }

    let optionsOpen = false;

    function status(html) {
        const el = modal().querySelector("#wallet-modal-status");
        if (el) el.innerHTML = html || "";
    }

    function openModal() {
        optionsOpen = true;
        modal().style.display = "flex";
        status("");
        renderOptions().catch((err) => status(String(err)));
    }

    function closeModal() {
        optionsOpen = false;
        const el = document.getElementById("wallet-modal");
        if (el) el.style.display = "none";
        // A closed modal means the user is done with the last attempt; do not
        // resurrect its error on the next page load.
        clearConnectNote();
    }

    // ------------------------------------------------------------------
    // Connect flows
    // ------------------------------------------------------------------

    async function waitForQorex(ms = 1500) {
        const start = Date.now();
        while (Date.now() - start < ms) {
            const n = qorexNative();
            if (n && n.isQoreX !== false) return n;
            await new Promise((r) => setTimeout(r, 100));
        }
        return qorexNative();
    }

    // Persist the connect step across a page reload. QoreX used to reload the
    // tab while connecting, which lost every error; now the next page says
    // exactly where the flow stopped instead of silently starting over.
    const CONNECT_KEY = "sweeft-connect-state";

    function noteConnect(step, extra) {
        try {
            const info = Object.assign({ t: Date.now(), step, pending: true }, extra || {});
            sessionStorage.setItem(CONNECT_KEY, JSON.stringify(info));
        } catch (e) {
            /* storage unavailable */
        }
    }

    function clearConnectNote() {
        try {
            sessionStorage.removeItem(CONNECT_KEY);
        } catch (e) {
            /* storage unavailable */
        }
    }

    function escapeHtml(value) {
        return String(value == null ? "" : value).replace(/[&<>"']/g, (c) => ({
            "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
        }[c]));
    }

    function qorexNetworkSteps(errText) {
        return (
            `<span style="color:#fda4af">QoreX cannot use Diana: ${escapeHtml(errText)}</span>` +
            "<br><br><span style='color:#e2e8f0'>Do this now:</span>" +
            "<br>1. Click the QoreX extension icon in Chrome" +
            "<br>2. Open the network selector and choose <b>Testnet (Diana)</b> (Settings → tap version 7 times for developer mode)" +
            "<br>3. If Diana is missing: QoreX → Settings → Networks → enable Testnet" +
            "<br>4. Unlock the wallet, then press Connect again." +
            "<br><br><span style='color:#64748b'>Phone? Use “Scan with phone” above instead — it runs in your phone browser.</span>"
        );
    }

    async function connectQorex() {
        const native = await waitForQorex();
        if (!native) {
            status("QoreX not detected — install the QoreX extension, then press Connect again.");
            return;
        }
        let step = "connect";
        const remember = (s) => {
            step = s;
            noteConnect(s);
        };
        try {
            remember("read account");
            status("Connecting to QoreX…");
            let key;
            try {
                // getKey connects the site first if needed, and QoreX 0.4.5+
                // opens its unlock window from here. A separate enable() is an
                // extra round trip — and used to reload the tab mid-connect.
                key = await native.getKey("qorechain-diana");
            } catch (keyErr) {
                const keyMessage = String((keyErr && keyErr.message) || keyErr);
                if (/wallet is locked/i.test(keyMessage)) {
                    remember("unlock");
                    status("Unlock QoreX to continue…");
                    await native.enable("qorechain-diana");
                    key = await native.getKey("qorechain-diana");
                } else if (/does not match the active network|unsupported chain/i.test(keyMessage)) {
                    status(qorexNetworkSteps(keyMessage));
                    return;
                } else {
                    throw keyErr;
                }
            }
            const bech32Address = key && typeof key.bech32Address === "string" ? key.bech32Address.trim() : "";
            if (!/^qor1[0-9a-z]{20,}$/.test(bech32Address)) {
                throw new Error("QoreX did not return a valid qor1 account");
            }

            remember("challenge");
            status("Preparing your login challenge…");
            const challenge = await fetch(
                `/api/wallet/challenge/?address=${encodeURIComponent(bech32Address)}`,
                { headers: { Accept: "application/json" } }
            ).then((r) => r.json());
            if (challenge.error) throw new Error(challenge.error);

            if (typeof native.signAndBroadcast === "function") {
                // Current QoreX builds only expose signAndBroadcast to dApps.
                // More importantly, signArbitrary keeps using the key the
                // wallet had before a PQ rotation, so a rotated account can
                // never log in through a message signature. A tiny self-send
                // is signed with the active key and checked by the chain, so
                // it proves exactly the key that purchases will use.
                remember("prepare on-chain proof");
                status("Preparing your on-chain login proof…");
                const prepared = await jsonPost("/api/wallet/login-tx/", {});
                if (prepared.error) throw new Error(prepared.error);

                const fee = prepared.fee_hint_uqor
                    ? (Number(prepared.fee_hint_uqor) / 1e6).toFixed(3).replace(/0+$/, "").replace(/\.$/, "")
                    : "";
                remember("approve on-chain proof");
                status(
                    "Approve the 1 uqor self-transfer in QoreX." +
                    "<br><span style='color:#94a3b8'>It returns to your own account; only the network fee" +
                    (fee ? ` (~${fee} QOR)` : "") +
                    " is spent. This proves your current ML-DSA-87 key on-chain.</span>"
                );
                let result;
                try {
                    result = await native.signAndBroadcast({
                        chainId: prepared.chain_id,
                        messages: prepared.messages,
                        memo: prepared.memo || "",
                        gasLimit: prepared.gasLimit,
                    });
                } catch (txErr) {
                    throw new Error(`QoreX signAndBroadcast: ${(txErr && txErr.message) || txErr}`);
                }
                const txHash = extractTxHash(result, "login");

                remember("verify on-chain proof");
                status("Checking the login transaction on-chain…");
                // The tx is already paid for. A chain read that lags for a
                // moment answers 503 retryable; poll instead of asking the
                // user to sign (and pay for) a second transaction.
                let verified = {};
                for (let attempt = 0; attempt < 6; attempt++) {
                    verified = await jsonPost("/api/wallet/verify/", {
                        method: "qorex_tx",
                        address: bech32Address,
                        message: challenge.message,
                        tx_hash: txHash,
                    });
                    if (!verified.error || !verified.retryable) break;
                    await new Promise((r) => setTimeout(r, 2000));
                }
                if (verified.error) throw new Error(verified.error);
            } else {
                // Older builds: message signature. It only verifies while the
                // wallet still signs with the key registered on-chain.
                remember("approve login message");
                status("Approve the login message in QoreX…");
                const signature = await native.signArbitrary("qorechain-diana", bech32Address, challenge.message);
                const pqB64 = signature && signature.pq && signature.pq.signature;
                if (!pqB64) throw new Error("QoreX returned no ML-DSA-87 signature part");

                remember("verify login message");
                status("Verifying against your registered post-quantum key…");
                const result = await jsonPost("/api/wallet/verify/", {
                    method: "qorex",
                    address: bech32Address,
                    message: challenge.message,
                    signature_pq_b64: pqB64,
                    message_signature: JSON.stringify(signature),
                });
                if (result.error) throw new Error(result.error);
            }

            clearConnectNote();
            status("Connected — reloading…");
            window.location.reload();
        } catch (err) {
            const message = String((err && err.message) || err);
            noteConnect(step, { pending: false, error: message });
            const hint = qorexNetworkHint(message);
            const checklist =
                "<br><br><span style='color:#64748b'>Checklist: (1) QoreX extension installed and unlocked " +
                "(2) Network switched to Diana testnet in QoreX (3) ML-DSA-87 key registered + proven " +
                "(4) Approve the popup in QoreX. Phone has no extension? Use “Scan with phone” above.</span>";
            status(
                `<span style="color:#fda4af">QoreX (${escapeHtml(step)}): ${escapeHtml(message)}</span>` +
                    (hint ? `<br><br><span style="color:#e2e8f0">${hint}</span>` : "") + checklist
            );
        }
    }

    async function disconnect() {
        try {
            await jsonPost("/api/wallet/logout/", {});
        } catch (e) {
            /* fall through to reload */
        }
        window.location.reload();
    }

    // ------------------------------------------------------------------
    // Transactions (native lane) — QoreX signAndBroadcast only
    // ------------------------------------------------------------------

function requireNativeSigner() {
    const native = qorexNative();
    if (!native) {
        throw new Error("QoreX native wallet not detected — install the QoreX extension, then reload.");
    }
    if (typeof native.signAndBroadcast !== "function") {
        throw new Error("This QoreX build does not expose signAndBroadcast — update QoreX to use native submissions.");
    }
    return native;
}

    /** Read the wallet's currently active Diana account (silent on approved sites). */
    async function activeQorAddress(native, step) {
        try {
            const key = await native.getKey("qorechain-diana");
            const addr = key && typeof key.bech32Address === "string" ? key.bech32Address.trim() : "";
            if (!addr) throw new Error("no account address");
            return addr;
        } catch (err) {
            throw new Error(`${step}: could not read the active QoreX account — unlock QoreX and retry`);
        }
    }

    /** Fail fast when the user switched accounts in QoreX mid-flow: the server
     *  prepares every message for the connected (session) account, and QoreX
     *  refuses to sign for any other — surface which account is active. */
    async function requireSameAccount(native, step) {
        const expected = (window.SWEEFT_WALLET_QOR || "").trim().toLowerCase();
        if (!expected) return;
        const active = (await activeQorAddress(native, step)).toLowerCase();
        if (active !== expected) {
            throw new Error(
                `${step}: QoreX is on a different account (${active.slice(0, 12)}…${active.slice(-6)}) ` +
                `than this page (${expected.slice(0, 12)}…${expected.slice(-6)}). Switch back or reconnect, then retry`
            );
        }
    }

    /** Normalize a signAndBroadcast result the way Qwakk does: a bare 64-hex
     *  hash, and an explicit failure when the wallet reports a non-zero code.
     *  A "pending" shield (wallet stopped waiting) is not a failure here —
     *  our flows follow the hash into a block afterwards. */
    function extractTxHash(result, step) {
        const raw = (typeof result === "string") ? result
            : (result && typeof result === "object")
                ? (result.txHash || result.txhash || result.hash || result.tx_hash
                    || (typeof result.result === "string" ? result.result : ""))
                : "";
        const bare = String(raw || "").trim().replace(/^0x/i, "");
        if (!/^[0-9A-Fa-f]{64}$/.test(bare)) {
            throw new Error(`${step}: QoreX did not return a transaction hash — check QoreX activity to see what happened`);
        }
        const code = result && typeof result === "object" ? result.code : undefined;
        if (code !== undefined && code !== null && Number(code) !== 0) {
            throw new Error(`${step}: transaction rejected by the network (code ${Number(code)}) — nothing was spent`);
        }
        return bare;
    }

async function sendNativeBySpec(to, fn, args, opts = {}) {
        const native = requireNativeSigner();
        const step = opts.step || `sign ${fn}`;
        await requireSameAccount(native, step);
        const prepared = await jsonPost("/api/wallet/native/prepare/", {
            to_evm: to,
            fn_name: fn,
            contract_name: opts.contract || opts.contract_name,
            args: args || [],
            value_qor: opts.valueQor != null ? String(opts.valueQor) : undefined,
            memo: opts.memo || "",
        });
        if (prepared.error) throw new Error(prepared.error);
        let result;
        try {
            result = await native.signAndBroadcast({
                chainId: prepared.chain_id,
                messages: prepared.messages,
                memo: prepared.memo || "",
                gasLimit: prepared.gasLimit,
            });
        } catch (err) {
            throw new Error(`QoreX signAndBroadcast: ${(err && err.message) || err}`);
        }
        return extractTxHash(result, step);
    }

async function sendNativeBankSend(toQor, amountUqor, opts = {}) {
        const native = requireNativeSigner();
        const step = opts.step || "bank-send";
        await requireSameAccount(native, step);
        const prepared = await jsonPost("/api/wallet/native/prepare/", {
            kind: "bank_send",
            to_qor: toQor,
            amount_uqor: String(amountUqor),
            memo: opts.memo || "",
        });
        if (prepared.error) throw new Error(prepared.error);
        let result;
        try {
            result = await native.signAndBroadcast({
                chainId: prepared.chain_id,
                messages: prepared.messages,
                memo: prepared.memo || "",
                gasLimit: prepared.gasLimit,
            });
        } catch (err) {
            throw new Error(`QoreX signAndBroadcast: ${(err && err.message) || err}`);
        }
        return extractTxHash(result, step);
    }

    // Deposit flow (v11 split-fund): the native bank lane *does* move funds,
    // so personal vault top-ups and bindings run entirely through the wallet
    // — no payable CrossVM involved at any step.
    //
    // Step 1: self-call factory.vaultFor(self) creates + returns the personal vault.
    // Step 2: send funds to the vault's native identity (bank MsgSend).
    // Step 3: bindDeposit() pulls the vault balance into the master ledger.
    // Step 4: act(...) spends the bound credits (stakeFromDeposit & friends).
    async function depositAndAct(factoryAddr, masterAddr, actFn, actArgs, opts = {}) {
        const native = requireNativeSigner();
        const me = window.SWEEFT_WALLET_ADDRESS || "";
        if (!me) throw new Error("Wallet not connected for the deposit flow.");
        const capped = String(opts.amountUqor || "");
        if (!/^\d+$/.test(capped) || Number(capped) <= 0) throw new Error("Amount must be a positive uqor integer.");
        void native;
        const progress = typeof opts.onProgress === "function" ? opts.onProgress : function () {};
        function stepError(step, err) {
            const detail = (err && (err.message || err)) || err;
            throw new Error(step + ": " + detail);
        }

        async function readVault() {
            const qs = new URLSearchParams({ factory: factoryAddr, master: masterAddr });
            const r = await fetch("/api/wallet/deposit-vault/?" + qs.toString());
            const d = await r.json();
            if (d.error) throw new Error(d.error);
            return d;
        }

        // Step 1: ensure the personal vault exists (create once, then resolve).
        // NOTE: the vault factory has its own ABI — never use opts.contract here.
        let v = await readVault();
        let vaultAddr = v.vault;
        let vaultQor = v.vault_qor;
        if (!vaultAddr || /^0x0{40}$/.test(vaultAddr)) {
            progress("step 1/4: approve vault creation in QoreX…");
            try {
                await sendNativeBySpec(
                    factoryAddr, "vaultFor", [me],
                    { contract: "SweeftDepositVaultFactory", memo: "vaultFor", step: "step 1/4 vaultFor" },
                );
            } catch (err) {
                stepError("step 1/4 vaultFor (create personal vault)", err);
            }
            await new Promise((r) => setTimeout(r, 3000));
            v = await readVault();
            vaultAddr = v.vault;
            vaultQor = v.vault_qor;
        }
        if (!vaultAddr || /^0x0{40}$/.test(vaultAddr)) {
            throw new Error("step 1/4 vaultFor: deposit vault creation not yet visible — try again in a few seconds.");
        }
        progress("vault ready: " + vaultAddr);

        // Step 2: fund the personal vault (native bank lane).
        // Prefer the server-resolved qor1 identity; fall back to the raw
        // 0x vault address — the prepare endpoint converts it server-side
        // (the browser has no bech32 encoder).
        let bankTx = "";
        {
            const vaultTarget = vaultQor || vaultAddr;
            if (!vaultTarget) throw new Error("step 2/4 bank-send: deposit vault has no native identity.");
            progress("step 2/4: approve the bank transfer in QoreX (funding " + vaultAddr + ")…");
            try {
                bankTx = await sendNativeBankSend(vaultTarget, capped, { memo: "deposit " + actFn, step: "step 2/4 bank-send" });
            } catch (err) {
                stepError("step 2/4 bank-send (fund personal vault " + vaultAddr + ")", err);
            }
            progress("bank transfer sent (" + String(bankTx).slice(0, 18) + "…): waiting for it to land…");
            // Wait for the bank send to LAND before binding: bindDeposit
            // pulls the vault's current balance, so binding too early pulls
            // short and the spend reverts opaquely. Poll the vault balance
            // (server read, EVM lane) instead of sleeping a fixed delay.
            const needWei = BigInt(capped) * 1000000000000n;
            const t0 = Date.now();
            for (;;) {
                const cur = await readVault();
                let bal = 0n;
                try { bal = BigInt(cur.vault_balance_wei || "0"); } catch (e) { bal = 0n; }
                if (bal >= needWei) break;
                const waited = Math.round((Date.now() - t0) / 1000);
                progress("waiting for bank transfer to land (" + waited + "s): vault " + vaultAddr + " — approve the popup if QoreX is still asking…");
                if (Date.now() - t0 > 90000) {
                    throw new Error("step 2/4 bank-send: deposit not visible on-chain after 90s (bank tx " + bankTx + ") — check the tx on the explorer, then retry. The funds are still in your vault " + vaultAddr + ", nothing was spent.");
                }
                await new Promise((r) => setTimeout(r, 4000));
            }
        }

        // Step 3: bind into the master ledger.
        progress("step 3/4: approve bindDeposit in QoreX…");
        let bindTx = "";
        try {
            bindTx = await sendNativeBySpec(
                masterAddr, "bindDeposit", [],
                { contract: opts.contract || "SweeftDisputeBoard", memo: "bindDeposit", step: "step 3/4 bindDeposit" },
            );
        } catch (err) {
            stepError("step 3/4 bindDeposit (pull vault " + vaultAddr + " into " + masterAddr + ")", err);
        }

        // Step 4: the spend itself.
        progress("step 4/4: approve " + actFn + " in QoreX…");
        let spendTx = "";
        try {
            spendTx = await sendNativeBySpec(
                masterAddr, actFn, actArgs || [],
                { contract: opts.contract || "SweeftDisputeBoard", memo: actFn, step: "step 4/4 " + actFn },
            );
        } catch (err) {
            stepError("step 4/4 " + actFn + " (bind tx " + bindTx + " succeeded — retry the buy, the credit is kept)", err);
        }
        return { bankTx, bindTx, spendTx, vaultAddr };
    }

    async function copyAddress() {
        try {
            await navigator.clipboard.writeText(window.SWEEFT_WALLET_QOR || window.SWEEFT_WALLET_ADDRESS || "");
        } catch (e) {
            /* clipboard unavailable */
        }
    }

    // If the tab reloaded while connecting, say where the flow stopped instead
    // of silently presenting a fresh Connect button.
    (function resumeConnectNotice() {
        let info = null;
        try {
            const raw = sessionStorage.getItem(CONNECT_KEY);
            if (!raw) return;
            info = JSON.parse(raw);
        } catch (e) {
            return;
        }
        if (!info || !info.t || Date.now() - info.t > 120000) {
            clearConnectNote();
            return;
        }
        if (window.SWEEFT_WALLET_ADDRESS) {
            clearConnectNote();
            return;
        }
        if (info.pending) {
            info.pending = false;
            info.error = "the page reloaded before the login finished";
            info.t = Date.now();
            try {
                sessionStorage.setItem(CONNECT_KEY, JSON.stringify(info));
            } catch (e) {
                /* storage unavailable */
            }
        }
        window.setTimeout(() => {
            openModal();
            status(
                `<span style="color:#fda4af">Last connect stopped at “${escapeHtml(info.step || "unknown")}”: ` +
                `${escapeHtml(info.error || "no error recorded")}</span>` +
                "<br><br><span style='color:#64748b'>Press Connect to try again.</span>"
            );
        }, 250);
    })();

    window.SweeftWallet = {
        openModal,
        closeModal,
        connectQorex,
        disconnect,
        sendNativeBySpec,
        sendNativeBankSend,
        depositAndAct,
        requireNativeSigner,
        copyAddress,
        shortAddress,
        state,
        config: DIANA,
    };
})();
