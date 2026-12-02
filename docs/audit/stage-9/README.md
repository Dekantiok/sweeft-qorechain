# Sweeft — QCAI Stage 9 (v11) audit workspace

**Scope:** the live v11 split-fund stack (see `docs/deployments.md` v11 section).
Stage 8 (78/100 MEDIUM, 28 Nov 2026) covers **v10 only**; v11 adds the
personal deposit vaults and the non-payable `*FromDeposit` twins and has not
been QCAI-audited yet. This directory is the Stage 9 submission package.

## Submission (manual step — dashboard sign-in required)

1. The bundle is already generated from HEAD (`9478b20`) and must stay
   byte-identical to the deployed code:
   ```
   .venv/bin/python tools/bundle_contracts.py stage-9
   ```
2. At <https://dashboard.qorechain.io> open the **Contract Auditor**
   (EVM/Solidity setting — **not** CosmWasm + PQC, which reports a mismatch)
   and paste `sweeft-combined.sol` (7 files, ~153 KB).
3. Save the returned PDF here as `QoreChain_Audit_Contract_<id>.pdf`.
4. Map every finding in `docs/AUDIT.md` (new "Stage 9" section): fixed with
   a regression test, or documented as a false positive with the reason.
5. If a real finding is fixed in source, it needs a regression test **and** a
   new deployment (v12) — v11 is already live, so do not only edit the source.

## Deployed v11 stack (audited scope)

| Contract | Address |
|---|---|
| SweeftOracleRegistry (v11) | `0x126dF3BB0bC256A0Fc5B9dD9c5b77d0152E16760` |
| SweeftVault (v11) | `0xE0Cf8Ec42Fa21d69487DB41447cd7812660cb48c` |
| SweeftMarketplace (v11) | `0xcCc3AE105000A47Ba5fdf874b7F4aAf99DB8eE49` |
| SweeftDisputeBoard (v11) | `0x9Ccc3218df9cbe24063F30e4f46Ec9778BB47772` |
| SweeftDAO2 (v11) | `0xE1821AC3AdEf96eF75B7C9d047b8D641838981B4` |
| DepositVaultFactory (vault) | `0xAC76D0d922b12338187f0EaC456d20017fe0037d` |
| DepositVaultFactory (board) | `0x01C100887585E519552eeC405952D1fc8a656336` |
| DepositVaultFactory (marketplace) | `0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c` |
| DepositVaultFactory (DAO2) | `0x41b7dF45F44c1e56fa43FC6A1B34B471A1c67dBE` |

Native E2E proof: `tools/e2e_vertical_v11.py` (create → buy → attest →
confirm → PQ release → Completed) + dispute `bindDeposit`/`stakeFromDeposit`
on the staging stack (`docs/deployments.md` v11 section).

## Dashboard run (QCAI Stage 9 — 72/100, HIGH, 1 Dec 2026)

Report text archived in `REPORT.txt`; PDF export still to be saved here
as `QoreChain_Audit_Contract_<id>.pdf`. **Score dropped 78 → 72, risk
HIGH (was MEDIUM)** — same template family as Stages 7–8, with the new
`setDepositFactory` folded into the existing access-control flag. Mapping:
see `FINDINGS.md` § QCAI Stage 9. No new fund-loss path was found; 6 of 7
findings are already-fixed / false-positive dispositions from Stages 1–8,
and the oracle item is the known M-of-N + DAO-governance control.

## Local pre-audit (this stage, before the dashboard run)

- Foundry: **227/227 passed** (`forge test`, 1 Dec 2026).
- Slither 0.11.6: 15 contracts, 102 detectors, **100 results** — raw
  `slither-v11.txt`, JSON `slither-v11.json`, triaged in `FINDINGS.md`.
- The only new contract vs Stage 8 is `SweeftDepositVault.sol`; every other
  v11 change is a thin non-payable twin (`bindDeposit` → `*FromDeposit`)
  delegating to the audited v10 logic.
