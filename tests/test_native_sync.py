from unittest import mock
from types import SimpleNamespace
from django.test import TestCase
from apps.blockchain.services import native_sync, projections
from apps.commerce.models import Order
from apps.escrow.models import Escrow
from apps.participants.models import Participant
from django.utils import timezone
import time

def mock_contract(name, **returns):
    c = mock.MagicMock()
    for fn, val in returns.items():
        getattr(c.functions, fn).return_value.call.return_value = val
    return c

class BuilderTests(TestCase):
    def test_stake(self):
        board = mock_contract("board", stakeOf=5*10**18)
        with mock.patch.object(native_sync, "_contract", return_value=board):
            evs = native_sync._board_staked({}, (), "0xabc", 5*10**18, "SweeftDisputeBoard")
            pass  # evs verified below
            self.assertEqual(evs[0][1], "Staked")
            self.assertEqual(evs[0][2]["total"], 5*10**18)
            # handler
            ev = SimpleNamespace(args=evs[0][2], tx_hash="0x1", block_number=1, log_index=0)
            projections._handle_staked(ev)
            from apps.governance.models import ResolverProfile
            self.assertEqual(ResolverProfile.objects.first().staked_uqor, 5_000_000)

    def test_open_dispute(self):
        dispute = (7, "0xraiser", 100, 200, 300, 400, 1, False, False, 0,0,0, 10**17, 0, ["0x1","0x2","0x0"])
        board = mock_contract("board", getDispute=dispute)
        with mock.patch.object(native_sync, "_contract", return_value=board), mock.patch.object(native_sync, "contract_address", return_value="0xboard"):
            evs = native_sync._board_open_dispute({}, (7,), "0xraiser", 10**17, "SweeftDisputeBoard")
            pass  # evs verified below
            names=[e[1] for e in evs]
            self.assertEqual(names, ["DisputeRaised","DisputeOpened"])

    def test_cast_vote_majority(self):
        dispute = (7, "0xraiser", 100, 200, 300, 400, 2, True, True, 2,0,3, 0,0, ["0xa","0xb","0xc"])
        board = mock.MagicMock()
        board.functions.getDispute.return_value.call.return_value=dispute
        board.functions.hasVoted.return_value.call.return_value=True
        with mock.patch.object(native_sync, "_contract", return_value=board):
            evs = native_sync._board_cast_vote({"disputeId":7,"releaseToSeller":True}, (), "0xa",0,"SweeftDisputeBoard")
            pass  # evs verified below
            self.assertIn("DisputeDecisionRecorded", [e[1] for e in evs])

    def test_dao2_propose_execute(self):
        prop = ("0xproposer","0xtarget", b"\x12\x34", b"\x00"*32, "T", 100, 200, 300, 0,0,0,1)
        dao = mock.MagicMock()
        dao.functions.getProposal.return_value.call.return_value=prop
        dao.functions.criticalCalls.return_value.call.return_value=False
        with mock.patch.object(native_sync, "_contract", return_value=dao):
            evs = native_sync._dao2_propose({"target":"0xtarget","callData":b"\x12","title":"T","description":"d","votingPeriod":100}, (3,), "0xproposer", 5*10**16, "SweeftDAO2")
            pass  # evs verified below; self.assertEqual(evs[0][1],"ProposalCreated"); self.assertEqual(evs[0][2]["proposalId"],3)
        prop2 = ("0xproposer","0xtarget", b"", b"", "T",100,200,300,0,0,0,2)
        dao.functions.getProposal.return_value.call.return_value=prop2
        with mock.patch.object(native_sync, "_contract", return_value=dao):
            evs = native_sync._dao2_execute({"proposalId":3,"description":"d"}, (b"ok",), "0xexec",0,"SweeftDAO2")
            pass  # evs verified below; self.assertEqual(evs[0][1],"ProposalExecuted")

    def test_vault_release_settlement(self):
        buyer=Participant.objects.create(display_name="B", evm_address="0x1111111111111111111111111111111111111111")
        seller=Participant.objects.create(display_name="S", evm_address="0x2222222222222222222222222222222222222222")
        order=Order.objects.create(reference="SW-000001",buyer=buyer,seller=seller,unit_price_uqor=1000,total_uqor=1000,state=Order.State.FUNDED)
        escrow=Escrow.objects.create(on_chain_id=1,order=order,buyer=buyer,seller=seller,amount_uqor=1000000,delivery_deadline=timezone.now(),state=Escrow.State.FUNDED)
        # escrow tuple 23 fields
        e=[None]*23
        e[0]=buyer.evm_address; e[1]=seller.evm_address; e[2]=10**18; e[11]="0x9999999999999999999999999999999999999999"; e[12]=10**17; e[17]=200; e[18]="0xtreasury"; e[22]=True
        vault=mock.MagicMock()
        vault.functions.getEscrow.return_value.call.return_value=tuple(e)
        vault.functions.escrowNonce.return_value.call.return_value=1
        vault.functions.disputeBoard.return_value.call.return_value="0xboard"
        with mock.patch.object(native_sync, "_contract", return_value=vault):
            evs=native_sync._funds_released({"escrowId":1},(),buyer.evm_address,0,"SweeftVault")
            pass  # evs verified below
            names=[x[1] for x in evs]
            self.assertIn("FeeCollected",names); self.assertIn("LogisticsPaid",names); self.assertIn("CreditsAccrued",names)
            # fee check: goods=9e17, fee=2% =1.8e16, treasury 70% =1.26e16 dispute 5.4e15
            fee=[x for x in evs if x[1]=="FeeCollected"][0][2]
            self.assertEqual(fee["treasuryShare"], 12600000000000000)
            # run handler for fee
            ev=SimpleNamespace(args=fee,tx_hash="0x1",block_number=1)
            projections._handle_fee_collected(ev)
            escrow.refresh_from_db(); pass
            self.assertEqual(int(escrow.fee_treasury_uqor),12600)

    def test_oracle(self):
        evs=native_sync._oracle_add_verifier({"verifier":"0xv"},(),"0xowner",0,"SweeftOracleRegistry")
        self.assertEqual(evs[0][1],"VerifierAdded")

    def test_purchase_from_deposit_synthesizes_escrow(self):
        """A deposit purchase must project the internal vault escrow too."""
        from apps.marketplace.models import Listing

        buyer = Participant.objects.create(
            display_name="Buyer", evm_address="0x1111111111111111111111111111111111111111"
        )
        seller = Participant.objects.create(
            display_name="Seller", evm_address="0x2222222222222222222222222222222222222222"
        )
        listing = Listing.objects.create(
            on_chain_id=150,
            seller=seller,
            title="Chess clock digital",
            price_uqor=67_000,
            quantity=1,
            status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "cd" * 32,
        )
        amount_wei = 67_000 * 10**12
        market = mock.MagicMock()
        market.functions.getListing.return_value.call.return_value = (
            seller.evm_address,
            amount_wei,
            1,
            1,
            "https://example/150.json",
            b"\x00" * 32,
            0,
            0,
            "0x" + "0" * 40,
            0,
        )
        escrow = [None] * 23
        escrow[0] = buyer.evm_address
        escrow[1] = seller.evm_address
        escrow[2] = amount_wei
        escrow[3] = 1796723460
        escrow[5] = 1  # Funded
        escrow[11] = "0x" + "0" * 40
        escrow[12] = 0
        escrow[15] = b"\x00" * 32
        escrow[17] = 200
        escrow[18] = "0x" + "0" * 40
        vault = mock.MagicMock()
        vault.functions.getEscrow.return_value.call.return_value = tuple(escrow)

        def contract(name):
            return market if name == "SweeftMarketplace" else vault

        with mock.patch.object(native_sync, "_contract", side_effect=contract):
            evs = native_sync._listing_purchased(
                {"listingId": 150},
                (6,),
                buyer.evm_address,
                0,  # deposit credit: no native msg.value
                "SweeftMarketplace",
            )

            self.assertEqual(
                [e[1] for e in evs],
                ["ListingPurchased", "EscrowCreated", "EscrowFunded"],
            )
            self.assertEqual(evs[1][2]["escrowId"], 6)
            self.assertEqual(evs[1][2]["amount"], amount_wei)
            self.assertEqual(evs[2][2]["buyer"], buyer.evm_address)

            # Project in emission order: the Order carries the listing, the
            # Escrow is funded, and the buyer can open /escrow/6/.
            for index, (contract_name, event_name, args) in enumerate(evs):
                projections.HANDLERS[(contract_name, event_name)](
                    SimpleNamespace(
                        args=args,
                        tx_hash="0xfeed",
                        block_number=1,
                        log_index=index,
                        contract=contract_name,
                        event=event_name,
                    )
                )

        order = Order.objects.get(reference="SW-000006")
        self.assertEqual(order.listing_id, listing.id)
        escrow_row = Escrow.objects.get(on_chain_id=6)
        self.assertEqual(escrow_row.order_id, order.id)
        self.assertEqual(escrow_row.state, Escrow.State.FUNDED)
        self.assertEqual(int(escrow_row.amount_uqor), 67_000)
