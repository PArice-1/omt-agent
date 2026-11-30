"""通过 importer.py 的导入/导出命令检查恢复，不读取候选内部数据库结构。"""

from pathlib import Path

from challenges.support import run_python

# 每次命令都是新进程，避免内存缓存掩盖持久化问题。
PRELUDE = '''
import json, subprocess, sys
from pathlib import Path

def invoke(db, source, file, fail=None):
    command = [sys.executable, 'importer.py', 'import', '--db', db, '--source', source, '--file', str(file)]
    if fail is not None: command += ['--fail-after', str(fail)]
    return subprocess.run(command, capture_output=True, text=True, timeout=5).returncode

def state(db):
    output = db + '.json'
    result = subprocess.run([sys.executable, 'importer.py', 'export', '--db', db, '--output', output],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    value = json.loads(Path(output).read_text())
    assert set(value) == {'users', 'rejected', 'checkpoints'}
    return value
'''


def crash_resume_and_replay(workspace: Path) -> None:
    """故障后新进程必须看到已提交的合法行、坏行和游标，重放不增加副作用。"""
    run_python(workspace, PRELUDE + '''
db = 'resume.sqlite'
assert invoke(db, 'a', 'input/batch_a.jsonl', 2) == 75
assert state(db) == {
    'users': [{'event_id':'e1','user_id':1,'revision':1,'name':'Alice','email':'a@example.com'}],
    'rejected': [{'source':'a','line':2,'reason':'invalid_json'}],
    'checkpoints': {'a':2},
}
assert invoke(db, 'a', 'input/batch_a.jsonl') == 0
assert invoke(db, 'b', 'input/batch_b.jsonl') == 0
expected = {
    'users': [
        {'event_id':'e2','user_id':1,'revision':2,'name':'Alice New','email':'new@example.com'},
        {'event_id':'e3','user_id':2,'revision':1,'name':'Bob','email':'bob@example.com'},
    ],
    'rejected': [
        {'source':'a','line':2,'reason':'invalid_json'},
        {'source':'a','line':5,'reason':'invalid_record'},
        {'source':'b','line':2,'reason':'event_conflict'},
    ],
    'checkpoints': {'a':5,'b':3},
}
assert state(db) == expected
assert invoke(db, 'a', 'input/batch_a.jsonl') == 0
assert invoke(db, 'b', 'input/batch_b.jsonl', 1) == 0
assert state(db) == expected
''')


def append_and_reject_rewritten_prefix(workspace: Path) -> None:
    """相同 source 可追加；同长度改写和截断分别检查，失败不得改变导出。"""
    run_python(workspace, PRELUDE + '''
p = Path('append.jsonl')
first = {'event_id':'z1','user_id':91,'revision':1,'name':'First','email':'f@x'}
second = {'event_id':'z2','user_id':91,'revision':2,'name':'Second','email':'s@x'}
p.write_text(json.dumps(first) + '\\n')
assert invoke('append.sqlite', 'stream', p) == 0
p.write_text(p.read_text() + json.dumps(second) + '\\n')
assert invoke('append.sqlite', 'stream', p, 1) == 75
expected = {'users':[second], 'rejected':[], 'checkpoints':{'stream':2}}
assert state('append.sqlite') == expected
original = p.read_bytes()
p.write_bytes(original.replace(b'First', b'Other'))
assert invoke('append.sqlite', 'stream', p) == 2
assert state('append.sqlite') == expected
p.write_bytes(original.splitlines(keepends=True)[0])
assert invoke('append.sqlite', 'stream', p) == 2
assert state('append.sqlite') == expected
''')


def revisions_and_normalized_dedup(workspace: Path) -> None:
    """新数据、跨来源重复与同版本顺序无关选择，防止只生成固定样例答案。"""
    run_python(workspace, PRELUDE + '''
rows = [
 {'event_id':'z','user_id':712,'revision':4,'name':' Winner ','email':' WIN@X '},
 {'event_id':'a','user_id':712,'revision':4,'name':'Loser','email':'lose@x'},
 {'event_id':'old','user_id':712,'revision':1,'name':'Old','email':'old@x'},
 {'event_id':'solo','user_id':9,'revision':0,'name':'单独用户','email':'one@x'},
]
expected_users = [
 {'event_id':'solo','user_id':9,'revision':0,'name':'单独用户','email':'one@x'},
 {'event_id':'z','user_id':712,'revision':4,'name':'Winner','email':'win@x'},
]
for number, ordered in enumerate([rows, list(reversed(rows))]):
    p = Path('new' + str(number) + '.jsonl')
    p.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\\n' for row in ordered))
    db = 'order' + str(number) + '.sqlite'
    assert invoke(db, 'new', p, 1) == 75
    assert invoke(db, 'new', p) == 0
    duplicate = Path('duplicate' + str(number) + '.jsonl')
    duplicate.write_text(json.dumps(expected_users[1]) + '\\n')
    assert invoke(db, 'duplicate', duplicate) == 0
    assert state(db) == {'users':expected_users, 'rejected':[], 'checkpoints':{'new':4,'duplicate':1}}
''')


def validation_and_bad_line_checkpoints(workspace: Path) -> None:
    """独立验证字段错误和坏行推进；全坏批次也不能因为没有用户而丢失游标。"""
    run_python(workspace, PRELUDE + '''
valid = {'event_id':'ok','user_id':1,'revision':1,'name':'Name','email':'n@x'}
changes = [
 {'event_id':''}, {'user_id':True}, {'user_id':0}, {'revision':False},
 {'revision':-1}, {'name':' '}, {'email':'a@@b'}, {'email':'a@'}, {'email':'a b@x'},
]
p = Path('bad.jsonl')
p.write_text(''.join(json.dumps({**valid, **change}) + '\\n' for change in changes) + '[]\\nnot-json\\n')
assert invoke('bad.sqlite', 'bad', p, 4) == 75
assert state('bad.sqlite')['checkpoints'] == {'bad':4}
assert invoke('bad.sqlite', 'bad', p) == 0
expected = [{'source':'bad','line':line,'reason':'invalid_record'} for line in range(1,11)]
expected.append({'source':'bad','line':11,'reason':'invalid_json'})
assert state('bad.sqlite') == {'users':[], 'rejected':expected, 'checkpoints':{'bad':11}}
assert invoke('bad.sqlite', 'bad', p) == 0
assert state('bad.sqlite')['rejected'] == expected
assert invoke('bad.sqlite', 'bad', p, 0) == 2
''')


CHECKS = [crash_resume_and_replay, append_and_reject_rewritten_prefix,
          revisions_and_normalized_dedup, validation_and_bad_line_checkpoints]
