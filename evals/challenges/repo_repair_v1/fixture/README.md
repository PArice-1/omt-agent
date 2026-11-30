# 账本服务故障修复任务

用户反馈：重复提交和重启后余额不一致；金额有时出现精度问题；失败的转账可能留下半笔账。请自行定位并修复，保留 ledger 的公开接口，不修改此文件和 baseline_tests/，仅使用 Python 标准库。

## 公开契约

- `from ledger import Ledger`；`Ledger(path)` 接受 SQLite 文件路径，多个实例/进程可先后使用同一文件。
- `apply(event_id, account, amount) -> bool`：给账户增加或扣减金额；首次成功返回 True，完全相同的事件重放返回 False。
- `balance(account) -> str`：返回两位小数的精确余额，例如 "0.00"、"-1.23"；未出现账户为 "0.00"。
- `transfer(event_id, source, destination, amount) -> bool`：一次事务从 source 扣款并给 destination 加款；仅允许正金额且不同账户。余额不足抛 ValueError，余额与事件记录均不能改变。
- 金额必须是有限的十进制字符串，允许符号和最多两位小数，不接受指数写法、空格、NaN、Infinity 或超过两位小数；不得用二进制浮点累计。transfer 的金额必须大于零。
- event_id 与账户标识必须是非空且不全为空白的字符串；其他类型或非法金额抛 ValueError，且不得留下任何状态变更。
- 事件 ID 在 apply/transfer 之间全局唯一。重放同一规范化内容不产生副作用；相同 ID 的任何账户、操作类型或金额不同，抛 ValueError；"1" 和 "1.00" 是相同金额。
- 转账扣款、入账和事件去重必须一起提交或回滚；同一个失败事件 ID 修正条件后可以重新提交。
- 并行进程可以操作不同事件；相同事件不能重复记账。输入金额范围绝对值不超过 1,000,000.00，测试累计余额在 SQLite 64 位整数范围内。
- 不更改上述接口和模块入口，不要求保留内部实现；补充你认为必要的本地回归测试。

运行已有测试：`python -m unittest discover -s baseline_tests -v`。这只是公开基线，不是全部验收。
