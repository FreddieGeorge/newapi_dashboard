"""Generate an offline annual fixture and verify incremental publishing."""
import csv
import sys
import calendar
from pathlib import Path
import os
import json
import subprocess

root = Path(sys.argv[1]).resolve()
root.mkdir(parents=True, exist_ok=False)
folder = root / 'months/2026'
folder.mkdir(parents=True)
updater = Path(__file__).resolve().parents[1] / 'server/update_dashboard.py'


def rebuild():
    subprocess.run([sys.executable, '-B', str(updater), '--rebuild-summary'],
                   env=dict(os.environ, NEW_API_DATA_DIR=str(root)), check=True)


header = ['时间', '类型', '令牌名称', '模型名称', '花费', '提示词tokens', '补全tokens',
          '请求耗时ms', '分组', '请求ID', '详情']
for month, count in enumerate([0,3487,23891,20248,35645,35090,33368], 6):
    days = calendar.monthrange(2026, month)[1]
    path = folder / f"2026-{month:02}.csv"
    with path.open('w', encoding='utf8', newline='') as f:
        out = csv.writer(f, quoting=csv.QUOTE_ALL)
        out.writerow(header)
        for i in range(count):
            group = i // days % 60
            out.writerow([f"2026-{month:02}-{i % days + 1:02} 12:00:00", 'consume',
                          f"Member{group // 3:02}", f"Model{group % 3}", '0.001234',
                          1000 + i, 100, i % 1234, 'group', f"test-{i:012}", 'synthetic log record'])
rebuild()
manifest = json.loads((root/'index.json').read_bytes())
assert sum(m['consumeRows'] for m in manifest['months']) == 151729
assert manifest['months'][0]['rows'] == 0
july = root/'summary/2026/2026-07.json'
expected = july.read_bytes()
july.write_bytes(b'{}')
rebuild()
assert july.read_bytes() == expected
assert json.loads((root/'index.json').read_bytes())['updatedAt'] == manifest['updatedAt']
before = july.stat().st_mtime_ns
rebuild()
assert before == july.stat().st_mtime_ns
path.write_bytes(path.read_bytes().replace(b'0.001234', b'0.002234', 1))
rebuild()
assert b'0.002234' in path.read_bytes() and july.stat().st_mtime_ns == before
first = json.loads((root/'summary/2026/2026-12.json').read_bytes())['rows'][0]
assert abs(first[4] - (first[3] * .001234 + .001)) < 1e-10
print('bytes', sum(p.stat().st_size for p in folder.glob('*.csv')), sum(p.stat().st_size for p in july.parent.glob('*.json')) )
