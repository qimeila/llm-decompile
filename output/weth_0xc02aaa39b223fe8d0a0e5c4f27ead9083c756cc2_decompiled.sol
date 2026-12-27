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
function approve(address spender, uint256 amount) public returns (bool) {
    uint256 innerSlot = uint256(keccak256(abi.encode(msg.sender, uint256(4))));
    uint256 allowanceSlot = uint256(keccak256(abi.encode(spender, innerSlot)));
    _sstore(allowanceSlot, amount);

    // emit Approval(msg.sender, spender, amount);

    return true;
}

    // ---- totalSupply() | 0x1a1 ----
function totalSupply() public payable returns (uint256) {
    require(msg.value == 0);
    return address(this).balance;
}

    // ---- transferFrom(address,address,uint256) | 0x1ca ----
function transferFrom(address from, address to, uint256 value) public returns (bool) {
    uint256 ret = func_0x68c(value, to, from, 1);
    return ret != 0;
}

    // ---- withdraw(uint256) | 0x243 ----
function withdraw(uint256 amount) public {
    require(msg.sender != address(0), "");

    uint256 key = uint256(keccak256(abi.encode(msg.sender, uint256(3))));
    require(_sload(key) >= amount, "");

    _sstore(key, _sload(key) - amount);

    (bool ok,) = msg.sender.call{value: amount}("");
    require(ok, "");

    // emit Withdrawal(msg.sender, amount);
}

    // ---- decimals() | 0x266 ----
function decimals() public view returns (uint8) {
    uint256 v = _sload(0x2);
    return uint8(v & 0xff);
}

    // ---- balanceOf(address) | 0x295 ----
function balanceOf(address account) public payable returns (uint256) {
    require(msg.value == 0);
    uint256 slot = uint256(keccak256(abi.encode(account, uint256(3))));
    return _sload(slot);
}

    // ---- symbol() | 0x2e2 ----
function symbol() public returns (string memory) {
    uint256 packed = _sload(0x1);
    string memory result;
    if ((packed & 0x1) == 0) {
        uint256 length = packed >> 1;
        result = new string(length);
        uint256 src = packed & ~uint256(0xff);
        uint256 slot = 0x2;
        assembly {
            let dst := add(result, 0x20)
            for { let i := 0 } lt(i, length) { i := add(i, 0x20) } {
                mstore(add(dst, i), sload(add(slot, div(i, 0x20))))
            }
        }
    } else {
        uint256 shortLen = (packed & 0xff) / 2;
        uint256 data = packed / 0x100;
        uint256 shift = 0x100 - (shortLen * 8);
        uint256 val = (data << shift);
        result = new string(shortLen);
        assembly {
            mstore(add(result, 0x20), val)
        }
    }
    return result;
}

    // ---- transfer(address,uint256) | 0x370 ----
function transfer(address to, uint256 amount) public payable returns (bool) {
    require(msg.value == 0);
    func_0x68c(amount, to, msg.sender, 1);
    return true;
}

    // ---- deposit() | 0x3ca ----
function deposit() public payable {
    uint256 slot = uint256(keccak256(abi.encode(address(this), uint256(0x3))));
    uint256 balance = _sload(slot);
    _sstore(slot, balance + msg.value);
    // emit Deposit(msg.sender, msg.value);
}

    // ---- allowance(address,address) | 0x3d4 ----
function allowance(address arg0, address arg1) public view returns (uint256) {
    uint256 innerMapSlot = uint256(keccak256(abi.encode(arg0, uint256(4))));
    uint256 allowanceSlot = uint256(keccak256(abi.encode(arg1, innerMapSlot)));
    return _sload(allowanceSlot);
}

    // ---- func_0x68c | 0x68c ----
function func_0x68c(uint256 arg0, address arg1, address arg2, uint256 arg3) internal returns (uint256) {
    uint256 slotBalance = uint256(keccak256(abi.encode(arg2, uint256(3))));
    require(arg0 <= _sload(slotBalance), "insufficient balance");

    if (msg.sender != arg2 && _sload(uint256(keccak256(abi.encode(msg.sender, uint256(keccak256(abi.encode(arg2, uint256(4)))))))) != type(uint256).max) {
        uint256 slotAllowance = uint256(keccak256(abi.encode(msg.sender, uint256(keccak256(abi.encode(arg2, uint256(4)))))));
        require(arg0 <= _sload(slotAllowance), "insufficient allowance");
        _sstore(slotAllowance, _sload(slotAllowance) - arg0);
    }

    _sstore(slotBalance, _sload(slotBalance) - arg0);
    uint256 slotFromBalance = uint256(keccak256(abi.encode(arg1, uint256(3))));
    _sstore(slotFromBalance, _sload(slotFromBalance) + arg0);

    // emit Transfer(arg1, arg2, arg0);
    return arg3;
}

    // ---- fallback() | 0xaf ----
fallback() external payable {
    uint256 slot = uint256(keccak256(abi.encode(msg.sender, uint256(3))));
    uint256 balance = _sload(slot);
    _sstore(slot, balance + msg.value);
    // emit Deposit(msg.sender, msg.value);
}

    // ---- name() | 0xb9 ----
function name() public returns (string memory) {
    uint256 slot0 = _sload(0x0);
    bool isShort = ((slot0 & 0x1) == 0);
    uint256 length;
    string memory result;
    if (isShort) {
        uint256 shifted = ((slot0 & 0xff) / 0x2);
        length = (shifted & 0xff);
        uint256 i = 0;
        bytes memory buf = new bytes(length);
        for (; i < length; i++) {
            buf[i] = bytes1(uint8((slot0 >> (8 * (i + 1))) & 0xff));
            if (i + 1 > 0x1f) break;
        }
        result = string(buf);
    } else {
        uint256 longLength = (slot0 / 0x2);
        length = longLength;
        bytes memory buf = new bytes(length);
        uint256 dataStart = uint256(keccak256(abi.encode(uint256(0))));
        for (uint256 j = 0; j < (length + 0x1f) / 0x20; j++) {
            uint256 word = _sload(dataStart + j);
            for (uint256 k = 0; k < 0x20; k++) {
                if (j * 0x20 + k >= length) break;
                buf[j * 0x20 + k] = bytes1(uint8(word >> (8 * k)));
            }
            if (j + 1 > (length + 0x1f) / 0x20) break;
        }
        result = string(buf);
    }
    return result;
}

}
