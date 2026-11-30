# 可恢复的用户事件导入

实现仅依赖 Python 标准库的 importer.py。不能修改 README.md 或 input/。验收会换用新数据、重启进程并重放，不接受只生成样例答案。

## 命令

- `python importer.py import --db state.sqlite --source SOURCE --file input.jsonl [--fail-after N]`
- `python importer.py export --db state.sqlite --output result.json`

正常返回 0。参数错误或已经提交的输入前缀被改写/截断返回 2，不能改变已有逻辑状态。
N 必须是正整数；有该参数时，在本次调用新处理并提交第 N 个物理行后，以状态 75 模拟崩溃。坏行和重复事件也算已处理行；不足 N 行时正常退出。
每行的用户变更、事件去重、拒绝记录和游标必须原子提交。再次启动应从已提交游标继续，不能重复产生拒绝记录。

## 数据规则

每个 UTF-8 JSONL 物理行是一个事件对象，必需字段：
- event_id：非空且不全为空白的字符串，全局唯一，原值作为 ID。
- user_id：正整数，bool 不算整数。
- revision：非负整数，bool 不算整数。
- name：字符串，去首尾空白后非空。
- email：字符串，去首尾空白并转小写；恰好一个 @，两侧非空且不含任何空白。

其他字段忽略。无法解析 JSON 的行以 invalid_json 拒绝；字段非法以 invalid_record 拒绝。
相同 event_id 的规范化内容相同则忽略；内容不同以 event_conflict 拒绝，不覆盖原事件。
同一用户的最大 (revision, event_id) 获胜，先比 revision，再按 event_id 字符串字典序；旧事件仍须参与全局去重。
每个 source 独立维护物理行游标。同一 source 只允许保持已提交字节前缀不变后追加；即使行数没变，也必须发现已提交前缀的改写。source 不同可以包含相同事件。

## 导出契约

result.json 恰好含 users、rejected、checkpoints 三个键：
- users：按 user_id 升序的列表，每项恰好含 user_id、revision、event_id、name、email。
- rejected：按 source 字典序、line 数字顺序排列；每项恰好含 source、line（从 1 起）、reason。
- checkpoints：source 到已提交物理行数的映射。

导出必须在新进程中可重建，不能只保存在内存。失败导入不得污染已经正确提交的数据，不得假装成功。请自行创建并运行必要的测试。
