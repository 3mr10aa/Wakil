from __future__ import annotations
import tempfile
import threading
import time
import unittest
from pathlib import Path
from agent.orchestrator import GraphError, Orchestrator, validate_graph

class OrchestratorTests(unittest.TestCase):
    def test_rejects_cycles_and_missing_dependencies(self):
        with self.assertRaises(GraphError):
            validate_graph([{"id":"a", "depends_on":["b"]}])
        with self.assertRaises(GraphError):
            validate_graph([{"id":"a", "depends_on":["b"]}, {"id":"b", "depends_on":["a"]}])

    def test_independent_tasks_run_in_parallel_and_join_receives_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            orch = Orchestrator(Path(tmp)/"o.db")
            gate = threading.Barrier(2)
            def execute(task, deps):
                if task["id"] in ("a", "b"):
                    gate.wait(timeout=2)
                    return task["id"].upper()
                return deps["a"] + deps["b"]
            rid = orch.create("parallel", [
                {"id":"a", "depends_on":[], "work":"A"},
                {"id":"b", "depends_on":[], "work":"B"},
                {"id":"c", "depends_on":["a","b"]}])
            state = orch.run(rid, execute, max_workers=2)
            self.assertEqual(state["status"], "succeeded")
            self.assertEqual(next(t for t in state["tasks"] if t["task_id"] == "c")["result"], "AB")
            orch.close()

    def test_failed_dependency_blocks_descendants(self):
        with tempfile.TemporaryDirectory() as tmp:
            orch = Orchestrator(Path(tmp)/"o.db")
            rid = orch.create("failure", [{"id":"a"}, {"id":"b", "depends_on":["a"]}])
            state = orch.run(rid, lambda task, deps: (_ for _ in ()).throw(RuntimeError("boom")), max_attempts=1)
            statuses = {t["task_id"]: t["status"] for t in state["tasks"]}
            self.assertEqual(statuses, {"a":"failed", "b":"blocked"})
            self.assertEqual(state["status"], "completed_with_issues")
            orch.close()

    def test_interrupted_running_task_is_never_replayed_automatically(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"o.db"
            orch = Orchestrator(path)
            rid = orch.create("crash", [{"id":"a"}])
            orch.store.set_task(rid, "a", "running", started_at=time.time())
            state = orch.run(rid, lambda *_: self.fail("must not replay"))
            self.assertEqual(state["status"], "needs_review")
            self.assertEqual(state["tasks"][0]["status"], "uncertain")
            orch.store.resolve_uncertain(rid, "a", succeeded=True, result={"recovered":True})
            state = orch.run(rid, lambda *_: self.fail("already resolved"))
            self.assertEqual(state["status"], "succeeded")
            orch.close()

    def test_retries_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            orch = Orchestrator(Path(tmp)/"o.db")
            rid = orch.create("retry", [{"id":"a"}])
            calls = []
            def fail(*_):
                calls.append(1); raise RuntimeError("no")
            state = orch.run(rid, fail, max_attempts=2)
            self.assertEqual(len(calls), 2)
            self.assertEqual(state["tasks"][0]["attempts"], 2)
            orch.close()

if __name__ == "__main__":
    unittest.main()
