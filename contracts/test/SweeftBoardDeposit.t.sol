// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { SweeftVault } from "../src/SweeftVault.sol";
import { SweeftOracleRegistry } from "../src/SweeftOracleRegistry.sol";
import { SweeftDisputeBoard } from "../src/SweeftDisputeBoard.sol";
import { SweeftDepositVaultFactory, SweeftDepositVault } from "../src/SweeftDepositVault.sol";

/// @notice Board-native funding: bindDeposit + stakeFromDeposit work without
/// any payable call, unlike the EVM-only stake().
contract SweeftBoardDepositTests is Test {
    SweeftVault internal vault;
    SweeftDisputeBoard internal board;
    SweeftDepositVaultFactory internal factory;

    address internal treasury = address(0x7EA5);
    address internal resolver = address(0xBEE5);

    function setUp() public {
        SweeftOracleRegistry registry = new SweeftOracleRegistry(address(this));
        vault = new SweeftVault(address(registry), "qorechain-diana", 200, treasury);
        board = new SweeftDisputeBoard(address(vault), treasury);
        vault.setDisputeBoard(address(board));
        factory = new SweeftDepositVaultFactory(address(board));
        board.setDepositFactory(address(factory));

        vm.deal(resolver, 10 ether);
        // Give the resolver a vault with funds (simulating the native transfer).
        address dv = factory.vaultFor(resolver);
        vm.deal(dv, 5 ether);
    }

    function test_bind_credits_user() public {
        vm.prank(resolver);
        uint256 credited = board.bindDeposit();
        assertEq(credited, 5 ether);
        assertEq(board.depositCredits(resolver), 5 ether);
        assertEq(address(board).balance, 5 ether);
    }

    function test_bind_empty_vault_reverts() public {
        address stranger = address(0x1234);
        vm.prank(stranger);
        vm.expectRevert();
        board.bindDeposit();
    }

    function test_bind_nobody_else_can_pull_anothers_vault() public {
        // Resolver's funds sit in resolver's vault; a stranger calling
        // bindDeposit binds THEIR OWN empty vault, never the resolver's.
        address stranger = address(0x1234);
        vm.prank(stranger);
        vm.expectRevert();
        board.bindDeposit();
        assertEq(board.depositCredits(stranger), 0);
        assertEq(board.depositCredits(resolver), 0);
    }

    function test_stake_from_credited_deposit() public {
        vm.prank(resolver);
        board.bindDeposit();
        vm.prank(resolver);
        board.stakeFromDeposit(3 ether);
        assertEq(board.stakeOf(resolver), 3 ether);
        assertEq(board.depositCredits(resolver), 2 ether);
        assertEq(board.resolverPool(0), resolver);
    }

    function test_stake_reverts_beyond_credit() public {
        vm.prank(resolver);
        board.bindDeposit();
        vm.prank(resolver);
        vm.expectRevert();
        board.stakeFromDeposit(6 ether);
    }

    function test_payable_stake_path_still_works() public {
        vm.prank(resolver);
        board.stake{value: 1 ether}();
        assertEq(board.stakeOf(resolver), 1 ether);
    }
}
