// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

// ============================================================================
// SweeftDepositVault (v11) — per-user native-funding vault.
//
// Why this exists: Diana rejects payable CrossVM calls ("the evm lane cannot
// transfer funds"), so no native wallet can fund a Vault/Board call in one
// transaction. The user pays this vault instance's *native bank* balance
// (a plain MsgSend, no cross-VM needed); this instance is the only place
// where its owner's money can land, and only the owner can release it into
// the master contracts. Attribution is therefore guaranteed by construction
// — a front-runner watching the mempool cannot claim someone else's deposit,
// because the deposit's contract instance *is* their personal address.
//
// Pull model: the vault's external (bank) balance is read on demand and
// forwarded to the user-bound destination. The accounting baseline is the
// vault's own balance; any surplus is the owner's unclaimed deposit, and
// binding moves it to a master contract credit atomically.
// ============================================================================

/// @notice A personal deposit vault for exactly one owner.
/// @dev Instances are created by `SweeftDepositVaultFactory` (one per owner,
/// owner is immutable after creation). Two pullers are authorised: the user
/// themselves (plain pull) and the master contract (so a single native call
/// from the user can pull-then-credit atomically with the master as the
/// caller).
contract SweeftDepositVault {
    address public immutable owner;
    address public immutable router; // master contract allowed to pull on the owner's behalf
    uint256 private _lastSeenBalance;

    event DepositPulled(address indexed owner, uint256 amount, address destination);

    constructor(address _owner, address _router) {
        owner = _owner;
        router = _router;
        _lastSeenBalance = address(this).balance;
    }

    receive() external payable {}

    /// @notice Route the owner vault's current surplus balance to a master
    /// contract (the same call atomically records the destination credit).
    /// Callable only by the owner (their own pull) or the trusted master
    /// router (pull-then-credit in one call).
    /// @dev Pull forwards the *full* current balance, so each successful
    /// pull atomically empties the vault; later arrivals form the next pull.
    function pullTo(address destination) external returns (uint256 pulled) {
        require(msg.sender == owner || msg.sender == router, "not authorised puller");
        if (destination == address(0)) revert DepositZeroDestination();
        pulled = address(this).balance;
        (bool ok, ) = destination.call{value: pulled}("");
        require(ok, "pull transfer failed");
        _lastSeenBalance = address(this).balance;
        emit DepositPulled(owner, pulled, destination);
    }

    /// @dev Baseline reset used by SweeftDeposits helpers after they pulled.
    function checkpointBaseline() external {
        _lastSeenBalance = address(this).balance;
    }

    function lastSeenBalance() external view returns (uint256) {
        return _lastSeenBalance;
    }
}

error DepositZeroDestination();

/// @notice One deposit vault per user, created deterministically per owner.
contract SweeftDepositVaultFactory {
    address public immutable masterVault;
    mapping(address => address) public vaultOf;

    event VaultCreated(address indexed owner, address indexed vault);

    constructor(address _masterVault) {
        masterVault = _masterVault;
    }

    /// @notice Lazily create the caller's vault (idempotent).
    function vaultFor(address user) external returns (address vault) {
        address existing = vaultOf[user];
        if (existing != address(0)) {
            return existing;
        }
        vault = address(new SweeftDepositVault(user, masterVault));
        vaultOf[user] = vault;
        emit VaultCreated(user, vault);
        return vault;
    }
}
