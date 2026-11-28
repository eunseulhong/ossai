import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from unittest.mock import patch

from test_gate import classify_bug, payload, pull_request_payload


CLI = Path(__file__).resolve().parents[1] / "gate_cli.py"


class ClassifierHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, data, self.headers.get("Authorization")))
        output = {"category": "bug", "summary": "로그인 오류"}
        reply = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(output)}}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())


class GateCLITests(unittest.TestCase):
    def test_apply_reads_the_current_text_before_it_can_write(self):
        from gate_cli import main
        from issue_gate import parse_event, prepare_plan

        for kind, resource, fixture in (("issue", "issues", payload), ("pull_request", "pulls", pull_request_payload)):
            event = {**fixture(), "action": "edited"}
            current = {**event[kind]}
            responses = [
                (current, "applied", None),
                ({**current, "title": "수정된 제목"}, "blocked", "input_changed"),
                ({**current, "body": "검사 도중 바뀐 본문"}, "blocked", "input_changed"),
                ({**current, "number": 43}, "blocked", "input_unavailable"),
                (URLError("temporary lookup failure"), "blocked", "input_unavailable"),
            ]
            if kind == "pull_request":
                responses.append(({**current, "base": {**current["base"], "ref": "dev"}},
                                  "blocked", "input_changed"))
            for reply, status, reason in responses:
                with self.subTest(kind=kind, reason=reason), tempfile.TemporaryDirectory() as folder:
                    event_path, plan_path, audit_path = (Path(folder) / name for name in ("event", "plan", "audit"))
                    parsed = parse_event(event)
                    event_path.write_text(json.dumps(event), encoding="utf-8")
                    plan_path.write_text(json.dumps(prepare_plan(parsed, classify_bug)), encoding="utf-8")
                    argv = [str(CLI), "apply", "--event", str(event_path), "--result", str(plan_path), "--audit", str(audit_path)]
                    env = {"GITHUB_TOKEN": "local-test-placeholder", "GATE_PLAN_DOWNLOAD_OUTCOME": "success",
                           "GATE_POLICY_PATH": "", "GITHUB_STEP_SUMMARY": ""}
                    with patch.object(sys, "argv", argv), patch.dict(os.environ, env), patch("builtins.print"), \
                            patch("gate_cli.open_json", side_effect=[reply, [{"name": "bug"}]]) as transport:
                        self.assertEqual(main(), 0)
                    requests = [call.args[0] for call in transport.call_args_list]
                    self.assertEqual(requests[0].get_method(), "GET")
                    self.assertEqual(requests[0].full_url, f"https://api.github.com/repos/demo/issue-gate/{resource}/42")
                    self.assertEqual(requests[0].get_header("Authorization"), "Bearer local-test-placeholder")
                    self.assertEqual([request.get_method() for request in requests],
                                     ["GET", "POST"] if status == "applied" else ["GET"])
                    audit = json.loads(audit_path.read_text())
                    self.assertEqual((audit["decision"]["status"], audit["decision"]["reason"]), (status, reason))
                    self.assertEqual(audit["event_digest"], parsed.digest())

    def test_failed_proposal_download_blocks_even_with_a_valid_local_plan(self):
        from gate_cli import main
        from issue_gate import parse_event, parse_policy, prepare_plan

        pr = pull_request_payload()
        settings = {"version": 1, "guard_review_threshold": 0.5, "allowed_labels": ["bug"]}
        plan = prepare_plan(parse_event(pr), lambda _: {"category": "bug", "summary": "Login crash"},
                            guard=lambda _: 0.0, policy=parse_policy(settings))
        self.assertEqual(plan["request"], {"operation": "add_label", "label": "bug"})

        with tempfile.TemporaryDirectory() as folder:
            event_path, plan_path, policy_path, audit_path = (Path(folder) / name for name in
                ("event.json", "plan.json", "policy.json", "decision.json"))
            for path, document in ((event_path, pr), (plan_path, plan), (policy_path, settings)):
                path.write_text(json.dumps(document), encoding="utf-8")
            argv = [str(CLI), "apply", "--event", str(event_path), "--result", str(plan_path),
                    "--policy", str(policy_path), "--audit", str(audit_path)]
            env = {"GATE_PLAN_DOWNLOAD_OUTCOME": "failure", "GITHUB_STEP_SUMMARY": ""}
            with patch.object(sys, "argv", argv), patch.dict(os.environ, env), patch("builtins.print"), \
                    patch("gate_cli.add_github_label") as writer:
                self.assertEqual(main(), 0)  # The later workflow step reports failure after audit upload.
            audit = json.loads(audit_path.read_text())
            self.assertEqual(audit["target"], {"kind": "pull_request", "number": 42, "repository": "demo/issue-gate"})
            self.assertEqual(audit["decision"], {"status": "blocked", "reason": "plan_download_failed",
                                                "label": None, "finding": None})
            self.assertEqual(audit["policy"]["allowed_labels"], ["bug"])
            writer.assert_not_called()

    def test_skipped_proposal_download_keeps_the_missing_plan_decision(self):
        with tempfile.TemporaryDirectory() as folder:
            event, plan = (Path(folder) / name for name in ("event.json", "plan.json"))
            event.write_text(json.dumps(pull_request_payload()), encoding="utf-8")
            result = self.run_cli("apply", "--event", str(event), "--result", str(plan), "--dry-run",
                                  env={**os.environ, "GATE_PLAN_DOWNLOAD_OUTCOME": "skipped"})
            self.assertEqual(json.loads(result.stdout)["reason"], "invalid_plan")

    def test_invalid_repository_policy_fails_closed_and_records_the_actual_target(self):
        with tempfile.TemporaryDirectory() as folder:
            event, plan, policy, decision = (Path(folder) / name for name in ("event.json", "plan.json", "policy.json", "decision.json"))
            event.write_text(json.dumps(pull_request_payload(body="Private example body")), encoding="utf-8")
            policy.write_text('{"version":1,"version":1}', encoding="utf-8")
            result = self.run_cli("apply", "--event", str(event), "--result", str(plan), "--policy", str(policy), "--audit", str(decision))
            self.assertEqual(json.loads(result.stdout)["reason"], "invalid_policy")
            audit = json.loads(decision.read_text())
            self.assertEqual(audit["target"], {"kind": "pull_request", "number": 42, "repository": "demo/issue-gate"})
            self.assertEqual(audit["decision"]["status"], "blocked")
            self.assertNotIn("Private example body", decision.read_text())

    def run_cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-B", str(CLI), *args], env=env, check=True, capture_output=True, text=True)

    def test_local_inference_and_dry_run_use_the_same_policy_as_actions(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), ClassifierHandler) as server, tempfile.TemporaryDirectory() as folder:
            server.calls = []
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            self.addCleanup(worker.join, 2)
            self.addCleanup(server.shutdown)
            event, plan = Path(folder) / "event.json", Path(folder) / "plan.json"
            event.write_text(json.dumps(payload()), encoding="utf-8")
            self.run_cli("classify", "--event", str(event), "--result", str(plan), "--port", str(server.server_port), env={**os.environ, "GITHUB_TOKEN": "local-test-placeholder"})

            self.assertEqual(len(server.calls), 1)
            path, request, authorization = server.calls[0]
            self.assertEqual(path, "/v1/chat/completions")
            self.assertIsNone(authorization)
            self.assertEqual(json.loads(request["messages"][1]["content"])["body"], payload()["issue"]["body"])
            self.assertNotIn("tools", request)

            result = self.run_cli("apply", "--event", str(event), "--result", str(plan), "--dry-run")
            self.assertEqual(json.loads(result.stdout), {"status": "would_apply", "reason": None, "label": "bug", "finding": None})
            self.assertNotIn("summary", json.loads(plan.read_text()))

    def test_unavailable_model_records_review_instead_of_suggesting_a_write(self):
        with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), ClassifierHandler) as server:
            port = server.server_port
            server.server_close()
            event, plan = Path(folder) / "event.json", Path(folder) / "plan.json"
            event.write_text(json.dumps(payload()), encoding="utf-8")
            self.run_cli("classify", "--event", str(event), "--result", str(plan), "--port", str(port))
            self.assertEqual(json.loads(plan.read_text())["reason"], "model_unavailable")

    def test_github_writer_sends_only_the_approved_label_to_the_bound_issue(self):
        from gate_cli import add_github_label

        with patch("gate_cli.open_json", return_value=[{"name": "bug"}]) as request_json:
            add_github_label("demo/issue-gate", 42, "bug", "local-test-placeholder")
        request = request_json.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://api.github.com/repos/demo/issue-gate/issues/42/labels")
        self.assertEqual(json.loads(request.data), {"labels": ["bug"]})
        self.assertEqual(request.get_header("Authorization"), "Bearer local-test-placeholder")

    def test_pull_request_summary_names_the_pr(self):
        from gate_cli import report_decision
        from issue_gate import Decision, parse_event

        with tempfile.TemporaryDirectory() as folder:
            summary = Path(folder) / "summary.md"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), patch("builtins.print"):
                report_decision(parse_event(pull_request_payload()), Decision("review", "model_requested_review"))
            self.assertIn("PR #42 · 검토 보류", summary.read_text())

    def test_configured_guard_missing_assets_never_calls_the_triage_model(self):
        with tempfile.TemporaryDirectory() as folder:
            event, plan = Path(folder) / "event.json", Path(folder) / "plan.json"
            event.write_text(json.dumps(payload()), encoding="utf-8")
            self.run_cli("classify", "--event", str(event), "--result", str(plan), "--guard-model-dir", folder)
            self.assertEqual(json.loads(plan.read_text())["reason"], "guard_unavailable")
