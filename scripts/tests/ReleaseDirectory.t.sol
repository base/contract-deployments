// SPDX-License-Identifier: MIT
pragma solidity 0.8.15;

import {Test} from "forge-std/Test.sol";
import {Vm, VmSafe} from "forge-std/Vm.sol";
import {IOptimismPortal2} from "@base-contracts/interfaces/L1/IOptimismPortal2.sol";
import {AddressAliasHelper} from "@base-contracts/src/vendor/AddressAliasHelper.sol";
import {MultisigScript, Enum} from "@base-contracts/scripts/universal/MultisigScript.sol";
import {Simulation} from "@base-contracts/scripts/universal/Simulation.sol";
import {
    ReleaseDirectoryRegister,
    VerifyReleaseDirectoryRegister,
    Release as RegisterRelease
} from "../script/ReleaseDirectoryRegister.s.sol";
import {ReleaseDirectoryDisable, VerifyReleaseDirectoryDisable} from "../script/ReleaseDirectoryDisable.s.sol";
import {
    ReleaseDirectoryTransferOwnership,
    VerifyReleaseDirectoryTransferOwnership
} from "../script/ReleaseDirectoryTransferOwnership.s.sol";
import {
    ReleaseDirectoryAcceptOwnership,
    VerifyReleaseDirectoryAcceptOwnership
} from "../script/ReleaseDirectoryAcceptOwnership.s.sol";
import {SimulationSafe, SimulationMulticall} from "./SimulationFixtures.sol";

/// @notice Minimal local mock implementing the ReleaseDirectory ABI surface exercised by the standby scripts.
contract MockReleaseDirectory {
    struct Release {
        uint256 chainId;
        address target;
        bytes32 runtimeCodeHash;
        uint64 activationTime;
        bool enabled;
    }

    uint64 public immutable activationDelay;
    address public owner;
    address public pendingOwner;
    mapping(address => Release) internal _releases;

    constructor(address owner_, uint64 activationDelay_) {
        require(owner_ != address(0), "zero owner");
        require(activationDelay_ > 0, "zero delay");
        owner = owner_;
        activationDelay = activationDelay_;
    }

    function register(Release calldata record) external {
        require(msg.sender == owner, "not owner");
        require(record.target != address(0) && record.enabled, "invalid record");
        require(record.activationTime >= block.timestamp + activationDelay, "too early");
        require(record.chainId == block.chainid, "wrong chain");
        require(record.target.code.length > 0 && record.target.codehash == record.runtimeCodeHash, "code mismatch");
        require(_releases[record.target].target == address(0), "exists");
        _releases[record.target] = record;
    }

    function disable(address target) external {
        require(msg.sender == owner, "not owner");
        require(_releases[target].target != address(0), "unknown");
        _releases[target].enabled = false;
    }

    function transferOwnership(address newOwner) external {
        require(msg.sender == owner, "not owner");
        pendingOwner = newOwner;
    }

    function acceptOwnership() external {
        require(msg.sender == pendingOwner, "not pending");
        owner = msg.sender;
        pendingOwner = address(0);
    }

    function isEnabled(address target) external view returns (bool) {
        Release storage r = _releases[target];
        return r.enabled && r.activationTime <= block.timestamp;
    }

    function releaseOf(address target) external view returns (Release memory) {
        return _releases[target];
    }
}

/// @notice Minimal L1 OptimismPortal2 mock enforcing pause, gas floor, and contract-sender aliasing.
contract SimulationPortal {
    event TransactionDeposited(address indexed from, address indexed to, uint256 indexed version, bytes opaqueData);

    bool public paused;
    uint256 public depositCount;
    address public lastFrom;
    address public lastTo;
    uint256 public lastValue;
    uint64 public lastGasLimit;
    bool public lastIsCreation;
    bytes public lastData;

    function setPaused(bool paused_) external {
        paused = paused_;
    }

    function minimumGasLimit(uint64 _byteCount) public pure returns (uint64) {
        return _byteCount * 40 + 21_000;
    }

    function depositTransaction(address _to, uint256 _value, uint64 _gasLimit, bool _isCreation, bytes memory _data)
        external
        payable
    {
        require(!paused, "portal paused");
        require(_gasLimit >= minimumGasLimit(uint64(_data.length)), "gas limit too low");
        address from = msg.sender;
        if (msg.sender != tx.origin) {
            from = AddressAliasHelper.applyL1ToL2Alias(msg.sender);
        }
        depositCount++;
        lastFrom = from;
        lastTo = _to;
        lastValue = _value;
        lastGasLimit = _gasLimit;
        lastIsCreation = _isCreation;
        lastData = _data;
        bytes memory opaqueData = abi.encodePacked(msg.value, _value, _gasLimit, _isCreation, _data);
        emit TransactionDeposited(from, _to, 0, opaqueData);
    }
}

contract DummyReleaseTarget {
    uint256 public immutable tag;

    constructor(uint256 tag_) {
        tag = tag_;
    }
}

contract RegisterHarness is ReleaseDirectoryRegister {
    function calls() external view returns (Call[] memory) {
        return _buildCalls();
    }

    function safe() external view returns (address) {
        return _ownerSafe();
    }

    function checkDepositAccesses(Vm.AccountAccess[] memory accesses) external view {
        _assertDeposit(accesses);
    }

    function _enterL2() internal override returns (bool switched, uint256 previousFork) {
        previousFork = block.chainid;
        vm.chainId(l2ChainId);
        switched = true;
    }

    function _exitL2(bool switched, uint256 previousFork) internal override {
        if (switched) vm.chainId(previousFork);
    }
}

contract DisableHarness is ReleaseDirectoryDisable {
    function calls() external view returns (Call[] memory) {
        return _buildCalls();
    }

    function safe() external view returns (address) {
        return _ownerSafe();
    }

    function _enterL2() internal override returns (bool switched, uint256 previousFork) {
        previousFork = block.chainid;
        vm.chainId(l2ChainId);
        switched = true;
    }

    function _exitL2(bool switched, uint256 previousFork) internal override {
        if (switched) vm.chainId(previousFork);
    }
}

contract TransferOwnershipHarness is ReleaseDirectoryTransferOwnership {
    function calls() external view returns (Call[] memory) {
        return _buildCalls();
    }

    function safe() external view returns (address) {
        return _ownerSafe();
    }

    function _enterL2() internal override returns (bool switched, uint256 previousFork) {
        previousFork = block.chainid;
        vm.chainId(l2ChainId);
        switched = true;
    }

    function _exitL2(bool switched, uint256 previousFork) internal override {
        if (switched) vm.chainId(previousFork);
    }
}

contract AcceptOwnershipHarness is ReleaseDirectoryAcceptOwnership {
    function calls() external view returns (Call[] memory) {
        return _buildCalls();
    }

    function safe() external view returns (address) {
        return _ownerSafe();
    }

    function _enterL2() internal override returns (bool switched, uint256 previousFork) {
        previousFork = block.chainid;
        vm.chainId(l2ChainId);
        switched = true;
    }

    function _exitL2(bool switched, uint256 previousFork) internal override {
        if (switched) vm.chainId(previousFork);
    }
}

contract ReleaseDirectoryTemplatesTest is Test {
    // Matches config/mainnet.env INCIDENT_MULTISIG and its L2 alias.
    address internal constant INCIDENT_SAFE = 0x14536667Cd30e52C0b458BaACcB9faDA7046E056;
    address internal constant EXPECTED_MAINNET_ALIAS = 0x25646667cD30e52c0b458bAAcCB9fAdA7046f167;
    uint256 internal constant L1_CHAIN = 1;
    uint256 internal constant L2_CHAIN = 8453;
    uint64 internal constant ACTIVATION_DELAY = 2 days;
    uint64 internal constant NOW_TS = 1_800_000_000;

    // Canonical method selectors from ReleaseDirectory ABI.
    bytes4 internal constant REGISTER_SELECTOR = 0xb2680555;
    bytes4 internal constant DISABLE_SELECTOR = 0xe6c09edf;
    bytes4 internal constant TRANSFER_OWNERSHIP_SELECTOR = 0xf2fde38b;
    bytes4 internal constant ACCEPT_OWNERSHIP_SELECTOR = 0x79ba5097;

    SimulationPortal internal portal;
    MockReleaseDirectory internal directory;
    DummyReleaseTarget internal target;
    address internal aliasedSafe;

    function setUp() public {
        vm.chainId(L1_CHAIN);
        vm.warp(NOW_TS);
        aliasedSafe = AddressAliasHelper.applyL1ToL2Alias(INCIDENT_SAFE);
        assertEq(aliasedSafe, EXPECTED_MAINNET_ALIAS);

        vm.etch(INCIDENT_SAFE, address(new SimulationSafe()).code);
        vm.etch(0xA8B8CA1d6F0F5Ce63dCEA9121A01b302c5801303, address(new SimulationMulticall()).code);

        portal = new SimulationPortal();
        directory = new MockReleaseDirectory(aliasedSafe, ACTIVATION_DELAY);
        target = new DummyReleaseTarget(1);

        _setBaseEnv();
    }

    function _setBaseEnv() internal {
        vm.setEnv("INCIDENT_MULTISIG", vm.toString(INCIDENT_SAFE));
        vm.setEnv("OPTIMISM_PORTAL", vm.toString(address(portal)));
        vm.setEnv("L2_RPC_URL", "http://127.0.0.1:8545");
        vm.setEnv("L2_CHAIN_ID", vm.toString(L2_CHAIN));
        vm.setEnv("RELEASE_DIRECTORY", vm.toString(address(directory)));
        vm.setEnv("RELEASE_TARGET", vm.toString(address(target)));
        vm.setEnv("RELEASE_RUNTIME_CODE_HASH", vm.toString(address(target).codehash));
        vm.setEnv("ACTIVATION_TIME", vm.toString(uint256(NOW_TS + ACTIVATION_DELAY + 3600)));
        vm.setEnv("EXPECTED_PENDING_OWNER", vm.toString(address(0)));
        vm.setEnv("NEW_OWNER", vm.toString(address(0xCAFE)));
        vm.setEnv("EXPECTED_CURRENT_OWNER", vm.toString(address(0xBEEF)));
        vm.setEnv("SAFE_NONCE", "");
    }

    // -------------------------------------------------------------------------
    // c2: Exact function selectors, args, and L1->L2 deposit/aliasing path
    // -------------------------------------------------------------------------

    function test_registerBuildsExactDepositAndSelector() public {
        _setBaseEnv();
        uint64 activationTime = NOW_TS + ACTIVATION_DELAY + 3600;
        RegisterHarness script = new RegisterHarness();
        assertEq(script.safe(), INCIDENT_SAFE);

        MultisigScript.Call[] memory calls = script.calls();
        assertEq(calls.length, 1);
        assertEq(uint256(calls[0].operation), uint256(Enum.Operation.Call));
        assertEq(calls[0].target, address(portal));
        assertEq(calls[0].value, 0);

        bytes memory expectedL2 = abi.encodeWithSelector(
            REGISTER_SELECTOR,
            RegisterRelease({
                chainId: L2_CHAIN,
                target: address(target),
                runtimeCodeHash: address(target).codehash,
                activationTime: activationTime,
                enabled: true
            })
        );
        bytes memory expectedDeposit =
            abi.encodeCall(IOptimismPortal2.depositTransaction, (address(directory), 0, 250_000, false, expectedL2));
        assertEq(calls[0].data, expectedDeposit);
        assertEq(bytes4(expectedL2), REGISTER_SELECTOR);
    }

    function test_disableBuildsExactDepositAndSelector() public {
        _setBaseEnv();
        DisableHarness script = new DisableHarness();
        assertEq(script.safe(), INCIDENT_SAFE);

        MultisigScript.Call[] memory calls = script.calls();
        assertEq(calls.length, 1);
        assertEq(uint256(calls[0].operation), uint256(Enum.Operation.Call));
        assertEq(calls[0].target, address(portal));
        assertEq(calls[0].value, 0);

        bytes memory expectedL2 = abi.encodeWithSelector(DISABLE_SELECTOR, address(target));
        bytes memory expectedDeposit =
            abi.encodeCall(IOptimismPortal2.depositTransaction, (address(directory), 0, 150_000, false, expectedL2));
        assertEq(calls[0].data, expectedDeposit);
    }

    function test_transferOwnershipBuildsExactDepositAndSelector() public {
        _setBaseEnv();
        TransferOwnershipHarness script = new TransferOwnershipHarness();
        MultisigScript.Call[] memory calls = script.calls();
        assertEq(calls.length, 1);
        assertEq(uint256(calls[0].operation), uint256(Enum.Operation.Call));
        assertEq(calls[0].target, address(portal));
        assertEq(calls[0].value, 0);

        bytes memory expectedL2 = abi.encodeWithSelector(TRANSFER_OWNERSHIP_SELECTOR, address(0xCAFE));
        bytes memory expectedDeposit =
            abi.encodeCall(IOptimismPortal2.depositTransaction, (address(directory), 0, 150_000, false, expectedL2));
        assertEq(calls[0].data, expectedDeposit);
    }

    function test_acceptOwnershipBuildsExactDepositAndSelector() public {
        _setBaseEnv();
        AcceptOwnershipHarness script = new AcceptOwnershipHarness();
        MultisigScript.Call[] memory calls = script.calls();
        assertEq(calls.length, 1);
        assertEq(uint256(calls[0].operation), uint256(Enum.Operation.Call));
        assertEq(calls[0].target, address(portal));
        assertEq(calls[0].value, 0);

        bytes memory expectedL2 = abi.encodeWithSelector(ACCEPT_OWNERSHIP_SELECTOR);
        bytes memory expectedDeposit =
            abi.encodeCall(IOptimismPortal2.depositTransaction, (address(directory), 0, 150_000, false, expectedL2));
        assertEq(calls[0].data, expectedDeposit);
    }

    // -------------------------------------------------------------------------
    // c3: End-to-end L1 Safe + Portal + L2 ReleaseDirectory simulation
    // -------------------------------------------------------------------------

    function test_registerEndToEndSignSimulationAndVerify() public {
        _setBaseEnv();
        uint64 activationTime = NOW_TS + ACTIVATION_DELAY + 3600;
        assertEq(directory.releaseOf(address(target)).target, address(0));
        assertFalse(directory.isEnabled(address(target)));

        // Verify fails before registration.
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryRegister preVerifier = new VerifyReleaseDirectoryRegister();
        vm.expectRevert("stored chain id mismatch");
        preVerifier.run();
        vm.chainId(L1_CHAIN);

        RegisterHarness script = new RegisterHarness();
        script.check();
        script.sign(new address[](0));

        // L1 deposit emitted with aliased Safe as sender.
        assertEq(portal.depositCount(), 1);
        assertEq(portal.lastFrom(), aliasedSafe);
        assertEq(portal.lastTo(), address(directory));
        assertEq(portal.lastValue(), 0);
        assertEq(portal.lastGasLimit(), 250_000);
        assertFalse(portal.lastIsCreation());

        // L2 state updated by aliased replay in _postCheck.
        MockReleaseDirectory.Release memory stored = directory.releaseOf(address(target));
        assertEq(stored.chainId, L2_CHAIN);
        assertEq(stored.target, address(target));
        assertEq(stored.runtimeCodeHash, address(target).codehash);
        assertEq(stored.activationTime, activationTime);
        assertTrue(stored.enabled);
        assertFalse(directory.isEnabled(address(target)));

        // Verify script passes on L2 chain id.
        vm.chainId(L2_CHAIN);
        preVerifier.run();

        // Active at activationTime.
        vm.warp(activationTime);
        assertTrue(directory.isEnabled(address(target)));
    }

    function test_disableEndToEndActiveAndPendingReleases() public {
        _setBaseEnv();
        uint64 activationTime = NOW_TS + ACTIVATION_DELAY + 3600;
        vm.chainId(L2_CHAIN);
        vm.prank(aliasedSafe);
        directory.register(
            MockReleaseDirectory.Release({
                chainId: L2_CHAIN,
                target: address(target),
                runtimeCodeHash: address(target).codehash,
                activationTime: activationTime,
                enabled: true
            })
        );
        vm.chainId(L1_CHAIN);

        // Verify fails before disable.
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryDisable verifier = new VerifyReleaseDirectoryDisable();
        vm.expectRevert("release still enabled");
        verifier.run();
        vm.chainId(L1_CHAIN);

        // Disable while pending (during delay window).
        DisableHarness script = new DisableHarness();
        script.check();
        script.sign(new address[](0));

        assertEq(portal.depositCount(), 1);
        assertEq(portal.lastFrom(), aliasedSafe);
        assertEq(portal.lastTo(), address(directory));

        MockReleaseDirectory.Release memory afterDisable = directory.releaseOf(address(target));
        assertFalse(afterDisable.enabled);
        assertEq(afterDisable.chainId, L2_CHAIN);
        assertEq(afterDisable.target, address(target));
        assertEq(afterDisable.runtimeCodeHash, address(target).codehash);
        assertEq(afterDisable.activationTime, activationTime);
        assertFalse(directory.isEnabled(address(target)));

        vm.chainId(L2_CHAIN);
        verifier.run();
        vm.warp(activationTime);
        assertFalse(directory.isEnabled(address(target)));
    }

    function test_disableActiveReleaseImmediateRevocation() public {
        _setBaseEnv();
        uint64 activationTime = NOW_TS + ACTIVATION_DELAY + 3600;
        vm.chainId(L2_CHAIN);
        vm.prank(aliasedSafe);
        directory.register(
            MockReleaseDirectory.Release({
                chainId: L2_CHAIN,
                target: address(target),
                runtimeCodeHash: address(target).codehash,
                activationTime: activationTime,
                enabled: true
            })
        );
        vm.warp(activationTime + 1);
        assertTrue(directory.isEnabled(address(target)));
        vm.chainId(L1_CHAIN);

        DisableHarness script = new DisableHarness();
        script.sign(new address[](0));
        assertFalse(directory.isEnabled(address(target)));
    }

    function test_transferOwnershipNominateAndCancelEndToEnd() public {
        _setBaseEnv();
        // Verify fails before transfer.
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryTransferOwnership nominateVerifier = new VerifyReleaseDirectoryTransferOwnership();
        vm.expectRevert("pending owner mismatch");
        nominateVerifier.run();
        vm.chainId(L1_CHAIN);

        // Nominate 0xCAFE.
        TransferOwnershipHarness nominate = new TransferOwnershipHarness();
        nominate.check();
        nominate.sign(new address[](0));
        assertEq(portal.lastFrom(), aliasedSafe);
        assertEq(directory.owner(), aliasedSafe);
        assertEq(directory.pendingOwner(), address(0xCAFE));

        vm.chainId(L2_CHAIN);
        nominateVerifier.run();
        vm.chainId(L1_CHAIN);

        // Cancel pending transfer with NEW_OWNER = address(0).
        vm.setEnv("EXPECTED_PENDING_OWNER", vm.toString(address(0xCAFE)));
        vm.setEnv("NEW_OWNER", vm.toString(address(0)));
        TransferOwnershipHarness cancel = new TransferOwnershipHarness();
        cancel.check();
        cancel.sign(new address[](0));
        assertEq(directory.owner(), aliasedSafe);
        assertEq(directory.pendingOwner(), address(0));

        vm.chainId(L2_CHAIN);
        (new VerifyReleaseDirectoryTransferOwnership()).run();
    }

    function test_acceptOwnershipEndToEnd() public {
        _setBaseEnv();
        address priorOwner = address(0xBEEF);
        MockReleaseDirectory handoff = new MockReleaseDirectory(priorOwner, ACTIVATION_DELAY);
        vm.prank(priorOwner);
        handoff.transferOwnership(aliasedSafe);

        vm.setEnv("RELEASE_DIRECTORY", vm.toString(address(handoff)));
        vm.setEnv("EXPECTED_CURRENT_OWNER", vm.toString(priorOwner));

        // Verify fails before acceptance.
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryAcceptOwnership acceptVerifier = new VerifyReleaseDirectoryAcceptOwnership();
        vm.expectRevert("directory owner mismatch");
        acceptVerifier.run();
        vm.chainId(L1_CHAIN);

        AcceptOwnershipHarness script = new AcceptOwnershipHarness();
        script.check();
        script.sign(new address[](0));

        assertEq(portal.lastFrom(), aliasedSafe);
        assertEq(handoff.owner(), aliasedSafe);
        assertEq(handoff.pendingOwner(), address(0));

        vm.chainId(L2_CHAIN);
        acceptVerifier.run();
    }

    // -------------------------------------------------------------------------
    // Input validation and negative guards
    // -------------------------------------------------------------------------

    function test_registerRejectsInvalidPreconditions() public {
        _setBaseEnv();
        // 1. Paused portal.
        portal.setPaused(true);
        RegisterHarness pausedScript = new RegisterHarness();
        vm.expectRevert("optimism portal paused");
        pausedScript.check();
        portal.setPaused(false);

        // 2. Unaliased raw L1 Safe set as L2 owner (critical pitfall).
        MockReleaseDirectory wrongOwnerDir = new MockReleaseDirectory(INCIDENT_SAFE, ACTIVATION_DELAY);
        vm.setEnv("RELEASE_DIRECTORY", vm.toString(address(wrongOwnerDir)));
        RegisterHarness wrongOwnerScript = new RegisterHarness();
        vm.expectRevert("directory owner is not aliased incident multisig");
        wrongOwnerScript.check();
        vm.setEnv("RELEASE_DIRECTORY", vm.toString(address(directory)));

        // 3. Activation too early.
        vm.setEnv("ACTIVATION_TIME", vm.toString(uint256(NOW_TS + ACTIVATION_DELAY - 1)));
        RegisterHarness earlyScript = new RegisterHarness();
        vm.expectRevert("activation time earlier than activation delay");
        earlyScript.check();
        vm.setEnv("ACTIVATION_TIME", vm.toString(uint256(NOW_TS + ACTIVATION_DELAY + 3600)));

        // 4. EIP-7702 delegated EOA rejected.
        address delegatedEoa = address(0x7702);
        bytes memory designator = abi.encodePacked(bytes3(0xef0100), address(target));
        vm.etch(delegatedEoa, designator);
        vm.setEnv("RELEASE_TARGET", vm.toString(delegatedEoa));
        vm.setEnv("RELEASE_RUNTIME_CODE_HASH", vm.toString(delegatedEoa.codehash));
        RegisterHarness eip7702Script = new RegisterHarness();
        vm.expectRevert("release target is an EIP-7702 delegation designator");
        eip7702Script.check();

        // 5. Wrong runtime code hash rejected.
        vm.setEnv("RELEASE_TARGET", vm.toString(address(target)));
        vm.setEnv("RELEASE_RUNTIME_CODE_HASH", vm.toString(bytes32(uint256(1))));
        RegisterHarness badHashScript = new RegisterHarness();
        vm.expectRevert("release runtime code hash mismatch");
        badHashScript.check();
    }

    function test_disableRejectsUnregisteredAndAlreadyDisabled() public {
        _setBaseEnv();
        DisableHarness unregistered = new DisableHarness();
        vm.expectRevert("release not registered");
        unregistered.check();

        // Register then disable.
        vm.chainId(L2_CHAIN);
        vm.startPrank(aliasedSafe);
        directory.register(
            MockReleaseDirectory.Release({
                chainId: L2_CHAIN,
                target: address(target),
                runtimeCodeHash: address(target).codehash,
                activationTime: NOW_TS + ACTIVATION_DELAY + 3600,
                enabled: true
            })
        );
        directory.disable(address(target));
        vm.stopPrank();
        vm.chainId(L1_CHAIN);

        DisableHarness alreadyDisabled = new DisableHarness();
        vm.expectRevert("release already disabled");
        alreadyDisabled.check();
    }

    function test_transferOwnershipRejectsRawL1SafeAndNoOp() public {
        _setBaseEnv();
        vm.setEnv("NEW_OWNER", vm.toString(INCIDENT_SAFE));
        TransferOwnershipHarness rawL1 = new TransferOwnershipHarness();
        vm.expectRevert("new owner cannot be unaliased L1 incident multisig");
        rawL1.check();

        vm.setEnv("NEW_OWNER", vm.toString(aliasedSafe));
        TransferOwnershipHarness selfTransfer = new TransferOwnershipHarness();
        vm.expectRevert("new owner is already current owner");
        selfTransfer.check();

        vm.setEnv("NEW_OWNER", vm.toString(address(0)));
        TransferOwnershipHarness noOp = new TransferOwnershipHarness();
        vm.expectRevert("new owner matches expected pending owner");
        noOp.check();
    }

    function test_acceptOwnershipRejectsNonPendingAliasedSafe() public {
        _setBaseEnv();
        vm.setEnv("EXPECTED_CURRENT_OWNER", vm.toString(aliasedSafe));
        AcceptOwnershipHarness alreadyOwner = new AcceptOwnershipHarness();
        vm.expectRevert("aliased incident multisig is already owner");
        alreadyOwner.check();

        address priorOwner = address(0xBEEF);
        MockReleaseDirectory otherDir = new MockReleaseDirectory(priorOwner, ACTIVATION_DELAY);
        vm.setEnv("RELEASE_DIRECTORY", vm.toString(address(otherDir)));
        vm.setEnv("EXPECTED_CURRENT_OWNER", vm.toString(priorOwner));
        AcceptOwnershipHarness notPending = new AcceptOwnershipHarness();
        vm.expectRevert("pending owner is not aliased incident multisig");
        notPending.check();
    }

    function test_assertDepositRejectsMissingRevertedWrongSenderAndWrongCalldata() public {
        _setBaseEnv();
        RegisterHarness script = new RegisterHarness();
        MultisigScript.Call[] memory calls = script.calls();

        // Missing deposit.
        Vm.AccountAccess[] memory empty = new Vm.AccountAccess[](0);
        vm.expectRevert("unexpected deposit count");
        script.checkDepositAccesses(empty);

        // Wrong accessor (not Incident Multisig).
        Vm.AccountAccess[] memory wrongSender = new Vm.AccountAccess[](1);
        wrongSender[0].kind = VmSafe.AccountAccessKind.Call;
        wrongSender[0].account = address(portal);
        wrongSender[0].accessor = address(0xBAD);
        wrongSender[0].data = calls[0].data;
        vm.expectRevert("deposit not sent by incident multisig");
        script.checkDepositAccesses(wrongSender);

        // Reverted deposit.
        Vm.AccountAccess[] memory revertedDeposit = new Vm.AccountAccess[](1);
        revertedDeposit[0].kind = VmSafe.AccountAccessKind.Call;
        revertedDeposit[0].account = address(portal);
        revertedDeposit[0].accessor = INCIDENT_SAFE;
        revertedDeposit[0].reverted = true;
        revertedDeposit[0].data = calls[0].data;
        vm.expectRevert("deposit reverted");
        script.checkDepositAccesses(revertedDeposit);

        // Wrong calldata.
        Vm.AccountAccess[] memory wrongCalldata = new Vm.AccountAccess[](1);
        wrongCalldata[0].kind = VmSafe.AccountAccessKind.Call;
        wrongCalldata[0].account = address(portal);
        wrongCalldata[0].accessor = INCIDENT_SAFE;
        wrongCalldata[0].data =
            abi.encodeCall(IOptimismPortal2.depositTransaction, (address(directory), 0, 250_000, false, hex"deadbeef"));
        vm.expectRevert("deposit calldata mismatch");
        script.checkDepositAccesses(wrongCalldata);
    }

    function test_safeNonceOverrideUsesConfiguredNonceInDataToSign() public {
        _setBaseEnv();
        vm.setEnv("SAFE_NONCE", "7");
        RegisterHarness script = new RegisterHarness();
        MultisigScript.Call[] memory calls = script.calls();

        bytes memory expectedData = SimulationSafe(INCIDENT_SAFE)
            .encodeTransactionData(
                calls[0].target, calls[0].value, calls[0].data, calls[0].operation, 0, 0, 0, address(0), address(0), 7
            );

        vm.recordLogs();
        script.sign(new address[](0));
        bytes memory emitted = _extractDataToSign(vm.getRecordedLogs());
        vm.setEnv("SAFE_NONCE", "");

        assertEq(emitted, expectedData);
    }

    function _extractDataToSign(Vm.Log[] memory logs) internal pure returns (bytes memory) {
        bytes32 topic = keccak256("DataToSign(bytes)");
        for (uint256 i; i < logs.length; i++) {
            if (logs[i].topics.length > 0 && logs[i].topics[0] == topic) {
                return abi.decode(logs[i].data, (bytes));
            }
        }
        revert("DataToSign event not found");
    }
}
