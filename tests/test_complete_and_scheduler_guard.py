"""Regression tests for Issue #334: atomic task finalization and scheduler completion guards."""
import datetime
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "scripts"))


def _setup_kanban(monkeypatch, tmp_path, tasks):
    import kanban_update as kb

    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    tasks_file = data_dir / "tasks_source.json"
    tasks_file.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(kb, "TASKS_FILE", tasks_file)
    monkeypatch.setattr(kb, "AUDIT_FILE", data_dir / "audit_log.json")
    monkeypatch.setattr(kb, "_trigger_refresh", lambda: None)
    return kb, tasks_file


def _setup_server(monkeypatch, tmp_path, tasks):
    import server as srv

    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    tasks_file = data_dir / "tasks_source.json"
    tasks_file.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
    (data_dir / "agent_config.json").write_text("{}", encoding="utf-8")

    dispatched = []
    woken = []

    monkeypatch.setattr(srv, "DATA", data_dir)
    monkeypatch.setattr(srv, "_ACTIVE_TASK_DATA_DIR", data_dir)
    monkeypatch.setattr(srv, "SCRIPTS", tmp_path / "scripts")
    monkeypatch.setattr(srv, "_trigger_refresh", lambda: None)
    monkeypatch.setattr(
        srv,
        "dispatch_for_state",
        lambda task_id, task, state, trigger="": dispatched.append((task_id, state, trigger)),
    )
    monkeypatch.setattr(srv, "wake_agent", lambda target, msg: woken.append((target, msg)))
    return srv, tasks_file, dispatched, woken


def _stale_iso(seconds_ago=1800):
    dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds_ago)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_cmd_complete_atomically_finalizes_and_is_idempotent(monkeypatch, tmp_path):
    old_ts = _stale_iso(1200)
    task = {
        "id": "JJC-20260420-001",
        "title": "验证最终回奏收口",
        "state": "Zhongshu",
        "org": "中书省",
        "updatedAt": old_ts,
        "_scheduler": {
            "enabled": True,
            "stallThresholdSec": 600,
            "lastProgressAt": old_ts,
            "lastDispatchStatus": "success",
            "stallSince": old_ts,
        },
        "flow_log": [{"at": old_ts, "from": "皇上", "to": "太子", "remark": "下旨"}],
    }
    kb, tasks_file = _setup_kanban(monkeypatch, tmp_path, [task])

    # Taizi must have explicit permission to run `complete`
    kb._check_permission("taizi", "complete")

    kb.cmd_complete("JJC-20260420-001", "任务已完成并交付")
    saved = json.loads(tasks_file.read_text(encoding="utf-8"))[0]
    assert saved["state"] == "Done"
    assert saved["org"] == "皇上"
    assert saved.get("completedAt")
    assert saved["_scheduler"]["enabled"] is False
    assert saved["_scheduler"]["lastDispatchStatus"] == "completed"
    assert saved["_scheduler"]["stallSince"] is None
    final_flows = [f for f in saved["flow_log"] if f.get("to") == "皇上" and "回奏皇上" in f.get("remark", "")]
    assert len(final_flows) == 1

    # Idempotent re-run must keep completedAt and not duplicate final flow_log entry
    first_completed_at = saved["completedAt"]
    kb.cmd_complete("JJC-20260420-001", "任务已完成并交付")
    saved_again = json.loads(tasks_file.read_text(encoding="utf-8"))[0]
    assert saved_again["state"] == "Done"
    assert saved_again["completedAt"] == first_completed_at
    assert saved_again["_scheduler"]["enabled"] is False
    assert saved_again["_scheduler"]["lastDispatchStatus"] == "completed"
    final_flows_again = [
        f for f in saved_again["flow_log"] if f.get("to") == "皇上" and "回奏皇上" in f.get("remark", "")
    ]
    assert len(final_flows_again) == 1


def test_legacy_final_report_flow_also_closes_task(monkeypatch, tmp_path):
    old_ts = _stale_iso(900)
    task = {
        "id": "JJC-20260420-002",
        "title": "旧提示词回奏兼容",
        "state": "Assigned",
        "org": "尚书省",
        "updatedAt": old_ts,
        "_scheduler": {"enabled": True, "lastProgressAt": old_ts, "lastDispatchStatus": "success"},
        "flow_log": [],
    }
    kb, tasks_file = _setup_kanban(monkeypatch, tmp_path, [task])

    kb.cmd_flow("JJC-20260420-002", "太子", "皇上", "✅ 回奏皇上：已完成汇总")
    saved = json.loads(tasks_file.read_text(encoding="utf-8"))[0]
    assert saved["state"] == "Done"
    assert saved["org"] == "皇上"
    assert saved.get("completedAt")
    assert saved["_scheduler"]["enabled"] is False
    assert saved["_scheduler"]["lastDispatchStatus"] == "completed"


def test_scheduler_scan_takes_zero_actions_on_reported_or_completed_tasks(monkeypatch, tmp_path):
    stale = _stale_iso(1800)
    tasks = [
        # Case 1: Legacy bug reproduction — final report logged, state still Zhongshu, scheduler enabled
        {
            "id": "JJC-20260420-010",
            "title": "已回奏但未置Done的旧任务",
            "state": "Zhongshu",
            "org": "皇上",
            "updatedAt": stale,
            "_scheduler": {
                "enabled": True,
                "stallThresholdSec": 600,
                "lastProgressAt": stale,
                "retryCount": 0,
                "maxRetry": 2,
                "lastDispatchStatus": "success",
            },
            "flow_log": [
                {"at": stale, "from": "太子", "to": "中书省", "remark": "旨意传达"},
                {"at": stale, "from": "太子", "to": "皇上", "remark": "✅ 回奏皇上：任务已完成"},
            ],
        },
        # Case 2: Scheduler explicitly disabled
        {
            "id": "JJC-20260420-011",
            "title": "调度器已禁用任务",
            "state": "Doing",
            "org": "工部",
            "updatedAt": stale,
            "_scheduler": {
                "enabled": False,
                "stallThresholdSec": 600,
                "lastProgressAt": stale,
                "retryCount": 0,
                "maxRetry": 2,
                "lastDispatchStatus": "idle",
            },
            "flow_log": [],
        },
        # Case 3: completedAt or lastDispatchStatus=completed present
        {
            "id": "JJC-20260420-012",
            "title": "带有completedAt的遗留任务",
            "state": "Review",
            "org": "尚书省",
            "completedAt": stale,
            "updatedAt": stale,
            "_scheduler": {
                "enabled": True,
                "stallThresholdSec": 600,
                "lastProgressAt": stale,
                "retryCount": 0,
                "maxRetry": 2,
                "lastDispatchStatus": "completed",
            },
            "flow_log": [],
        },
    ]
    srv, tasks_file, dispatched, woken = _setup_server(monkeypatch, tmp_path, tasks)

    res = srv.handle_scheduler_scan(threshold_sec=600)
    assert res["ok"] is True
    assert res["count"] == 0
    assert res["actions"] == []
    assert dispatched == []
    assert woken == []

    # Legacy reported tasks should also be reconciled to Done + scheduler disabled
    reloaded = {t["id"]: t for t in json.loads(tasks_file.read_text(encoding="utf-8"))}
    assert reloaded["JJC-20260420-010"]["state"] == "Done"
    assert reloaded["JJC-20260420-010"]["org"] == "皇上"
    assert reloaded["JJC-20260420-010"]["completedAt"] == stale
    assert reloaded["JJC-20260420-010"]["_scheduler"]["enabled"] is False
    assert reloaded["JJC-20260420-010"]["_scheduler"]["lastDispatchStatus"] == "completed"

    assert reloaded["JJC-20260420-012"]["state"] == "Done"
    assert reloaded["JJC-20260420-012"]["_scheduler"]["enabled"] is False

    # Manual retry/escalate/rollback must also refuse finalized tasks
    assert srv.handle_scheduler_retry("JJC-20260420-010")["ok"] is False
    assert srv.handle_scheduler_escalate("JJC-20260420-010")["ok"] is False
    assert srv.handle_scheduler_rollback("JJC-20260420-010")["ok"] is False


def test_scheduler_scan_still_retries_genuinely_stalled_active_task(monkeypatch, tmp_path):
    stale = _stale_iso(1800)
    tasks = [
        {
            "id": "JJC-20260420-020",
            "title": "真正停滞的活跃任务",
            "state": "Zhongshu",
            "org": "中书省",
            "updatedAt": stale,
            "_scheduler": {
                "enabled": True,
                "stallThresholdSec": 600,
                "lastProgressAt": stale,
                "retryCount": 0,
                "maxRetry": 2,
                "lastDispatchStatus": "success",
            },
            "flow_log": [{"at": stale, "from": "太子", "to": "中书省", "remark": "旨意传达"}],
        }
    ]
    srv, _, dispatched, _ = _setup_server(monkeypatch, tmp_path, tasks)

    res = srv.handle_scheduler_scan(threshold_sec=600)
    assert res["count"] == 1
    assert res["actions"][0]["taskId"] == "JJC-20260420-020"
    assert res["actions"][0]["action"] == "retry"
    assert dispatched == [("JJC-20260420-020", "Zhongshu", "taizi-scan-retry")]


def test_startup_recovery_skips_reported_queued_task(monkeypatch, tmp_path):
    stale = _stale_iso(600)
    tasks = [
        {
            "id": "JJC-20260420-030",
            "title": "已回奏但残留queued状态",
            "state": "Zhongshu",
            "org": "皇上",
            "updatedAt": stale,
            "_scheduler": {"enabled": True, "lastDispatchStatus": "queued"},
            "flow_log": [
                {"at": stale, "from": "太子", "to": "皇上", "remark": "✅ 回奏皇上：已完成"},
            ],
        }
    ]
    srv, _, dispatched, _ = _setup_server(monkeypatch, tmp_path, tasks)
    srv._startup_recover_queued_dispatches()
    assert dispatched == []
