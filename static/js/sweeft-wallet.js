/**
 * Sweeft wallet — session login, QoreX (native + EVM), and transaction helpers.
 *
 * Wallets are discovered properly:
 *  - QoreX native lane:  window.qorex.native  (ML-DSA-87 posting-quantum signing)
 *  - EVM wallets:        EIP-6963 announcements — QoreX's own EVM provider is
 *                        announced this way and never writes window.ethereum
 *  - window.ethereum     kept as a legacy fallback for MetaMask-style wallets
 *
 * Login is a server session: the wallet signs a one-time challenge, the server
 * verifies (QoreX PQ signatures against the key registered on chain) and the
 * page reloads as connected.
 */
(function () {
    "use strict";

    const DIANA = {
        chainId: "0x2648", // 9800
        chainName: "QoreChain Diana Testnet",
        nativeCurrency: { name: "QOR", symbol: "QOR", decimals: 18 },
        rpcUrls: ["https://evm-testnet.qore.host"],
        blockExplorerUrls: ["https://explore.qore.network"],
    };

    const QOREX_RDNS = "network.qore.qorex";
    const STORAGE_KEY = "sweeft.evmProvider";

    const evmProviders = []; // EIP-6963 announcements + legacy fallback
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
                "Open the QoreX app, switch the network selector to Testnet (Diana), " +
                "then press Connect again."
            );
        }
        return "";
    }

    // ------------------------------------------------------------------
    // EIP-6963 discovery
    // ------------------------------------------------------------------

    function registerProvider(detail) {
        if (!detail || !detail.info || !detail.provider) return;
        const { uuid } = detail.info;
        if (evmProviders.some((entry) => entry.info.uuid === uuid)) return;
        evmProviders.push(detail);
        renderOptionsIfOpen();
    }

    window.addEventListener("eip6963:announceProvider", (event) => registerProvider(event.detail));

    function discoverEvmProviders(timeoutMs = 350) {
        return new Promise((resolve) => {
            try {
                window.dispatchEvent(new Event("eip6963:requestProvider"));
            } catch (e) {
                /* older browsers */
            }
            setTimeout(() => {
                // Legacy fallback: a plain window.ethereum that did not announce.
                if (window.ethereum && !evmProviders.some((entry) => entry.provider === window.ethereum)) {
                    evmProviders.push({
                        info: { uuid: "legacy-window-ethereum", name: "Browser wallet (window.ethereum)", rdns: "legacy.ethereum" },
                        provider: window.ethereum,
                    });
                }
                resolve(evmProviders);
            }, timeoutMs);
        });
    }

    function selectedEvmProvider() {
        const wanted = localStorage.getItem(STORAGE_KEY);
        const signable = evmProviders.filter((entry) => entry.info.rdns !== QOREX_RDNS);
        if (wanted) {
            const match = signable.find(
                (entry) => entry.info.rdns === wanted || entry.info.uuid === wanted
            );
            if (match) return match.provider;
        }
        return signable.length ? signable[0].provider : null;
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

    const METAMASK_RDNS = "io.metamask";

    async function renderOptions() {
        await discoverEvmProviders(600);
        const body = modal().querySelector("#wallet-modal-body");
        const native = qorexNative();
        const hasNative = !!native;

        const capabilities = (native && native.capabilities) || [];
        // Darwin's build announces signAndBroadcast; older builds announce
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

        let html = optionButton("wallet-pick-qorex", "Q", "QoreX", nativeHint, hasNative && nativeSigningOk);

        // --- EVM wallets (MetaMask-style). QoreX's EVM lane is excluded: per
        // the official QoreX docs it answers account queries only and cannot
        // sign or send yet.
        const signable = evmProviders.filter((entry) => entry.info.rdns !== QOREX_RDNS);
        const evmEntry =
            signable.find((entry) => entry.info.rdns === METAMASK_RDNS) ||
            signable.find((entry) => entry.info.uuid === "legacy-window-ethereum") ||
            signable[0] ||
            null;
        const evmHint = evmEntry
            ? `detected (${evmEntry.info.name}) — classical signing for EVM actions`
            : "not detected — install MetaMask, then press this row to re-check";
        html += optionButton("wallet-pick-evm", "E", "MetaMask / EVM wallet", evmHint, !!evmEntry);

        // Any additional announced EVM wallet (beyond the one shown above).
        for (const entry of signable) {
            if (evmEntry && entry === evmEntry) continue;
            const id = "wallet-pick-evm-" + entry.info.uuid.replace(/[^a-zA-Z0-9-]/g, "");
            html += optionButton(id, "E", entry.info.name, "classical signing — buy, disputes, voting", true);
        }

        const qorexEvmSeen = evmProviders.some((entry) => entry.info.rdns === QOREX_RDNS);
        if (qorexEvmSeen) {
            html +=
                '<p style="color:#64748b;font-size:11px;line-height:1.6;margin-top:2px">' +
                "QoreX's EVM lane is detected but cannot sign transactions yet in this build — " +
                "use MetaMask-style wallets for EVM actions, and QoreX for post-quantum signing.</p>";
        }

        html +=
            '<button id="wallet-pick-phone" style="width:100%;text-align:left;display:flex;' +
            'gap:12px;align-items:center;border:1px solid #1e293b;border-radius:12px;padding:12px;margin-bottom:10px;' +
            'cursor:pointer;background:#0b1220;">' +
            '<div style="width:36px;height:36px;border-radius:10px;background:#134e4a;color:#5eead4;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:13px">P</div>' +
            '<div style="min-width:0"><div style="color:#e2e8f0;font-weight:600;font-size:14px">Scan with phone</div>' +
            '<div style="color:#64748b;font-size:12px">Open this page in your phone browser with QoreX installed</div></div>' +
            "</button>";

        body.innerHTML = html;

        const phoneRow = document.getElementById("wallet-pick-phone");
        phoneRow.addEventListener("click", async () => {
            try {
                status("Creating phone session…");
                const { url, code, qr_svg } = await fetch("/api/wallet/mobile/start/", { headers: { Accept: "application/json" } })
                    .then((r) => r.json());
                const qrHtml = qr_svg
                    ? `<div style="display:flex;justify-content:center;margin:8px 0">${qr_svg}</div>`
                    : "";
                status(
                    "Scan with your phone camera:<br>" + qrHtml +
                        `<span style="color:#e2e8f0">Code: ${code}</span>` +
                        `<br><span class="hash" style="word-break:break-all;color:#64748b">${url}</span>` +
                        "<br><br>Waiting for phone signature…"
                );
                const poll = setInterval(async () => {
                    try {
                        const r = await fetch(`/api/wallet/mobile/${code}/status/`, { headers: { Accept: "application/json" } })
                            .then((res) => res.json());
                        if (r.ok) {
                            clearInterval(poll);
                            status("Phone verified — reloading…");
                            window.location.reload();
                        } else if (r.status === "expired") {
                            clearInterval(poll);
                            status("Phone session expired — press Scan with phone again.");
                        }
                    } catch (e) { /* keep polling */ }
                }, 2000);
            } catch (err) {
                status(`Phone session failed: ${err.message || err}`);
            }
        });

        // Wire the QoreX row: connect when possible, otherwise re-check on click.
        const qorexRow = document.getElementById("wallet-pick-qorex");
        qorexRow.addEventListener("click", () => {
            if (hasNative && nativeSigningOk) connectQorex();
            else {
                status("Looking for QoreX again…");
                evmProviders.length = 0;
                renderOptions().catch(() => {});
            }
        });

        // Wire the EVM row: connect when possible, otherwise re-check on click.
        const evmRow = document.getElementById("wallet-pick-evm");
        evmRow.addEventListener("click", () => {
            if (evmEntry) {
                connectEvm(evmEntry);
            } else {
                status("Looking for an EVM wallet again… check the extension is installed and enabled in this browser.");
                evmProviders.length = 0;
                renderOptions().catch(() => {});
            }
        });

        for (const entry of signable) {
            if (evmEntry && entry === evmEntry) continue;
            const id = "wallet-pick-evm-" + entry.info.uuid.replace(/[^a-zA-Z0-9-]/g, "");
            const button = document.getElementById(id);
            if (button) button.addEventListener("click", () => connectEvm(entry));
        }
    }

    let optionsOpen = false;
    function renderOptionsIfOpen() {
        if (optionsOpen) renderOptions().catch(() => {});
    }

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

    async function connectQorex() {
        const native = await waitForQorex();
        if (!native) {
            status("QoreX not detected — install the QoreX extension, then press Connect again.");
            return;
        }
        let step = "enable";
        try {
            status("Waiting for QoreX…");
            try {
                await native.enable("qorechain-diana");
            } catch (enableErr) {
                // The extension often cannot switch networks programmatically.
                // Surface exact manual steps instead of a dead end.
                status(
                    `<span style="color:#fda4af">QoreX cannot select Diana automatically: ${enableErr.message || enableErr}</span>` +
                    "<br><br><span style='color:#e2e8f0'>Do this now:</span>" +
                    "<br>1. Click the QoreX extension icon in Chrome" +
                    "<br>2. Open the network selector and choose <b>Testnet (Diana)</b>" +
                    "<br>3. If Diana is missing: QoreX → Settings → Networks → enable Testnet" +
                    "<br>4. Unlock the wallet, then press Connect again." +
                    "<br><br><span style='color:#64748b'>Phone? Use “Scan with phone” above instead — it runs in your phone browser.</span>"
                );
                return;
            }
            step = "getKey";
            const { bech32Address } = await native.getKey("qorechain-diana");

            status("Approve the login message in QoreX…");
            step = "challenge";
            const challenge = await fetch(
                `/api/wallet/challenge/?address=${encodeURIComponent(bech32Address)}`,
                { headers: { Accept: "application/json" } }
            ).then((r) => r.json());

            step = "sign";
            const signature = await native.signArbitrary("qorechain-diana", bech32Address, challenge.message);
            const pqB64 = signature && signature.pq && signature.pq.signature;
            if (!pqB64) throw new Error("QoreX returned no ML-DSA-87 signature part");

            status("Verifying against your registered post-quantum key…");
            const result = await jsonPost("/api/wallet/verify/", {
                method: "qorex",
                address: bech32Address,
                message: challenge.message,
                signature_pq_b64: pqB64,
                message_signature: JSON.stringify(signature),
            });
            if (result.error) throw new Error(result.error);

            status("Connected — reloading…");
            window.location.reload();
        } catch (err) {
            const message = String((err && err.message) || err);
            // Darwin's withUnlock: a locked wallet refuses signing but answers
            // connect — call enable() to open the unlock screen, then retry.
            if (/wallet is locked/i.test(message) && !connectQorex._retried) {
                connectQorex._retried = true;
                try {
                    await native.enable("qorechain-diana");
                    return connectQorex();
                } catch (e) {
                    connectQorex._retried = false;
                    /* fall through to the error below */
                }
            }
            connectQorex._retried = false;
            const hint = qorexNetworkHint(message);
            const checklist =
                "<br><br><span style='color:#64748b'>Checklist: (1) QoreX extension installed and unlocked " +
                "(2) Network switched to Diana testnet in QoreX (3) ML-DSA-87 key registered + proven " +
                "(4) Approve the popup in QoreX. Phone has no extension? Use “Scan with phone” above.</span>";
            status(
                `<span style="color:#fda4af">QoreX (${step}): ${message}</span>` +
                    (hint ? `<br><br><span style="color:#e2e8f0">${hint}</span>` : "") + checklist
            );
        }
    }

    function isUnauthorizedError(err) {
        const code = err && (err.code || (err.data && err.data.originalError && err.data.originalError.code));
        return code === 4100 || /not been authorized/i.test(String((err && err.message) || ""));
    }

    /** personal_sign with a 4100 recovery path: re-request account permission
     *  explicitly (MetaMask shows the Connect prompt) and retry once. */
    async function requestEvmSignature(provider, address, message) {
        try {
            return await provider.request({ method: "personal_sign", params: [message, address] });
        } catch (err) {
            if (!isUnauthorizedError(err)) throw err;
            status("MetaMask says this site is not authorized — approve the connection prompt, then sign…");
            await provider.request({ method: "wallet_requestPermissions", params: [{ eth_accounts: {} }] });
            const accounts = await provider.request({ method: "eth_accounts" });
            const authorized = accounts[0];
            if (!authorized) {
                throw new Error("MetaMask returned no authorized account — open MetaMask, unlock it, and press Connect again.");
            }
            if (authorized.toLowerCase() !== address.toLowerCase()) {
                throw new Error(
                    `MetaMask authorized ${authorized}, but the challenge was for ${address}. ` +
                        "Press Connect again to retry with the authorized account."
                );
            }
            return await provider.request({ method: "personal_sign", params: [message, authorized] });
        }
    }

    async function connectEvm(entry) {
        const provider = entry.provider;
        localStorage.setItem(STORAGE_KEY, entry.info.rdns || entry.info.uuid);
        try {
            status(`Waiting for ${entry.info.name}…`);
            const accounts = await provider.request({ method: "eth_requestAccounts" });
            const address = accounts[0];
            state.address = address;

            state.chainId = await provider.request({ method: "eth_chainId" });
            if (state.chainId !== DIANA.chainId) {
                status(`Switching ${entry.info.name} to Diana…`);
                await switchToDiana(provider);
                state.chainId = await provider.request({ method: "eth_chainId" });
                if (state.chainId !== DIANA.chainId) {
                    throw new Error("please switch this wallet to QoreChain Diana (chain ID 9800)");
                }
            }

            status("Sign the login message…");
            const challenge = await fetch(
                `/api/wallet/challenge/?address=${encodeURIComponent(address)}`,
                { headers: { Accept: "application/json" } }
            ).then((r) => r.json());

            const signature = await requestEvmSignature(provider, address, challenge.message);

            status("Verifying…");
            const result = await jsonPost("/api/wallet/verify/", {
                method: "evm",
                address,
                message: challenge.message,
                signature,
            });
            if (result.error) throw new Error(result.error);

            status("Connected — reloading…");
            window.location.reload();
        } catch (err) {
            const message = String((err && err.message) || err);
            const hint = isUnauthorizedError(err)
                ? "<br><br>Open MetaMask and make sure it is <b>unlocked</b>, then use its " +
                  "<i>Connected sites</i> screen to disconnect this site and press Connect again."
                : "";
            status(`<span style="color:#fda4af">${entry.info.name}: ${message}</span>${hint}`);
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
    // Transactions (EVM actions) — uses the selected EIP-6963 provider
    // ------------------------------------------------------------------

    async function switchToDiana(provider) {
        try {
            await provider.request({
                method: "wallet_switchEthereumChain",
                params: [{ chainId: DIANA.chainId }],
            });
        } catch (err) {
            if (err && (err.code === 4902 || /Unrecognized chain|not added/i.test(err.message || ""))) {
                await provider.request({
                    method: "wallet_addEthereumChain",
                    params: [
                        {
                            chainId: DIANA.chainId,
                            chainName: DIANA.chainName,
                            nativeCurrency: DIANA.nativeCurrency,
                            rpcUrls: DIANA.rpcUrls,
                            blockExplorerUrls: DIANA.blockExplorerUrls,
                        },
                    ],
                });
            } else {
                throw err;
            }
        }
    }

    async function requireEvmProvider() {
        await discoverEvmProviders();
        const provider = selectedEvmProvider();
        if (!provider) {
            throw new Error(
                "No signing EVM wallet available. Install MetaMask (QoreX's EVM lane cannot send transactions yet), then reload."
            );
        }
        return provider;
    }

    async function sendTx({ to, data, value = 0n }) {
        const provider = await requireEvmProvider();
        const accounts = await provider.request({ method: "eth_requestAccounts" });
        const from = accounts[0];
        const chainId = await provider.request({ method: "eth_chainId" });
        if (chainId !== DIANA.chainId) {
            await switchToDiana(provider);
        }
        const tx = { from, to, data };
        if (value > 0n) tx.value = "0x" + value.toString(16);
        try {
            return await provider.request({ method: "eth_sendTransaction", params: [tx] });
        } catch (err) {
            if (isUnauthorizedError(err)) {
                // Re-request permission explicitly, then retry once.
                await provider.request({ method: "wallet_requestPermissions", params: [{ eth_accounts: {} }] });
                const authorized = (await provider.request({ method: "eth_accounts" }))[0];
                if (!authorized) throw new Error("Wallet reported no authorized account — unlock it and try again.");
                tx.from = authorized;
                return provider.request({ method: "eth_sendTransaction", params: [tx] });
            }
            throw err;
        }
    }

    async function copyAddress() {
        try {
            await navigator.clipboard.writeText(window.SWEEFT_WALLET_EVM || "");
        } catch (e) {
            /* clipboard unavailable */
        }
    }

    // Discover early so sendTx works without opening the modal first.
    discoverEvmProviders().catch(() => {});

    window.SweeftWallet = {
        openModal,
        closeModal,
        connectQorex,
        connectEvm,
        disconnect,
        sendTx,
        copyAddress,
        shortAddress,
        evmProviders,
        state,
        config: DIANA,
    };
})();
