// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import "forge-std/Test.sol";
import "../src/SweeftDepositVault.sol";

/// @notice v11 per-user deposit vault: pull is owner-or-master only, full
/// balance moves atomically, and a frontrunner cannot claim a waiting deposit.
contract SweeftDepositVaultTests is Test {
    SweeftDepositVaultFactory factory;
    address owner = address(0xA11CE);
    address stranger = address(0xBAD);
    address master = address(0x1000);

    function setUp() public {
        factory = new SweeftDepositVaultFactory(master);
    }

    function test_vault_is_personal_and_immutable() public {
        address vault = factory.vaultFor(owner);
        assertEq(factory.vaultOf(owner), vault);
        assertEq(SweeftDepositVault(payable(vault)).owner(), owner);
        assertEq(SweeftDepositVault(payable(vault)).router(), master);
        // Idempotent: caller's second vaultFor returns the same instance.
        assertEq(factory.vaultFor(owner), vault);
    }

    function test_owner_pull_moves_funds() public {
        address vault = factory.vaultFor(owner);
        vm.deal(vault, 5 ether);
        vm.prank(owner);
        uint256 pulled = SweeftDepositVault(payable(vault)).pullTo(master);
        assertEq(pulled, 5 ether);
        assertEq(vault.balance, 0);
        assertEq(master.balance, 5 ether);
    }

    function test_master_router_pull_moves_funds_for_owner() public {
        address vault = factory.vaultFor(owner);
        vm.deal(vault, 3 ether);
        vm.prank(master);
        uint256 pulled = SweeftDepositVault(payable(vault)).pullTo(master);
        assertEq(pulled, 3 ether);
        assertEq(master.balance, 3 ether);
    }

    function test_stranger_cannot_pull() public {
        address vault = factory.vaultFor(owner);
        vm.deal(vault, 7 ether);
        vm.prank(stranger);
        vm.expectRevert();
        SweeftDepositVault(payable(vault)).pullTo(stranger);
        assertEq(vault.balance, 7 ether);
    }

    function test_zero_destination_reverts() public {
        address vault = factory.vaultFor(owner);
        vm.prank(owner);
        vm.expectRevert();
        SweeftDepositVault(payable(vault)).pullTo(address(0));
    }

    function test_checkpoint_baseline_updates() public {
        address vault = factory.vaultFor(owner);
        vm.deal(vault, 1 ether);
        vm.prank(owner);
        SweeftDepositVault(payable(vault)).checkpointBaseline();
        assertEq(SweeftDepositVault(payable(vault)).lastSeenBalance(), 1 ether);
    }
}
