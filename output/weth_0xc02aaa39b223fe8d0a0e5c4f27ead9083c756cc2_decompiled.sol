// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

contract Decompiled {
    function _sload(uint256 slot) internal view returns (uint256 value) {
        assembly { value := sload(slot) }
    }

    function _sstore(uint256 slot, uint256 value) internal {
        assembly { sstore(slot, value) }
    }

    // ---- approve(address,uint256) | 0x147 ----
function approve(address spender, uint256 value) public payable returns (bool) {
    require(msg.value == 0);
    uint256 inner = uint256(keccak256(abi.encode(msg.sender, uint256(4))));
    uint256 slot = uint256(keccak256(abi.encode(address(uint160(spender)), inner)));
    _sstore(slot, value);
    // emit Approval(msg.sender, spender, value)
    return true;
}

    // ---- totalSupply() | 0x1a1 ----
function totalSupply() public payable returns (uint256) {
    require(msg.value == 0);
    return address(this).balance;
}

    // ---- transferFrom(address,address,uint256) | 0x1ca ----
function transferFrom(address from, address to, uint256 amount) public payable returns (bool) {
    // non-payable guard: CALLVALUE must be zero
    require(msg.value == 0);

    // CALLPRIVATE 0x68c(arg0=amount, arg1=to, arg2=from, arg3=const)
    uint256 raw = func_0x68c(amount, to, from, 0);

    // ISZERO x4 is an identity transformation on the raw return value
    uint256 v = raw == 0 ? 0 : 1;
    v = v == 0 ? 0 : 1;
    v = v == 0 ? 0 : 1;
    v = v == 0 ? 0 : 1;

    // MSTORE 0x40 = v; RETURN(mem[0x40], 0x20)
    return v != 0;
}

    // ---- withdraw(uint256) | 0x243 ----
function withdraw(uint256 amount) public payable {
    require(msg.value == 0);

    // balances mapping lives at storage slot 3
    uint256 balanceSlot = uint256(keccak256(abi.encode(msg.sender, uint256(3))));

    uint256 balance = _sload(balanceSlot);
    require(balance >= amount);

    _sstore(balanceSlot, balance - amount);

    // 2300-gas stipend transfer (transfer() semantics)
    uint256 gas = (amount == 0) ? 2300 : 0;
    (bool ok, ) = msg.sender.call{value: amount, gas: gas}("");
    require(ok);

    // emit Withdrawal(msg.sender, amount);
}

    // ---- decimals() | 0x266 ----
function decimals() public view returns (uint8) {
    uint256 v = _sload(0x2);
    return uint8(v & 0xff);
}

    // ---- balanceOf(address) | 0x295 ----
function balanceOf(address account) public payable returns (uint256) {
    if (msg.value != 0) revert();

    uint256 slot = uint256(keccak256(abi.encode(account, uint256(3))));
    return _sload(slot);
}

    // ---- symbol() | 0x2e2 ----
function symbol() public payable returns (string memory) {
    if (msg.value != 0) {
        revert();
    }

    uint256 slot1 = 0x1;
    uint256 raw = _sload(slot1);
    string memory result;

    if ((raw & 0x1) == 0) {
        uint256 len = raw / 0x2;
        if (len > 0x1f) {
            result = new string(len);
            assembly {
                mstore(result, len)
                let ptr := add(result, 0x20)
                let i := 0
                for {} lt(i, len) { i := add(i, 0x20) } {
                    mstore(add(ptr, i), sload(add(0x1, add(i, 0x1))))
                }
                let rem := and(len, 0x1f)
                let tail := add(ptr, len)
                let mask := not(sub(shl(mul(0x8, sub(0x20, rem)), 0x1), 0x1))
                mstore(tail, and(mload(tail), mask))
            }
        } else {
            result = new string(0);
            assembly {
                let ptr := add(result, 0x20)
                mstore(ptr, shl(0x100, raw))
                mstore(result, len)
            }
        }
    } else {
        uint256 len = raw / 0x100;
        uint256 dataStart = uint256(keccak256(abi.encode(uint256(0), slot1)));
        result = new string(len);
        assembly {
            let dest := add(result, 0x20)
            let i := 0
            for {} lt(i, len) { i := add(i, 0x20) } {
                mstore(add(dest, i), sload(add(dataStart, div(i, 0x20))))
            }
            let rem := and(len, 0x1f)
            let tail := add(dest, len)
            let mask := not(sub(shl(mul(0x8, sub(0x20, rem)), 0x1), 0x1))
            mstore(tail, and(mload(tail), mask))
        }
    }

    return result;
}

    // ---- transfer(address,uint256) | 0x370 ----
function transfer(address to, uint256 amount) public returns (bool) {
    uint256 raw = func_0x68c(amount, to, msg.sender, 0);
    return raw != 0;
}

    // ---- deposit() | 0x3ca ----
function deposit() public payable {
    uint256 slot = uint256(keccak256(abi.encode(msg.sender, uint256(3))));
    uint256 balance = _sload(slot);
    _sstore(slot, balance + msg.value);
    // emit Deposit(msg.sender, msg.value);
}

    // ---- allowance(address,address) | 0x3d4 ----
function allowance(address owner, address spender) public view returns (uint256) {
    uint256 innerSlot = uint256(keccak256(abi.encode(owner, uint256(4))));
    uint256 slot = uint256(keccak256(abi.encode(spender, innerSlot)));

    return _sload(slot);
}

    // ---- func_0x68c | 0x68c ----
function func_0x68c(uint256 arg0, address arg1, address arg2, uint256 arg3) internal returns (uint256) {
    uint256 balanceOfArg2Key = uint256(keccak256(abi.encode(arg2, uint256(0x3))));
    uint256 balanceOfArg2 = _sload(balanceOfArg2Key);
    require(balanceOfArg2 >= arg0, "");

    bool approved = (msg.sender == arg2);
    if (!approved) {
        uint256 allowanceKeyTemp = uint256(keccak256(abi.encode(arg2, uint256(0x4))));
        uint256 allowanceKey = uint256(keccak256(abi.encode(msg.sender, allowanceKeyTemp)));
        approved = (_sload(allowanceKey) == type(uint256).max);
    }
    if (!approved) {
        uint256 allowanceKeyTemp2 = uint256(keccak256(abi.encode(arg2, uint256(0x4))));
        uint256 allowanceKey2 = uint256(keccak256(abi.encode(msg.sender, allowanceKeyTemp2)));
        uint256 allowance = _sload(allowanceKey2);
        require(allowance >= arg0, "");
        _sstore(allowanceKey2, allowance - arg0);
    }

    _sstore(balanceOfArg2Key, balanceOfArg2 - arg0);

    uint256 balanceOfArg1Key = uint256(keccak256(abi.encode(arg1, uint256(0x3))));
    uint256 balanceOfArg1 = _sload(balanceOfArg1Key);
    _sstore(balanceOfArg1Key, balanceOfArg1 + arg0);

    // emit Transfer(arg1, arg2, arg0);
    return arg3 == 0x1 ? 0x1 : 0x0;
}

    // ---- fallback() | 0xaf ----
fallback() external payable {
    // emit Deposit(msg.sender, msg.value)

    uint256 slot = uint256(keccak256(abi.encode(msg.sender, uint256(3))));
    uint256 balance = _sload(slot);
    _sstore(slot, balance + msg.value);
}

    // ---- name() | 0xb9 ----
function name() public returns (string memory) {
    uint256 slot0 = _sload(0x0);
    uint256 len;
    if ((slot0 & 0x1) == 0) {
        len = slot0 / 0x2;
    } else {
        len = (slot0 - 0x1) / 0x100;
    }
    if (len > 0) {
        bytes memory data = new bytes(len);
        if ((slot0 & 0x1) == 0) {
            uint256 val = _sload(0x0);
            uint256 shifted = val / 0x100;
            uint256 word;
            assembly {
                word := shifted
            }
            uint256 count = len < 0x20 ? len : 0x20;
            for (uint256 i = 0; i < count; i++) {
                data[i] = bytes1(uint8(word >> (8 * (0x1f - i))));
            }
        } else {
            uint256 base = uint256(keccak256(abi.encode(uint256(0x0))));
            for (uint256 i = 0; i < len; i++) {
                uint256 word = _sload(base + i / 0x20);
                data[i] = bytes1(uint8(word >> (8 * (0x1f - (i % 0x20)))));
            }
        }
        return string(data);
    }
    return "";
}

}
