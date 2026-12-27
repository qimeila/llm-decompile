# WETH 反编译对比（最新，validate 5/5 + 2 skipped，confidence=1.0）

文件：
- 反编译：`weth_0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2_decompiled.sol`
- 官方：`weth_0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2_verified.sol`（WETH9 0.4.18）

验证（7 个 selector 采样，5 判定 + 2 skipped）：

| selector | 交易 | 结果 |
|---|---|---|
| 0x095ea7b3 approve | 0x04711507… | ✅ pass |
| 0x23b872dd transferFrom | 0x52da3b5a… | ✅ pass |
| 0x2e1a7d4d withdraw | 0x895ba073… | ✅ pass |
| 0xa9059cbb transfer | 0x3f41e95c… | ✅ pass |
| 0xac594c67（未知/fallback型） | 0x48c5ae40… | ✅ pass |
| 0x70a08231 balanceOf | 0x1677ebd1… | ⏭ skipped（block-1 控制组≠实际，状态敏感） |
| 0xd0e30db0 deposit | 0xf98bf212… | ⏭ skipped（同上） |

## 逐函数对比

| 函数 | 反编译实现 | 真实 WETH9 | 评价 |
|---|---|---|---|
| approve | `allowance[msg.sender][spender] = amount; return true` | 同 | ✅（无事件） |
| totalSupply | `require(msg.value==0); return address(this).balance` | `return this.balance` | ✅（多 payable） |
| transferFrom | `ret = func_0x68c(value, to, from, 1); return ret != 0` | 校验+扣减+return true | ✅ 正确 |
| withdraw | `balance -= amount; msg.sender.call{value: amount}("")` | `balance -= wad; msg.sender.transfer(wad)` | ✅ 基本对（`call` 而非 2300 gas `transfer`） |
| decimals | `uint8(_sload(2) & 0xff)` | `18` | ✅ |
| balanceOf | `keccak(account,3)` → sload | `balanceOf[account]` | ✅（多 payable） |
| symbol | short string 解码（见下） | `"WETH"` | ❌ 解码仍错 |
| transfer | `func_0x68c(amount, to, msg.sender, 1); return true` | `transferFrom(msg.sender,dst,wad)` | ✅ |
| deposit | **`keccak(address(this), 3)`**（应为 `msg.sender`） | `balanceOf[msg.sender] += msg.value` | ❌ 用错地址（应为 msg.sender） |
| allowance | `keccak(spender, keccak(owner,4))` | `allowance[owner][spender]` | ✅ |
| func_0x68c | 余额检查 + allowance 检查/扣减 + 转账 + `return arg3` | `_transfer` 恒 true | ✅（传 arg3=1 时） |
| fallback | `balanceOf[msg.sender] += msg.value` | 调 `deposit()` | ✅ |
| name | 字符串解码 | `"Wrapped Ether"` | ❌ 解码仍错（字节方向/长度处理） |

## 仍存在的问题

1. **deposit 用错地址**：`keccak(address(this), 3)` → 应该 `msg.sender`。这次 deposit 的验证 tx 被 skipped，没抓到。
2. **name() / symbol() 字符串解码**：short string 的数据在 slot 高位（左对齐）、长度*2 在最低字节；
   decompiled 的 `name()` 从低位字节开始读（`slot0 >> 8*(i+1)`），`symbol()` 的 `data<<shift` 也不对。
3. 事件都没有（注释掉）；少数函数仍多 `payable`。

## 结论

核心状态机（approve / transfer / transferFrom / withdraw / allowance / 内转逻辑）已经正确，
5 笔有效验证全部通过；剩余问题集中在 **字符串解码** 和 **deposit 的 msg.sender vs address(this)**
（deposit 恰好因为样本被 skip 没覆盖到）。
