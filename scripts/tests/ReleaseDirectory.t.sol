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
    bool public clearPendingOwnerOnAction;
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
        if (clearPendingOwnerOnAction) {
            pendingOwner = address(0);
        }
    }

    function disable(address target) external {
        require(msg.sender == owner, "not owner");
        require(_releases[target].target != address(0), "unknown");
        _releases[target].enabled = false;
        if (clearPendingOwnerOnAction) {
            pendingOwner = address(0);
        }
    }

    function setOwner(address owner_) external {
        owner = owner_;
    }

    function setPendingOwner(address pendingOwner_) external {
        pendingOwner = pendingOwner_;
    }

    function setClearPendingOwnerOnAction(bool enabled_) external {
        clearPendingOwnerOnAction = enabled_;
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
        vm.setEnv("SAFE_NONCE", "");
    }

    function test_exportValidationFixture() public {
        if (!vm.envOr("EXPORT_VALIDATION_FIXTURE", false)) {
            vm.skip(true);
            return;
        }
        bool isDisable = keccak256(bytes(vm.envString("FIXTURE_RELEASE_DIRECTORY_OP"))) == keccak256(bytes("disable"));
        address configuredSafe = vm.envAddress("FIXTURE_INCIDENT_MULTISIG");
        address configuredPortal = vm.envAddress("FIXTURE_OPTIMISM_PORTAL");
        uint256 configuredL2Chain = vm.envUint("FIXTURE_L2_CHAIN_ID");
        address configuredDirectory = vm.envAddress("FIXTURE_RELEASE_DIRECTORY");
        address configuredTarget = vm.envAddress("FIXTURE_RELEASE_TARGET");
        address expectedAlias = AddressAliasHelper.applyL1ToL2Alias(configuredSafe);

        vm.etch(configuredSafe, address(new SimulationSafe()).code);
        vm.etch(configuredPortal, address(portal).code);
        vm.etch(configuredDirectory, address(directory).code);
        MockReleaseDirectory(configuredDirectory).setOwner(expectedAlias);
        vm.etch(configuredTarget, hex"600160005260206000f3");

        vm.setEnv("INCIDENT_MULTISIG", vm.toString(configuredSafe));
        vm.setEnv("OPTIMISM_PORTAL", vm.toString(configuredPortal));
        vm.setEnv("L2_RPC_URL", "http://127.0.0.1:8545");
        vm.setEnv("L2_CHAIN_ID", vm.toString(configuredL2Chain));
        vm.setEnv("RELEASE_DIRECTORY", vm.toString(configuredDirectory));
        vm.setEnv("RELEASE_TARGET", vm.toString(configuredTarget));
        vm.setEnv("SAFE_NONCE", "");

        MultisigScript.Call[] memory calls;
        address ownerSafe;
        if (isDisable) {
            vm.chainId(configuredL2Chain);
            vm.prank(expectedAlias);
            MockReleaseDirectory(configuredDirectory)
                .register(
                    MockReleaseDirectory.Release({
                        chainId: configuredL2Chain,
                        target: configuredTarget,
                        runtimeCodeHash: configuredTarget.codehash,
                        activationTime: NOW_TS + ACTIVATION_DELAY + 3600,
                        enabled: true
                    })
                );
            vm.chainId(L1_CHAIN);

            DisableHarness script = new DisableHarness();
            calls = script.calls();
            ownerSafe = script.safe();
            vm.prank(vm.envOr("FIXTURE_SENDER", address(this)));
            script.sign(new address[](0));
            assertFalse(MockReleaseDirectory(configuredDirectory).releaseOf(configuredTarget).enabled);
        } else {
            vm.setEnv("RELEASE_RUNTIME_CODE_HASH", vm.toString(vm.envBytes32("FIXTURE_RELEASE_RUNTIME_CODE_HASH")));
            vm.setEnv("ACTIVATION_TIME", vm.toString(vm.envUint("FIXTURE_ACTIVATION_TIME")));

            RegisterHarness script = new RegisterHarness();
            calls = script.calls();
            ownerSafe = script.safe();
            vm.prank(vm.envOr("FIXTURE_SENDER", address(this)));
            script.sign(new address[](0));
            assertTrue(MockReleaseDirectory(configuredDirectory).releaseOf(configuredTarget).enabled);
        }

        assertEq(calls.length, 1);
        string memory json = vm.serializeBytes("call", "calldata", calls[0].data);
        json = vm.serializeAddress("call", "target", calls[0].target);
        json = vm.serializeAddress("call", "safe", ownerSafe);
        json = vm.serializeUint("call", "count", calls.length);
        json = vm.serializeUint("call", "operation", uint256(calls[0].operation));
        json = vm.serializeUint("call", "value", calls[0].value);
        vm.writeJson(json, "validation-fixture.json");
    }

    // -------------------------------------------------------------------------
    // Exact function selectors, args, and L1->L2 deposit/aliasing path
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

    // -------------------------------------------------------------------------
    // End-to-end L1 Safe + Portal + L2 ReleaseDirectory simulation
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

    function test_ownerAndPendingOwnerInSignAndVerify() public {
        _setBaseEnv();
        // 1. Register: wrong owner (raw unaliased Safe) refused in check(), sign(), and Verify.
        directory.setOwner(INCIDENT_SAFE);
        RegisterHarness regWrongOwner = new RegisterHarness();
        vm.expectRevert("directory owner is not aliased incident multisig");
        regWrongOwner.check();
        vm.expectRevert("directory owner is not aliased incident multisig");
        regWrongOwner.sign(new address[](0));
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryRegister verifyRegWrongOwner = new VerifyReleaseDirectoryRegister();
        vm.expectRevert("directory owner mismatch");
        verifyRegWrongOwner.run();
        vm.chainId(L1_CHAIN);

        // 2. Register: aliased owner with non-zero pendingOwner succeeds in check(), sign(), and Verify while preserving pendingOwner.
        directory.setOwner(aliasedSafe);
        directory.setPendingOwner(address(0xBEEF));
        RegisterHarness regPending = new RegisterHarness();
        regPending.check();
        regPending.sign(new address[](0));
        assertEq(directory.pendingOwner(), address(0xBEEF));
        assertEq(directory.releaseOf(address(target)).target, address(target));
        assertTrue(directory.releaseOf(address(target)).enabled);
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryRegister verifyRegPending = new VerifyReleaseDirectoryRegister();
        verifyRegPending.run();
        vm.chainId(L1_CHAIN);

        // 3. Disable: wrong owner (raw unaliased Safe) refused in check(), sign(), and Verify.
        directory.setOwner(INCIDENT_SAFE);
        DisableHarness disWrongOwner = new DisableHarness();
        vm.expectRevert("directory owner is not aliased incident multisig");
        disWrongOwner.check();
        vm.expectRevert("directory owner is not aliased incident multisig");
        disWrongOwner.sign(new address[](0));
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryDisable verifyDisWrongOwner = new VerifyReleaseDirectoryDisable();
        vm.expectRevert("directory owner mismatch");
        verifyDisWrongOwner.run();
        vm.chainId(L1_CHAIN);

        // 4. Disable: aliased owner with non-zero pendingOwner succeeds in check(), sign(), and Verify (kill-switch must not be blocked during ownership transfer).
        directory.setOwner(aliasedSafe);
        directory.setPendingOwner(address(0xBEEF));
        DisableHarness disPending = new DisableHarness();
        disPending.check();
        disPending.sign(new address[](0));
        assertEq(directory.pendingOwner(), address(0xBEEF));
        assertFalse(directory.releaseOf(address(target)).enabled);
        assertFalse(directory.isEnabled(address(target)));
        vm.chainId(L2_CHAIN);
        VerifyReleaseDirectoryDisable verifyDisPending = new VerifyReleaseDirectoryDisable();
        verifyDisPending.run();
        vm.chainId(L1_CHAIN);
    }

    function test_verifyRegisterRejectsActivationTimeOutOfRange() public {
        _setBaseEnv();
        uint64 activationTime = NOW_TS + ACTIVATION_DELAY + 3600;
        vm.chainId(L2_CHAIN);

        vm.setEnv("ACTIVATION_TIME", "0");
        vm.expectRevert("activation time out of range");
        new VerifyReleaseDirectoryRegister();

        // A value >= 2^64 whose low 64 bits equal activationTime must not silently truncate.
        vm.setEnv("ACTIVATION_TIME", vm.toString((uint256(1) << 64) + uint256(activationTime)));
        vm.expectRevert("activation time out of range");
        new VerifyReleaseDirectoryRegister();
        _setBaseEnv();
        vm.chainId(L1_CHAIN);
    }

    function test_replayRejectsPendingOwnerMutation() public {
        _setBaseEnv();
        uint64 activationTime = NOW_TS + ACTIVATION_DELAY + 3600;
        directory.setPendingOwner(address(0xBEEF));
        directory.setClearPendingOwnerOnAction(true);

        // 1. Register replay must revert if register() mutates pendingOwner().
        RegisterHarness reg = new RegisterHarness();
        vm.expectRevert("directory pending owner changed");
        reg.sign(new address[](0));
        assertEq(directory.pendingOwner(), address(0xBEEF));

        // 2. Register target cleanly, then verify disable replay reverts if disable() mutates pendingOwner().
        directory.setClearPendingOwnerOnAction(false);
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
        assertEq(directory.pendingOwner(), address(0xBEEF));

        directory.setClearPendingOwnerOnAction(true);
        DisableHarness dis = new DisableHarness();
        vm.expectRevert("directory pending owner changed");
        dis.sign(new address[](0));
        assertEq(directory.pendingOwner(), address(0xBEEF));
    }

    function test_verifyDisableRejectsZeroInputs() public {
        _setBaseEnv();
        vm.chainId(L2_CHAIN);

        vm.setEnv("INCIDENT_MULTISIG", vm.toString(address(0)));
        vm.expectRevert("incident multisig unset");
        new VerifyReleaseDirectoryDisable();
        _setBaseEnv();

        vm.setEnv("RELEASE_DIRECTORY", vm.toString(address(0)));
        vm.expectRevert("release directory unset");
        new VerifyReleaseDirectoryDisable();
        _setBaseEnv();

        vm.setEnv("RELEASE_TARGET", vm.toString(address(0)));
        vm.expectRevert("release target unset");
        new VerifyReleaseDirectoryDisable();
        _setBaseEnv();

        vm.setEnv("L2_CHAIN_ID", "0");
        vm.expectRevert("L2 chain id unset");
        new VerifyReleaseDirectoryDisable();
        _setBaseEnv();
        vm.chainId(L1_CHAIN);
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
