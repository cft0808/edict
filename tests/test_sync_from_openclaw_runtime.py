"""Tests for refreshing the task source from OpenClaw sessions."""
import json
import pathlib
import sys

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import sync_from_openclaw_runtime as runtime
from file_lock import atomic_json_update, atomic_json_write


def test_sync_preserves_task_updates_at_write_time(monkeypatch, tmp_path):
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    tasks_path = data_dir / 'tasks_source.json'
    atomic_json_write(tasks_path, [
        {'id': 'JJC-001', 'state': 'Doing'},
        {'id': 'OC-stale', 'state': 'Doing'},
    ])
    sessions_root = tmp_path / 'agents'
    sessions_dir = sessions_root / 'main' / 'sessions'
    sessions_dir.mkdir(parents=True)
    (sessions_dir / 'sessions.json').write_text(json.dumps({
        'agent:main:main': {'sessionId': 'active', 'updatedAt': 1000},
    }), encoding='utf-8')
    monkeypatch.setattr(runtime, 'DATA', data_dir)
    monkeypatch.setattr(runtime, 'SYNC_STATUS', data_dir / 'sync_status.json')
    monkeypatch.setattr(runtime, 'SESSIONS_ROOT', sessions_root)
    monkeypatch.setattr(runtime.time, 'time', lambda: 1)

    def write_at_lock(writer):
        def write(path, *args, **kwargs):
            if path == tasks_path:
                # Schedule a task writer immediately before the sync acquires its write lock.
                def update_tasks(tasks):
                    tasks[0]['state'] = 'Review'
                    return tasks + [{'id': 'JJC-002', 'state': 'Taizi'}]

                atomic_json_update(path, update_tasks)
            return writer(path, *args, **kwargs)

        return write

    monkeypatch.setattr(runtime, 'atomic_json_write', write_at_lock(atomic_json_write))
    monkeypatch.setattr(runtime, 'atomic_json_update', write_at_lock(atomic_json_update), raising=False)

    runtime.main()

    tasks = json.loads(tasks_path.read_text(encoding='utf-8'))
    assert [(task['id'], task['state']) for task in tasks] == [
        ('JJC-001', 'Review'),
        ('JJC-002', 'Taizi'),
        ('OC-main-active', 'Doing'),
    ]
