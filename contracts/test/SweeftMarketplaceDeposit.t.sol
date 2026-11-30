// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { SweeftVault } from "../src/SweeftVault.sol";
import { SweeftMarketplace } from "../src/SweeftMarketplace.sol";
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

/// @notice Marketplace FromDeposit sales: deposit funding lands in the
///         marketplace ledger, then escapes untouched through the Vault escrow.
contract SweeftMarketplaceDepositTests is Test {
    SweeftVault internal vault;
    SweeftMarketplace internal market;
    SweeftDepositVaultFactory internal factory;

    address internal seller = address(0x5E11E);
    address internal buyer = address(0xB0B);
    address internal stranger = address(0xCAFE);
    bytes32 internal constant META_HASH = keccak256("metadata");
    string internal constant META_URI = "https://sweeft.local/metadata/0.json";

    function setUp() public {
        SweeftOracleRegistry registry = new SweeftOracleRegistry(address(this));
        vault = new SweeftVault(address(registry), "qorechain-diana", 200, address(0x7EA5));
        market = new SweeftMarketplace(address(vault));
        vault.setMarketplace(address(market));
        factory = new SweeftDepositVaultFactory(address(market));
        market.setDepositFactory(address(factory));

        MockKS ks = new MockKS();
        MockPV pv = new MockPV();
        vm.etch(0x0000000000000000000000000000000000000a02, address(ks).code);
        vm.etch(0x0000000000000000000000000000000000000a01, address(pv).code);
        MockKS(0x0000000000000000000000000000000000000a02).setRegistered(buyer, true, true);
        MockPV(0x0000000000000000000000000000000000000a01).setResult(true);

        vm.deal(buyer, 10 ether);
    }

    function _deadline(uint64 offset) internal view returns (uint64) {
        return uint64(block.timestamp + offset);
    }

    function _fundBuyersVault(uint256 amount) internal {
        vm.deal(factory.vaultOf(buyer) == address(0) ? factory.vaultFor(buyer) : factory.vaultOf(buyer), amount);
        vm.prank(buyer);
        assertEq(market.bindDeposit(), amount);
        assertEq(market.depositCredits(buyer), amount);
    }

    function test_setDepositFactory_onlyDeployer() public {
        vm.prank(stranger);
        vm.expectRevert(SweeftMarketplace.NotDeployer.selector);
        market.setDepositFactory(address(0x1234));
    }

    function test_bindDeposit_credits_buyer() public {
        address dv = factory.vaultFor(buyer);
        vm.deal(dv, 2 ether);
        vm.prank(buyer);
        uint256 credited = market.bindDeposit();
        assertEq(credited, 2 ether);
        assertEq(market.depositCredits(buyer), 2 ether);
        assertEq(address(market).balance, 2 ether);
    }

    function test_purchaseFromDeposit_creates_escrow() public {
        vm.prank(seller);
        uint256 id = market.createListing(1 ether, 3, META_URI, META_HASH);
        _fundBuyersVault(3 ether);
        vm.prank(buyer);
        uint256 escrowId = market.purchaseFromDeposit(id, _deadline(7 days), 1 ether, META_HASH);
        assertEq(uint8(market.getListing(id).status), uint8(SweeftMarketplace.ListingStatus.Active)); // qty 3 -> 2
        assertEq(market.depositCredits(buyer), 2 ether);
        SweeftVault.Escrow memory escrow = vault.getEscrow(escrowId);
        assertEq(escrow.buyer, buyer);
        assertEq(escrow.seller, seller);
    }

    function test_purchaseFromDeposit_last_quantity_sells_out() public {
        vm.prank(seller);
        uint256 id = market.createListing(1 ether, 1, META_URI, META_HASH);
        _fundBuyersVault(1 ether);
        vm.prank(buyer);
        market.purchaseFromDeposit(id, _deadline(7 days), 1 ether, META_HASH);
        assertEq(uint8(market.getListing(id).status), uint8(SweeftMarketplace.ListingStatus.Sold));
    }

    function test_purchaseFromDeposit_reverts_beyond_credit() public {
        vm.prank(seller);
        uint256 id = market.createListing(3 ether, 1, META_URI, META_HASH);
        _fundBuyersVault(1 ether); // only 1 of 3 credited
        vm.prank(buyer);
        vm.expectRevert(SweeftMarketplace.WrongPayment.selector);
        market.purchaseFromDeposit(id, _deadline(7 days), 3 ether, META_HASH);
    }

    function test_stranger_cannot_bind_anothers_vault() public {
        address dv = factory.vaultFor(buyer);
        vm.deal(dv, 2 ether);
        vm.prank(stranger);
        vm.expectRevert();
        market.bindDeposit();
        assertEq(market.depositCredits(stranger), 0);
        assertEq(market.depositCredits(buyer), 0);
        assertEq(dv.balance, 2 ether);
    }

    function test_payable_purchase_path_still_works() public {
        vm.prank(seller);
        uint256 id = market.createListing(1 ether, 1, META_URI, META_HASH);
        vm.deal(buyer, 1 ether);
        vm.prank(buyer);
        market.purchase{value: 1 ether}(id, _deadline(7 days), 1 ether, META_HASH);
        assertEq(uint8(market.getListing(id).status), uint8(SweeftMarketplace.ListingStatus.Sold));
    }
}
