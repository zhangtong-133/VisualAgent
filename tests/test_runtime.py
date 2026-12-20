import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest.mock import patch
from uuid import uuid4

from visual_agent.bootstrap import build_runtime
from visual_agent.domain.models import ActionState, AgentTask, TaskState
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.infrastructure.persistence.repositories import SQLiteActionRepository
from visual_agent.infrastructure.session import SessionBusy
from visual_agent.ports.executors import ActionResult, ActionSpec, Outcome


def new_task(request_id):
    now = datetime.now(UTC)
    return AgentTask(
        task_id=uuid4(), request_id=request_id, task_type="demo",
        goal={"request": request_id}, created_at=now, updated_at=now,
    )


STEPS = [ActionSpec("observe"), ActionSpec("move")]


class ControlledExecutor:
    """首个动作等待测试线程放行。通过事件握手测试控制请求，避免依赖执行速度。"""

    def __init__(self):
        self.started = Event()
        self.release = Event()
        self.lock = Lock()
        self.active = 0
        self.peak = 0
        self.calls = []
        self.context = None
        self.interruptible = True
        self.result = ActionResult(Outcome.SUCCEEDED, output={"ok": True})

    def supports(self, action_type):
        return action_type != "unsupported"

    def execute(self, action, context):
        with self.lock:
            self.calls.append((action.task_id, action.sequence))
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            self.context = context
            self.started.set()
            if not self.release.wait(10):
                raise TimeoutError("Test did not release executor")
            if self.interruptible and context.cancellation_signal.is_set():
                return ActionResult(Outcome.CANCELLED)
            if isinstance(self.result, Exception):
                raise self.result
            return self.result
        finally:
            with self.lock:
                self.active -= 1


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "agent.db"
        self.executor = ControlledExecutor()
        self.runtime = build_runtime(self.executor, self.path)
        self.addCleanup(self.runtime.shutdown)
        self.addCleanup(self.executor.release.set)
        self.runtime.start()

    def submit_blocked(self):
        task_id = self.runtime.submit(new_task("one"), STEPS)
        self.assertTrue(self.executor.started.wait(3))
        return task_id

    def event_types(self, task_id):
        return [e.event_type for e in self.runtime.list_events(task_id)]

    def test_continuation_must_not_overwrite_a_pending_step(self):
        self.executor.result = ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("unexpected"))
        task_id = self.submit_blocked()
        self.executor.release.set()
        self.runtime.wait_until_idle(5)
        task, actions = self.runtime.task_snapshot(task_id)
        self.assertEqual((task.status, task.error_code), ("RECOVERING", "INVALID_RESULT"))
        self.assertEqual([a.action_type for a in actions], ["observe", "move"])
        self.assertEqual([a.attempt for a in actions], [1, 0])

    def test_reusing_executor_buffer_does_not_mutate_the_running_snapshot(self):
        buffer = {"position": [1, 0]}

        def execute(action, context):
            if action.sequence == 1:
                return ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("move", buffer))
            # 执行器可以复用上次返回的工作缓冲区，已提交的动作输入必须保持原值。
            buffer["position"][0] = 2
            return ActionResult(Outcome.SUCCEEDED, output=buffer)

        with patch.object(self.executor, "execute", side_effect=execute):
            task_id = self.runtime.submit(new_task("reuse"))
            self.runtime.wait_until_idle(5)
        task, (_, move) = self.runtime.task_snapshot(task_id)
        self.assertEqual(task.status, TaskState.SUCCEEDED)
        self.assertEqual(move.input["position"], [1, 0])
        self.assertEqual(move.output["position"], [2, 0])

    def test_invalid_continuation_does_not_break_worker(self):
        self.executor.release.set()
        for i, result in enumerate((
            ActionResult(Outcome.FAILED, next_action=ActionSpec("bad")),
            ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("bad", {"x": float("nan")})),
            ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("bad", {"point": (1, 2)})),
            ActionResult(Outcome.SUCCEEDED, next_action=ActionSpec("bad", max_attempts=2**63)),
        )):
            self.executor.result = result
            task_id = self.runtime.submit(new_task(str(i)))
            self.runtime.wait_until_idle(5)
            self.assertEqual(self.runtime.get_task(task_id).error_code, "INVALID_RESULT")
        self.executor.result = ActionResult(Outcome.SUCCEEDED)
        task_id = self.runtime.submit(new_task("ok"))
        self.runtime.wait_until_idle(5)
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.SUCCEEDED)

    def test_two_tasks_execute_serially_and_intent_is_visible_before_return(self):
        self.runtime.start()
        first = self.submit_blocked()
        # 执行器阻塞期间仍可通过新连接读到动作意图，并成功提交另一个任务。
        self.assertEqual(self.runtime.get_task(first).status, TaskState.RUNNING)
        actions = self.runtime.list_actions(first)
        self.assertEqual(actions[0].status, ActionState.RUNNING)
        self.assertEqual(actions[0].action_id, self.executor.context.action_id)
        self.assertEqual(self.event_types(first)[-1], "ActionStarted")
        second = self.runtime.submit(new_task("two"), STEPS)
        self.assertEqual(self.runtime.get_task(second).status, TaskState.QUEUED)
        self.assertEqual(self.executor.calls, [(first, 1)])
        self.executor.release.set()
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(first, 1), (first, 2), (second, 1), (second, 2)])
        self.assertEqual(self.executor.peak, 1)
        self.assertEqual([t.task_id for t in self.runtime.list_tasks()], [first, second])
        for task_id in (first, second):
            self.assertEqual(self.runtime.get_task(task_id).status, TaskState.SUCCEEDED)
            self.assertEqual(self.runtime.list_actions(task_id)[1].output, {"ok": True})
            self.assertEqual(self.event_types(task_id), [
                "TaskCreated", "ActionCreated", "ActionCreated", "TaskQueued", "TaskStarted",
                "ActionStarted", "ActionSucceeded", "ActionStarted", "ActionSucceeded",
                "TaskSucceeded",
            ])

    def test_same_request_while_running_and_after_completion(self):
        first = self.submit_blocked()
        duplicate = replace(new_task("one"), task_type="other")
        self.assertEqual(self.runtime.submit(duplicate), first)
        self.executor.release.set()
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.runtime.submit(duplicate), first)
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(first, 1), (first, 2)])
        self.assertEqual(self.event_types(first).count("TaskQueued"), 1)
        self.assertEqual(len(self.runtime.list_tasks()), 1)

    def test_each_dispatch_loads_the_plan_once(self):
        self.executor.release.set()
        steps = [ActionSpec("observe") for _ in range(12)]
        with patch.object(
            SQLiteActionRepository, "list_by_task", autospec=True,
            side_effect=SQLiteActionRepository.list_by_task,
        ) as load_plan:
            task_id = self.runtime.submit(new_task("many"), steps)
            self.runtime.wait_until_idle(5)
            self.assertEqual(load_plan.call_count, 1)
        self.assertEqual(self.executor.calls, [(task_id, n) for n in range(1, 13)])

    def test_invalid_output_is_isolated_to_the_current_task(self):
        # 首个动作可能已经生效。输出无法持久化时保留执行意图，禁止重试。
        invalid = ActionResult(Outcome.SUCCEEDED, output={"score": float("nan")})
        valid = ActionResult(Outcome.SUCCEEDED, output={"score": 1})
        with patch.object(self.executor, "execute", side_effect=[invalid, valid]):
            first = self.runtime.submit(new_task("invalid"), STEPS)
            second = self.runtime.submit(new_task("valid"))
            self.runtime.wait_until_idle(3)
        task = self.runtime.get_task(first)
        self.assertEqual((task.status, task.error_code), (TaskState.RECOVERING, "INVALID_RESULT"))
        self.assertEqual(self.event_types(first)[-1], "TaskRecovering")
        self.assertEqual(self.runtime.list_actions(first)[0].status, ActionState.RUNNING)
        self.assertEqual(self.runtime.get_task(second).status, TaskState.SUCCEEDED)

    def control_during_execution(self, command, signal):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(command)
            try:
                self.assertTrue(signal.wait(3))
                self.assertFalse(future.done())
                self.assertEqual(self.runtime.list_tasks()[0].status, TaskState.RUNNING)
            finally:
                self.executor.release.set()
            future.result(timeout=3)

    def test_pause_at_boundary_then_resume_remaining_step(self):
        task_id = self.submit_blocked()
        self.control_during_execution(
            lambda: self.runtime.pause(task_id), self.executor.context.pause_signal,
        )
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.PAUSED)
        self.assertEqual(self.executor.calls, [(task_id, 1)])
        self.assertEqual(self.event_types(task_id)[-2:], ["ActionSucceeded", "TaskPaused"])
        self.runtime.resume(task_id)
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(task_id, 1), (task_id, 2)])
        self.assertEqual(self.event_types(task_id)[-4:], [
            "TaskResumed", "ActionStarted", "ActionSucceeded", "TaskSucceeded",
        ])

    def test_running_cancel_waits_for_executor_and_stops_dispatch(self):
        task_id = self.submit_blocked()
        self.control_during_execution(
            lambda: self.runtime.cancel(task_id), self.executor.context.cancellation_signal,
        )
        self.assertEqual(self.event_types(task_id)[-2:], ["ActionCancelled", "TaskCancelled"])
        self.runtime.cancel(task_id)
        with self.assertRaises(InvalidTransition):
            self.runtime.resume(task_id)
        self.runtime.shutdown()
        self.runtime.start()
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(task_id, 1)])

    def test_cancel_queued_and_paused_tasks(self):
        active = self.submit_blocked()
        queued = self.runtime.submit(new_task("two"))
        with self.assertRaises(InvalidTransition):
            self.runtime.pause(queued)
        self.runtime.cancel(queued)
        self.control_during_execution(
            lambda: self.runtime.pause(active), self.executor.context.pause_signal,
        )
        self.runtime.cancel(active)
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(active, 1)])
        self.assertEqual([t.status for t in self.runtime.list_tasks()], [TaskState.CANCELLED] * 2)

    def test_cancel_keeps_confirmed_effect_when_action_cannot_be_interrupted(self):
        self.executor.interruptible = False
        task_id = self.submit_blocked()
        self.control_during_execution(
            lambda: self.runtime.cancel(task_id), self.executor.context.cancellation_signal,
        )
        self.assertEqual(self.event_types(task_id)[-2:], ["ActionSucceeded", "TaskCancelled"])
        self.assertEqual(self.executor.calls, [(task_id, 1)])

    def test_cancel_discards_proposed_next_step_but_keeps_confirmed_result(self):
        self.executor.interruptible = False
        self.executor.result = ActionResult(
            Outcome.SUCCEEDED, output={"position": [1, 0]}, next_action=ActionSpec("move"),
        )
        task_id = self.runtime.submit(new_task("cancel-next"))
        self.assertTrue(self.executor.started.wait(3))
        self.control_during_execution(
            lambda: self.runtime.cancel(task_id), self.executor.context.cancellation_signal,
        )
        task, (action,) = self.runtime.task_snapshot(task_id)
        self.assertEqual((task.status, action.status), ("CANCELLED", "SUCCEEDED"))
        self.assertEqual(action.output["position"], [1, 0])
        self.assertEqual(self.event_types(task_id).count("ActionCreated"), 1)

    def test_uncertain_result_takes_priority_over_cancel(self):
        self.executor.interruptible = False
        self.executor.result = ActionResult(Outcome.UNKNOWN, error_code="NO_ACK")
        task_id = self.submit_blocked()
        with self.assertRaisesRegex(InvalidTransition, "verification"):
            self.control_during_execution(
                lambda: self.runtime.cancel(task_id), self.executor.context.cancellation_signal,
            )
        task = self.runtime.get_task(task_id)
        self.assertEqual((task.status, task.error_code), (TaskState.RECOVERING, "NO_ACK"))
        self.assertEqual(self.executor.calls, [(task_id, 1)])
        self.assertEqual(self.event_types(task_id)[-1], "TaskRecovering")

    def test_shutdown_checkpoints_active_task_and_preserves_queued_task(self):
        first = self.submit_blocked()
        second = self.runtime.submit(new_task("two"))
        self.control_during_execution(self.runtime.shutdown, self.executor.context.pause_signal)
        with self.assertRaises(RuntimeError):
            self.runtime.submit(new_task("three"))
        self.assertEqual(self.runtime.get_task(first).status, TaskState.PAUSED)
        self.assertEqual(self.runtime.get_task(second).status, TaskState.QUEUED)
        self.runtime.start()
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(first, 1), (second, 1)])
        self.runtime.resume(first)
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls[-1], (first, 2))

    def test_control_timeout_keeps_request_and_does_not_fake_confirmation(self):
        self.runtime.shutdown()
        runtime = build_runtime(self.executor, self.path, control_timeout=0.05)
        runtime.start()
        try:
            task_id = runtime.submit(new_task("slow"), STEPS)
            self.assertTrue(self.executor.started.wait(3))
            with self.assertRaises(TimeoutError):
                runtime.cancel(task_id)
            with self.assertRaises(TimeoutError):
                runtime.wait_until_idle(0)
            self.assertTrue(self.executor.context.cancellation_signal.is_set())
            self.assertEqual(runtime.get_task(task_id).status, TaskState.RUNNING)
            self.executor.release.set()
            runtime.wait_until_idle(3)
            self.assertEqual(runtime.get_task(task_id).status, TaskState.CANCELLED)
        finally:
            self.executor.release.set()
            runtime.shutdown(wait_for_boundary=True)

    def test_control_timeout_must_be_finite_and_positive(self):
        for timeout in (0, -1, float("nan"), float("inf")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                build_runtime(self.executor, self.path, control_timeout=timeout)

    def test_exception_is_uncertain_and_never_replayed_on_restart(self):
        self.executor.result = RuntimeError("lost response")
        self.executor.release.set()
        task_id = self.runtime.submit(new_task("one"), [ActionSpec("move", max_attempts=2)])
        self.runtime.wait_until_idle(3)
        task = self.runtime.get_task(task_id)
        self.assertEqual((task.status, task.error_message), (TaskState.RECOVERING, "lost response"))
        self.assertEqual(self.runtime.list_actions(task_id)[0].status, ActionState.RUNNING)
        self.runtime.shutdown()
        self.runtime.start()
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(task_id, 1)])

    def test_unencodable_executor_error_does_not_stop_the_queue(self):
        error = OSError("invalid path \udc80")
        with patch.object(self.executor, "execute", side_effect=[error, ActionResult(Outcome.SUCCEEDED)]):
            first = self.runtime.submit(new_task("invalid-path"))
            second = self.runtime.submit(new_task("next"))
            self.runtime.wait_until_idle(5)
        task = self.runtime.get_task(first)
        self.assertEqual((task.status, task.error_code), (TaskState.RECOVERING, "EXECUTOR_ERROR"))
        self.assertEqual(task.error_message, r"invalid path \udc80")
        self.assertEqual(self.runtime.get_task(second).status, TaskState.SUCCEEDED)

    def test_shutdown_timeout_blocks_new_work_until_worker_stops(self):
        self.runtime.shutdown()
        runtime = build_runtime(self.executor, self.path, control_timeout=0.1)
        runtime.start()
        try:
            task_id = runtime.submit(new_task("slow"), STEPS)
            self.assertTrue(self.executor.started.wait(3))
            with self.assertRaises(TimeoutError):
                runtime.shutdown()
            other = build_runtime(self.executor, self.path)
            self.addCleanup(other.shutdown)
            self.addCleanup(self.executor.release.set)
            with self.assertRaises(SessionBusy):
                other.start()
            with self.assertRaises(RuntimeError):
                runtime.start()
            with self.assertRaises(RuntimeError):
                runtime.submit(new_task("late"))
            self.assertEqual(runtime.get_task(task_id).status, TaskState.RUNNING)
        finally:
            self.executor.release.set()
            # 短超时只用于验证控制请求。放行后等最终事务提交、线程退出，再清理数据库。
            runtime.shutdown(wait_for_boundary=True)
        self.assertEqual(runtime.get_task(task_id).status, TaskState.PAUSED)
        self.assertEqual(self.executor.calls, [(task_id, 1)])
        other.start()

    def test_second_runtime_cannot_recover_or_cancel_an_active_session(self):
        active = self.submit_blocked()
        queued = self.runtime.submit(new_task("queued"))
        other = build_runtime(self.executor, self.path)
        self.addCleanup(other.shutdown)
        self.addCleanup(self.executor.release.set)
        before = other.list_events(active)
        with self.assertRaises(SessionBusy):
            other.start()
        with self.assertRaises(SessionBusy):
            other.cancel(queued)
        self.assertEqual(other.list_events(active), before)
        self.assertEqual(other.get_task(queued).status, TaskState.QUEUED)
        self.executor.release.set()
        self.runtime.wait_until_idle(5)
        self.runtime.shutdown()
        other.start()
        self.assertEqual(other.get_task(active).status, TaskState.SUCCEEDED)
        self.assertEqual(other.get_task(queued).status, TaskState.SUCCEEDED)

    def test_concurrent_requests_share_one_submission(self):
        self.executor.release.set()
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = set(pool.map(self.runtime.submit, [new_task("same") for _ in range(4)]))
        self.runtime.wait_until_idle(3)
        self.assertEqual(len(ids), 1)
        task_id = ids.pop()
        self.assertEqual(self.executor.calls, [(task_id, 1)])
        self.assertEqual(self.event_types(task_id).count("TaskCreated"), 1)

    def test_retry_budget_exhaustion_stops_remaining_steps(self):
        self.executor.result = ActionResult(Outcome.FAILED, error_code="BUSY", retryable=True)
        self.executor.release.set()
        steps = [ActionSpec("observe", max_attempts=2), ActionSpec("move")]
        task_id = self.runtime.submit(new_task("retry"), steps)
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [(task_id, 1), (task_id, 1)])
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.FAILED)
        self.assertEqual(self.runtime.list_actions(task_id)[0].attempt, 2)
        self.assertEqual(self.event_types(task_id).count("ActionRetryScheduled"), 1)

    def test_successful_retry_finishes_before_next_step(self):
        steps = [ActionSpec("observe", max_attempts=2), ActionSpec("move")]
        failed = ActionResult(Outcome.FAILED, retryable=True)
        success = ActionResult(Outcome.SUCCEEDED)
        with patch.object(self.executor, "execute", side_effect=[failed, success, success]) as execute:
            task_id = self.runtime.submit(new_task("retry-then-move"), steps)
            self.runtime.wait_until_idle(3)
        calls = [call.args[0] for call in execute.call_args_list]
        self.assertEqual([(a.sequence, a.attempt) for a in calls], [(1, 1), (1, 2), (2, 1)])
        self.assertEqual(calls[0].action_id, calls[1].action_id)
        self.assertEqual(self.runtime.get_task(task_id).status, TaskState.SUCCEEDED)

    def test_unsupported_action_and_invalid_commands(self):
        with self.assertRaises(ValueError):
            self.runtime.submit(new_task("empty"), [])
        self.assertEqual(self.runtime.list_tasks(), [])
        with self.assertRaises(KeyError):
            self.runtime.cancel(uuid4())
        task_id = self.runtime.submit(new_task("one"), [ActionSpec("unsupported")])
        self.runtime.wait_until_idle(3)
        self.assertEqual(self.executor.calls, [])
        task = self.runtime.get_task(task_id)
        self.assertEqual((task.status, task.error_code), (TaskState.FAILED, "UNSUPPORTED_ACTION"))
        with self.assertRaises(InvalidTransition):
            self.runtime.resume(task_id)
