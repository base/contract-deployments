// SPDX-License-Identifier: MIT
pragma solidity 0.8.15;

import {Vm, VmSafe} from "forge-std/Vm.sol";
import {Script} from "forge-std/Script.sol";
import {IOptimismPortal2} from "@base-contracts/interfaces/L1/IOptimismPortal2.sol";
import {AddressAliasHelper} from "@base-contracts/src/vendor/AddressAliasHelper.sol";
import {MultisigScript, Enum} from "@base-contracts/scripts/universal/MultisigScript.sol";
import {Simulation} from "@base-contracts/scripts/universal/Simulation.sol";

struct Release {
    uint256 chainId;
    address target;
    bytes32 runtimeCodeHash;
    uint64 activationTime;
    bool enabled;
}

interface IReleaseDirectory {
    function owner() external view returns (address);
    function pendingOwner() external view returns (address);
    function activationDelay() external view returns (uint64);
    function isEnabled(address target) external view returns (bool);
    function releaseOf(address target) external view returns (Release memory);
    function disable(address target) external;
}

/// @notice Immediately and permanently disables a registered release (active or pending) in an L2 ReleaseDirectory
///         via an L1 OptimismPortal2 deposit transaction executed by the Incident Multisig.
/// @dev L1 simulation cannot execute L2 deposits directly, so `_postCheck` verifies the L1 deposit access and replays
///      the call on an L2 fork as the aliased multisig address.
contract ReleaseDirectoryDisable is MultisigScript {
    uint64 internal constant L2_GAS_LIMIT = 150_000;

    address internal immutable ownerSafe;
    address internal immutable aliasedOwner;
    address internal immutable optimismPortal;
    address internal immutable releaseDirectory;
    address internal immutable releaseTarget;
    uint256 internal immutable l2ChainId;
    string internal l2RpcUrl;

    constructor() {
        ownerSafe = vm.envAddress("INCIDENT_MULTISIG");
        optimismPortal = vm.envAddress("OPTIMISM_PORTAL");
        releaseDirectory = vm.envAddress("RELEASE_DIRECTORY");
        releaseTarget = vm.envAddress("RELEASE_TARGET");
        l2ChainId = vm.envUint("L2_CHAIN_ID");
        l2RpcUrl = vm.envString("L2_RPC_URL");

        require(ownerSafe != address(0), "incident multisig unset");
        require(optimismPortal != address(0), "optimism portal unset");
        require(releaseDirectory != address(0), "release directory unset");
        require(releaseTarget != address(0), "release target unset");
        require(l2ChainId != 0, "L2 chain id unset");
        require(bytes(l2RpcUrl).length != 0, "L2_RPC_URL unset");

        aliasedOwner = AddressAliasHelper.applyL1ToL2Alias(ownerSafe);
    }

    function check() external {
        _preCheckL1();
        (bool switched, uint256 previousFork) = _enterL2();
        _preCheckL2();
        _exitL2(switched, previousFork);
    }

    function _buildCalls() internal view override returns (Call[] memory calls) {
        _preCheckL1();
        calls = new Call[](1);
        calls[0] = Call({operation: Enum.Operation.Call, target: optimismPortal, data: _depositCalldata(), value: 0});
    }

    function _preCheckL1() internal view {
        require(ownerSafe.code.length != 0, "incident multisig has no code");
        require(optimismPortal.code.length != 0, "optimism portal has no code");
        IOptimismPortal2 portal = IOptimismPortal2(payable(optimismPortal));
        require(!portal.paused(), "optimism portal paused");
        bytes memory l2Data = _l2Calldata();
        require(L2_GAS_LIMIT >= portal.minimumGasLimit(uint64(l2Data.length)), "L2 gas limit below portal minimum");
    }

    function _preCheckL2() internal view {
        require(block.chainid == l2ChainId, "L2 chain id mismatch");
        require(releaseDirectory.code.length != 0, "release directory has no code");

        IReleaseDirectory dir = IReleaseDirectory(releaseDirectory);
        require(dir.activationDelay() > 0, "invalid release directory");
        require(dir.owner() == aliasedOwner, "directory owner is not aliased incident multisig");

        Release memory existing = dir.releaseOf(releaseTarget);
        require(existing.target == releaseTarget, "release not registered");
        require(existing.enabled, "release already disabled");
    }

    function _postCheck(Vm.AccountAccess[] memory accesses, Simulation.Payload memory) internal override {
        _assertDeposit(accesses);
        _replayAndAssertL2();
    }

    function _assertDeposit(Vm.AccountAccess[] memory accesses) internal view {
        bytes memory expectedData = _depositCalldata();
        bytes32 expectedHash = keccak256(expectedData);
        bytes4 depositSelector = IOptimismPortal2.depositTransaction.selector;
        uint256 deposits;
        for (uint256 i; i < accesses.length; i++) {
            Vm.AccountAccess memory access = accesses[i];
            if (access.kind != VmSafe.AccountAccessKind.Call || access.account != optimismPortal) continue;
            if (access.data.length < 4 || bytes4(access.data) != depositSelector) continue;
            require(access.accessor == ownerSafe, "deposit not sent by incident multisig");
            require(access.value == 0, "unexpected deposit ETH value");
            require(!access.reverted, "deposit reverted");
            require(keccak256(access.data) == expectedHash, "deposit calldata mismatch");
            deposits++;
        }
        require(deposits == 1, "unexpected deposit count");
    }

    function _replayAndAssertL2() internal {
        (bool switched, uint256 previousFork) = _enterL2();
        _preCheckL2();

        IReleaseDirectory dir = IReleaseDirectory(releaseDirectory);
        Release memory before = dir.releaseOf(releaseTarget);
        address beforePendingOwner = dir.pendingOwner();

        bytes memory l2Data = _l2Calldata();
        vm.prank(aliasedOwner);
        (bool success,) = releaseDirectory.call{gas: _replayGasLimit(l2Data)}(l2Data);
        require(success, "L2 disable reverted");

        Release memory afterRecord = dir.releaseOf(releaseTarget);
        require(!afterRecord.enabled, "release still enabled");
        require(!dir.isEnabled(releaseTarget), "isEnabled still true");
        require(afterRecord.chainId == before.chainId, "stored chain id changed");
        require(afterRecord.target == before.target, "stored target changed");
        require(afterRecord.runtimeCodeHash == before.runtimeCodeHash, "stored runtime code hash changed");
        require(afterRecord.activationTime == before.activationTime, "stored activation time changed");
        require(dir.owner() == aliasedOwner, "directory owner changed");
        require(dir.pendingOwner() == beforePendingOwner, "directory pending owner changed");

        _exitL2(switched, previousFork);
    }

    function _l2Calldata() internal view returns (bytes memory) {
        return abi.encodeCall(IReleaseDirectory.disable, (releaseTarget));
    }

    function _replayGasLimit(bytes memory l2Data) internal pure returns (uint64) {
        uint64 intrinsic = 21_000 + uint64(l2Data.length) * 16;
        require(L2_GAS_LIMIT > intrinsic, "L2 gas limit below intrinsic gas");
        return L2_GAS_LIMIT - intrinsic;
    }

    function _depositCalldata() internal view returns (bytes memory) {
        return
            abi.encodeCall(
                IOptimismPortal2.depositTransaction, (releaseDirectory, 0, L2_GAS_LIMIT, false, _l2Calldata())
            );
    }

    function _enterL2() internal virtual returns (bool switched, uint256 previousFork) {
        previousFork = vm.activeFork();
        vm.createSelectFork(l2RpcUrl);
        switched = true;
    }

    function _exitL2(bool switched, uint256 previousFork) internal virtual {
        if (switched) vm.selectFork(previousFork);
    }

    function _ownerSafe() internal view override returns (address) {
        return ownerSafe;
    }
}

/// @notice Post-execution L2 verifier run against `L2_RPC_URL` after the L1 deposit is derived on L2.
contract VerifyReleaseDirectoryDisable is Script {
    address internal immutable expectedOwner;
    IReleaseDirectory internal immutable directory;
    address internal immutable releaseTarget;
    uint256 internal immutable l2ChainId;

    constructor() {
        address ownerSafe = vm.envAddress("INCIDENT_MULTISIG");
        address directoryAddr = vm.envAddress("RELEASE_DIRECTORY");
        releaseTarget = vm.envAddress("RELEASE_TARGET");
        l2ChainId = vm.envUint("L2_CHAIN_ID");

        require(ownerSafe != address(0), "incident multisig unset");
        require(directoryAddr != address(0), "release directory unset");
        require(releaseTarget != address(0), "release target unset");
        require(l2ChainId != 0, "L2 chain id unset");

        expectedOwner = AddressAliasHelper.applyL1ToL2Alias(ownerSafe);
        directory = IReleaseDirectory(directoryAddr);
    }

    function run() external view {
        require(block.chainid == l2ChainId, "L2 chain id mismatch");
        require(directory.owner() == expectedOwner, "directory owner mismatch");
        Release memory stored = directory.releaseOf(releaseTarget);
        require(stored.target == releaseTarget, "release not registered");
        require(!stored.enabled, "release still enabled");
        require(!directory.isEnabled(releaseTarget), "isEnabled still true");
    }
}
