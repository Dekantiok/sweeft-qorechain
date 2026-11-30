// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Script, console} from "forge-std/Script.sol";
import {SweeftVault} from "../src/SweeftVault.sol";
import {SweeftDisputeBoard} from "../src/SweeftDisputeBoard.sol";
import {SweeftDAO2} from "../src/SweeftDAO2.sol";
import {SweeftOracleRegistry} from "../src/SweeftOracleRegistry.sol";
import {SweeftDepositVaultFactory} from "../src/SweeftDepositVault.sol";

/// @notice Deployment phase 2 (v11): DAO2 for the v11 staging stack.
///         Mirrors the DeployV6 DAO wiring, but against the existing v11
///         deployments; does not move ownership (staging stays
///         deployer-owned — the DAO handover is a manual step).
///         Env: DEPLOYER_PRIVATE_KEY, SWEEFT_REGISTRY_ADDRESS (v11)
contract DeployV11DaoScript is Script {
    function run() external {
        uint256 deployerKey = vm.envUint("DEPLOYER_PRIVATE_KEY");
        address registry = vm.envAddress("SWEEFT_REGISTRY_ADDRESS");

        vm.startBroadcast(deployerKey);

        address[] memory targets = new address[](3);
        targets[0] = registry;
        targets[1] = address(0xE0Cf8Ec42Fa21d69487DB41447cd7812660cb48c);
        targets[2] = address(0x9Ccc3218df9cbe24063F30e4f46Ec9778BB47772);
        SweeftDAO2 dao = new SweeftDAO2(targets);

        dao.setAllowedCall(registry, SweeftOracleRegistry.addVerifier.selector, true);
        dao.setAllowedCall(registry, SweeftOracleRegistry.removeVerifier.selector, true);
        dao.setAllowedCall(registry, SweeftOracleRegistry.rotateKeyVersion.selector, true);
        dao.setAllowedCall(registry, SweeftOracleRegistry.setThreshold.selector, true);
        dao.setAllowedCall(registry, SweeftOracleRegistry.slashVerifier.selector, true);
        dao.setAllowedCall(registry, SweeftOracleRegistry.setMinVerifierStake.selector, true);
        dao.setAllowedCall(targets[1], SweeftVault.setFeeBps.selector, true);
        dao.setAllowedCall(targets[1], SweeftVault.setTreasury.selector, true);
        dao.setAllowedCall(targets[1], SweeftVault.registerCarrier.selector, true);
        dao.setAllowedCall(targets[1], SweeftVault.removeCarrier.selector, true);
        dao.setAllowedCall(targets[2], SweeftDisputeBoard.setMinStake.selector, true);
        dao.setAllowedCall(targets[2], SweeftDisputeBoard.setVotingPeriod.selector, true);
        dao.setAllowedCall(targets[2], SweeftDisputeBoard.setJoinWindow.selector, true);
        dao.setAllowedCall(targets[2], SweeftDisputeBoard.setAppealWindow.selector, true);
        dao.setAllowedCall(targets[2], SweeftDisputeBoard.setTreasury.selector, true);

        // Self-governance selectors: allowed + critical (higher stake quorum).
        dao.setAllowedTarget(address(dao), true);
        _selfCall(dao, SweeftDAO2.setQuorumStake.selector);
        _selfCall(dao, SweeftDAO2.setCriticalQuorumStake.selector);
        _selfCall(dao, SweeftDAO2.setMinVoteStake.selector);
        _selfCall(dao, SweeftDAO2.setAllowedCall.selector);
        _selfCall(dao, SweeftDAO2.setCriticalCall.selector);
        _selfCall(dao, SweeftDAO2.setAllowedTarget.selector);
        _selfCall(dao, SweeftDAO2.setGuardian.selector);
        _selfCall(dao, SweeftDAO2.setTreasury.selector);

        SweeftDepositVaultFactory daoFactory = new SweeftDepositVaultFactory(address(dao));
        dao.setDepositFactory(address(daoFactory));

        vm.stopBroadcast();

        console.log("SweeftDAO2 v11:", address(dao));
        console.log("DepositVaultFactory(dao):", address(daoFactory));
    }

    function _selfCall(SweeftDAO2 dao, bytes4 selector) internal {
        dao.setAllowedCall(address(dao), selector, true);
        dao.setCriticalCall(address(dao), selector, true);
    }
}
