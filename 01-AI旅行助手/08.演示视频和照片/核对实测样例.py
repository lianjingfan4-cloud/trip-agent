"""Verify the actual UI exports used by the course report and demo."""
import json
from pathlib import Path

root = Path(__file__).resolve().parent / '实测样例'
before = json.loads((root / '生成行程.json').read_text())
after = json.loads((root / '调整后行程.json').read_text())
undo = json.loads((root / '撤销后行程.json').read_text())

changed = [i + 1 for i, (a, b) in enumerate(zip(before['days'], after['days'])) if a != b]
assert changed == [2], changed
assert before['days'][1]['activities'][0]['time'] == '08:40'
assert after['days'][1]['activities'][0]['time'] == '10:00'
for a, b in zip(before['days'], after['days']):
    for field in ['meals', 'lodging', 'travel_legs', 'transport_cost', 'transport_plan']:
        assert a[field] == b[field], (a['day'], field)
assert before['estimated_total'] == after['estimated_total'] == 4230
assert before['days'] == undo['days']
print('通过：仅第2天变化，08:40→10:00；食宿交通及费用不变；撤销完整恢复 days。')
