// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { SweeftDAO2 } from "../src/SweeftDAO2.sol";
import { SweeftOracleRegistry } from "../src/SweeftOracleRegistry.sol";
import { SweeftDepositVaultFactory } from "../src/SweeftDepositVault.sol";

contract MockRegKeyStatus3 {
    mapping(address => bool) internal reg;
    function setReg(address a, bool r) external { reg[a] = r; }
    function pqcKeyStatus(address a) external view returns (bool, uint8, bytes memory, bool) {
        return (reg[a], 1, reg[a] ? bytes(hex"aa") : bytes(""), true);
    }
}

/// @notice DAO-native funding: bonds and votes funded from deposit credits.
contract SweeftDAODepositTests is Test {
    SweeftOracleRegistry internal registry;
    SweeftDAO2 internal dao;
    SweeftDepositVaultFactory internal factory;

    address internal proposer = address(0xF00D);
    address internal voterA = address(0xA1);
    address internal newVerifier = address(0xACE);

    uint64 internal constant PERIOD = 3 days; // == MIN_VOTING_PERIOD
    bytes4 internal constant ADD_VERIFIER = bytes4(keccak256("addVerifier(address)"));

    function setUp() public {
        MockRegKeyStatus3 ks = new MockRegKeyStatus3();
        vm.etch(0x0000000000000000000000000000000000000a02, address(ks).code);
        MockRegKeyStatus3(0x0000000000000000000000000000000000000a02).setReg(newVerifier, true);
        registry = new SweeftOracleRegistry(address(this));
        address[] memory targets = new address[](1);
        targets[0] = address(registry);
        dao = new SweeftDAO2(targets);
        dao.setAllowedCall(address(registry), ADD_VERIFIER, true);
        factory = new SweeftDepositVaultFactory(address(dao));
        dao.setDepositFactory(address(factory));
        registry.transferOwnership(address(dao));
    }

    function _fundDeposits(address who, uint256 amount) internal {
        address dv = factory.vaultFor(who);
        vm.deal(dv, amount);
        vm.prank(who);
        assertEq(dao.bindDeposit(), amount);
        assertEq(dao.depositCredits(who), amount);
    }

    function _callData() internal view returns (bytes memory) {
        return abi.encodeWithSignature("addVerifier(address)", newVerifier);
    }

    function test_proposeFromDeposit_opens_proposal() public {
        _fundDeposits(proposer, 0.05 ether);
        vm.prank(proposer);
        uint256 id = dao.proposeFromDeposit(
            address(registry), _callData(), "Approve verifier 0xACE", "Adds 0xACE", PERIOD
        );
        assertEq(id, 0);
        assertEq(dao.depositCredits(proposer), 0);
    }

    function test_proposeFromDeposit_reverts_without_credit() public {
        vm.prank(proposer);
        vm.expectRevert(SweeftDAO2.WrongBond.selector);
        dao.proposeFromDeposit(
            address(registry), _callData(), "Approve verifier 0xACE", "Adds 0xACE", PERIOD
        );
    }

    function test_castVoteFromDeposit_uses_credit() public {
        _fundDeposits(proposer, 0.05 ether);
        vm.prank(proposer);
        uint256 id = dao.proposeFromDeposit(
            address(registry), _callData(), "Approve verifier 0xACE", "Adds 0xACE", PERIOD
        );
        _fundDeposits(voterA, 0.05 ether);
        vm.prank(voterA);
        dao.castVoteFromDeposit(id, 1, 0.03 ether);
        assertEq(dao.depositCredits(voterA), 0.02 ether);
        // Voting power recorded on-chain.
        SweeftDAO2.Proposal memory p = dao.getProposal(id);
        assertEq(p.forVotes, 0.03 ether);
    }

    function test_bindDeposit_stranger_cannot_pull() public {
        address dv = factory.vaultOf(proposer);
        assertEq(dv, address(0));
        address stranger = address(0xBAD);
        vm.prank(stranger);
        vm.expectRevert();
        dao.bindDeposit();
        assertEq(dao.depositCredits(stranger), 0);
    }
}
