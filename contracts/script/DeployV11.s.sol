// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Script, console} from "forge-std/Script.sol";
import {SweeftVault} from "../src/SweeftVault.sol";
import {SweeftMarketplace} from "../src/SweeftMarketplace.sol";
import {SweeftDisputeBoard} from "../src/SweeftDisputeBoard.sol";
import {SweeftOracleRegistry} from "../src/SweeftOracleRegistry.sol";
import {SweeftDepositVaultFactory} from "../src/SweeftDepositVault.sol";

/// @notice Deployment phase 1 (v11): core stack + per-user deposit factories.
///
/// Mirrors DeployStack.s.sol but deploys the v11 code (deposit vaults) and
/// wires one factory per master contract. DAO2 + verifier registration are
/// handed over via Handover.s.sol as in earlier versions.
/// Env: DEPLOYER_PRIVATE_KEY, DEPLOYER_ADDRESS, QORECHAIN_CHAIN_ID,
/// SWEEFT_CARRIER_ADDRESS, SWEEFT_TREASURY_ADDRESS (optional)
contract DeployV11Script is Script {
    function run() external {
        uint256 deployerKey = vm.envUint("DEPLOYER_PRIVATE_KEY");
        address deployer = vm.envAddress("DEPLOYER_ADDRESS");
        string memory cosmosChainId = vm.envString("QORECHAIN_CHAIN_ID");
        address carrier = vm.envOr("SWEEFT_CARRIER_ADDRESS", address(0));
        address treasury = vm.envOr("SWEEFT_TREASURY_ADDRESS", deployer);

        vm.startBroadcast(deployerKey);

        SweeftOracleRegistry registry = new SweeftOracleRegistry(deployer);

        SweeftVault vault = new SweeftVault(address(registry), cosmosChainId, 200, treasury);
        SweeftMarketplace marketplace = new SweeftMarketplace(address(vault));
        SweeftDisputeBoard board = new SweeftDisputeBoard(address(vault), treasury);

        SweeftDepositVaultFactory vaultFactory = new SweeftDepositVaultFactory(address(vault));
        SweeftDepositVaultFactory boardFactory = new SweeftDepositVaultFactory(address(board));
        SweeftDepositVaultFactory marketFactory = new SweeftDepositVaultFactory(address(marketplace));

        vault.setMarketplace(address(marketplace));
        vault.setDisputeBoard(address(board));
        vault.setDepositFactory(address(vaultFactory));
        marketplace.setDepositFactory(address(marketFactory));
        board.setDepositFactory(address(boardFactory));

        if (carrier != address(0)) {
            vault.registerCarrier(carrier, "LOG-DEMO-001");
        }

        vm.stopBroadcast();

        console.log("SweeftOracleRegistry:", address(registry));
        console.log("SweeftVault:", address(vault));
        console.log("SweeftMarketplace:", address(marketplace));
        console.log("SweeftDisputeBoard:", address(board));
        console.log("DepositVaultFactory(vault):", address(vaultFactory));
        console.log("DepositVaultFactory(board):", address(boardFactory));
        console.log("DepositVaultFactory(marketplace):", address(marketFactory));
    }
}
