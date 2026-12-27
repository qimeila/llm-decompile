# WETH (0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2) 反编译结果对比

- 反编译：`weth_0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2_decompiled.sol`（231 行，compiled=true）
- 官方源码：`weth_0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2_verified.sol`（WETH9，solidity 0.4.18，756 行）
- 验证：`confidence = 0.667`（3 笔历史交易，2 通过）

## 差分回放验证结果（M3）

| 交易 | 函数 | 结果 | 详情 |
|---|---|---|---|
| `0x1dcd876b…` | `approve` | ✅ pass | output / storage / error 全一致 |
| `0x87467787…` | `deposit`（value=0.0176 ETH） | ✅ pass | storage 变化一致（balanceOf[msg.sender] += value） |
| `0x5f890909…` | `transfer` | ❌ fail | **baseline output = 1，candidate output = 0**；storage 变化一致；错误一致 |

→ 失败点精准命中 `func_0x68c` 的返回值 bug（转账逻辑本身做对了，返回值错了）。

## 逐函数对比

| # | 反编译函数 | 真实 WETH9 语义 | 评价 |
|---|---|---|---|
| 1 | `approve(spender, value)` | `allowance[msg.sender][guy] = wad; return true` | ✅ 键顺序正确（`keccak(spender, keccak(msg.sender, 4))`）；多了 `payable` 和 `require(msg.value==0)` |
| 2 | `totalSupply()` | `return this.balance` | ✅ `address(this).balance`；多了 `payable` |
| 3 | `transferFrom(from, to, amount)` | 校验 → 扣减/入账 → return true | ⚠️ 逻辑对，但依赖 `func_0x68c` 返回值 → 恒 false |
| 4 | `withdraw(amount)` | `msg.sender.transfer(wad)`（2300 gas） | ❌ `msg.sender.call{value: amount, gas: (amount==0?2300:0)("")` → amount≠0 时 gas=0 必失败 |
| 5 | `decimals()` | `uint8 public decimals = 18` | ✅ `uint8(_sload(2) & 0xff)` |
| 6 | `balanceOf(account)` | `mapping(address=>uint) balanceOf` | ✅ `keccak(account, 3)` → sload；多了 `payable` |
| 7 | `symbol()` | `string public symbol = "WETH"` | ❌ short string 解码：`len = raw / 2` 没先取低 8 位（应为 `(raw & 0xff)/2`），长串分支也有偏移 |
| 8 | `transfer(to, amount)` | `return transferFrom(msg.sender, dst, wad)` | ❌ 同 3：返回恒 false |
| 9 | `deposit()` | `balanceOf[msg.sender] += msg.value` | ✅ |
| 10 | `allowance(owner, spender)` | `allowance[owner][spender]` | ✅ `keccak(spender, keccak(owner, 4))` |
| 11 | `func_0x68c`（内部 `_transfer`） | 余额检查 + allowance 检查/扣减 + 转账 + 恒 return true | ⚠️ 逻辑正确；❌ `return arg3 == 0x1 ? 1 : 0`（arg3 传 0 → 恒 0） |
| 12 | `fallback()` | 调 `deposit()` | ✅ `balanceOf[msg.sender] += msg.value` |
| 13 | `name()` | `string public name = "Wrapped Ether"` | ❌ 同 7 的 string 解码问题 |

## 对比正确的部分

- **函数覆盖完整**：12 个对外函数 + 1 个内部 `_transfer` 全部还原
- **存储布局全部正确**：slot 0/1 = name/symbol，slot 2 = decimals，slot 3 = balanceOf，slot 4 = allowance（双层 mapping 键序也对）
- **核心状态机对**：deposit / fallback 入账，approve/allowance，transfer/transferFrom 的余额与授权扣减

## 错误的根因（3 类）

1. **内部函数返回值**：LLM 把 TAC 里一个常量参数（arg3）当成了返回值条件 → `transfer`/`transferFrom` 恒 false（验证抓到了）
2. **withdraw 的 gas**：把 `transfer` 的 2300 gas 补贴写成了条件表达式（amount==0 才给）→ 实际必失败
3. **Solidity short string 编码**：没把低 8 位（len*2）先 mask 出来 → name/symbol 解码错

以及：所有函数多写了 `payable`；事件都注释掉了（MVP 编译优先）。

## 结论

骨架、函数签名、存储槽位基本全对，**核心转账/入账逻辑基本对**；
但三处语义 bug（返回值、withdraw gas、string 解码）使 `transfer` 验证失败。
这些正好是 M3 差分回放能自动发现的问题 → 后续可把验证失败的函数回传给修复循环（闭环修复）。
