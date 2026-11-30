// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { SweeftVault } from "../src/SweeftVault.sol";
import { SweeftOracleRegistry } from "../src/SweeftOracleRegistry.sol";
import { SweeftDepositVaultFactory } from "../src/SweeftDepositVault.sol";

contract MockKS {
    mapping(address => bool) internal r;
    mapping(address => bool) internal p;
    function setRegistered(address a, bool reg, bool proven) external { r[a] = reg; p[a] = proven; }
    function pqcKeyStatus(address a) external view returns (bool, uint8, bytes memory, bool) {
        return (r[a], 1, r[a] ? bytes(hex"aa") : bytes(""), p[a]);
    }
}
contract MockPV {
    bool internal result = true;
    function setResult(bool v) external { result = v; }
    function pqcVerify(bytes calldata, bytes calldata, bytes calldata) external view returns (bool) { return result; }
}

/// @notice Vault native funding: bindDeposit + fundFromDeposit work without
/// any payable call, unlike the EVM-only fundEscrow.
contract SweeftVaultDepositTests is Test {
    SweeftVault internal vault;
    SweeftDepositVaultFactory internal factory;

    address internal buyer = address(0xB0B);
    address internal seller = address(0x5E11E);
    address internal stranger = address(0xCAFE);
    address internal treasury = address(0x7EA5);
    uint256 internal constant AMOUNT = 0.5 ether;

    function setUp() public {
        SweeftOracleRegistry registry = new SweeftOracleRegistry(address(this));
        vault = new SweeftVault(address(registry), "qorechain-diana", 200, treasury);
        factory = new SweeftDepositVaultFactory(address(vault));
        vault.setDepositFactory(address(factory));

        MockKS ks = new MockKS();
        MockPV pv = new MockPV();
        vm.etch(0x0000000000000000000000000000000000000a02, address(ks).code);
        vm.etch(0x0000000000000000000000000000000000000a01, address(pv).code);
        MockKS(0x0000000000000000000000000000000000000a02).setRegistered(buyer, true, true);
        MockPV(0x0000000000000000000000000000000000000a01).setResult(true);
    }

    function _deadline(uint64 offset) internal view returns (uint64) {
        return uint64(block.timestamp + offset);
    }

    function _createUnfunded(uint256 amount) internal returns (uint256 id) {
        vm.prank(buyer);
        id = vault.createEscrow(buyer, seller, _deadline(7 days), amount);
    }

    function _fundBuyersVault(uint256 amount) internal {
        address dv = factory.vaultFor(buyer);
        vm.deal(dv, amount);
        vm.prank(buyer);
        vault.bindDeposit();
    }

    function test_setDepositFactory_onlyDeployer() public {
        vm.prank(stranger);
        vm.expectRevert(SweeftVault.NotDeployer.selector);
        vault.setDepositFactory(address(0x1234));
    }

    function test_bindDeposit_credits_buyer() public {
        address dv = factory.vaultFor(buyer);
        vm.deal(dv, AMOUNT);
        vm.prank(buyer);
        uint256 credited = vault.bindDeposit();
        assertEq(credited, AMOUNT);
        assertEq(vault.depositCredits(buyer), AMOUNT);
    }

    function test_fundFromDeposit_funds_escrow() public {
        uint256 id = _createUnfunded(AMOUNT);
        _fundBuyersVault(AMOUNT);
        vm.prank(buyer);
        vault.fundFromDeposit(id);
        SweeftVault.Escrow memory e = vault.getEscrow(id);
        assertEq(uint8(e.status), uint8(SweeftVault.EscrowStatus.Funded));
        assertEq(vault.depositCredits(buyer), 0);
    }

    function test_fundFromDeposit_reverts_insufficient_credit() public {
        uint256 id = _createUnfunded(2 ether);
        _fundBuyersVault(1 ether);
        vm.prank(buyer);
        vm.expectRevert(SweeftVault.WrongDeposit.selector);
        vault.fundFromDeposit(id);
    }

    function test_fundFromDeposit_wrong_caller_reverts() public {
        uint256 id = _createUnfunded(AMOUNT);
        _fundBuyersVault(AMOUNT);
        vm.prank(stranger);
        vm.expectRevert(SweeftVault.NotBuyer.selector);
        vault.fundFromDeposit(id);
    }

    function test_payable_fundEscrow_still_works() public {
        uint256 id = _createUnfunded(AMOUNT);
        vm.deal(buyer, AMOUNT);
        vm.prank(buyer);
        vault.fundEscrow{value: AMOUNT}(id);
        SweeftVault.Escrow memory e = vault.getEscrow(id);
        assertEq(uint8(e.status), uint8(SweeftVault.EscrowStatus.Funded));
    }
}
