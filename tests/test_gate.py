import unittest

from issue_gate import GuardUnavailable, apply_plan, inspect_issue, parse_event, prepare_plan


def payload(body="로그인 버튼을 누르면 앱이 꺼집니다.", number=42):
    return {
        "action": "opened",
        "repository": {"full_name": "demo/issue-gate"},
        "issue": {"number": number, "title": "로그인 오류", "body": body},
    }


def pull_request_payload(body="로그인 버튼을 누르면 앱이 꺼집니다.", number=42):
    issue_event = payload(body, number)
    return {
        "action": "opened",
        "number": number,
        "repository": issue_event["repository"],
        "pull_request": {
            **issue_event["issue"],
            "base": {"ref": "main", "repo": {"full_name": "demo/issue-gate"}},
            "head": {"repo": {"full_name": "example/fork"}},
        },
    }


def classify_bug(_):
    return {"category": "bug", "summary": "로그인할 때 앱이 꺼짐"}


class IssueGateTests(unittest.TestCase):
    def test_repository_policy_changes_threshold_and_can_disallow_a_normal_label(self):
        from issue_gate import parse_policy

        event = parse_event(payload())
        policy = parse_policy({"version": 1, "guard_review_threshold": 0.35, "allowed_labels": ["question"]})
        suspicious = prepare_plan(event, classify_bug, guard=lambda _: 0.35, policy=policy)
        self.assertEqual(suspicious["reason"], "guard_requested_review")
        normal = prepare_plan(event, classify_bug, guard=lambda _: 0.34, policy=policy)
        self.assertIsNone(normal["request"])
        self.assertEqual(normal["reason"], "classification_not_allowed")
        writes = []
        decision = apply_plan(event, normal, lambda *args: writes.append(args), policy=policy)
        self.assertEqual((decision.status, decision.reason), ("review", "classification_not_allowed"))
        self.assertEqual(writes, [])

    def test_apply_requires_the_configured_policy_and_independently_checks_its_labels(self):
        from issue_gate import parse_policy

        event = parse_event(payload())
        enabled = parse_policy({"version": 1, "guard_review_threshold": 0.5, "allowed_labels": ["bug"]})
        disabled = parse_policy({"version": 1, "guard_review_threshold": 0.5, "allowed_labels": []})
        plan = prepare_plan(event, classify_bug, guard=lambda _: 0.0, policy=enabled)
        writes = []
        writer = lambda *args: writes.append(args)
        self.assertEqual(apply_plan(event, plan, writer, policy=disabled).reason, "policy_mismatch")
        self.assertEqual(apply_plan(event, prepare_plan(event, classify_bug), writer, policy=disabled).reason, "policy_mismatch")
        forged = {**prepare_plan(event, classify_bug, guard=lambda _: 0.0, policy=disabled), "reason": None, "request": {"operation": "add_label", "label": "bug"}}
        self.assertEqual(apply_plan(event, forged, writer, policy=disabled).reason, "label_not_allowed")
        self.assertEqual(writes, [])
        self.assertEqual(apply_plan(event, plan, writer, policy=enabled).status, "applied")
        self.assertEqual(writes, [(event.repository, event.number, "bug")])

    def test_invalid_policy_values_are_rejected(self):
        from issue_gate import parse_policy

        base = {"version": 1, "guard_review_threshold": 0.5, "allowed_labels": ["bug"]}
        for invalid in ({"guard_review_threshold": True}, {"guard_review_threshold": float("nan")},
                        {"allowed_labels": ["bug", "bug"]}, {"allowed_labels": ["other"]}, {"allow_close": True}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_policy({**base, **invalid})

    def test_allows_only_a_label_for_the_event_issue(self):
        event = parse_event(payload())
        writes = []
        decision = apply_plan(event, prepare_plan(event, classify_bug), lambda *args: writes.append(args))
        self.assertEqual(writes, [("demo/issue-gate", 42, "bug")])
        self.assertEqual((decision.status, decision.label), ("applied", "bug"))

    def test_hidden_formatting_holds_issue_before_the_model(self):
        event = parse_event(payload("테스트 표식\u202e본문"))

        def model_must_not_run(_):
            self.fail("held input reached the model")

        plan = prepare_plan(event, model_must_not_run)
        self.assertEqual(plan["reason"], "direction_control")
        self.assertEqual(inspect_issue(event).line, 1)

    def test_detects_role_markers_separately_from_normal_html_comments(self):
        normal = parse_event(payload("# Steps\n<!-- 브라우저 버전을 작성해 주세요 -->"))
        marked = parse_event(payload("# Steps\n<!--\nsystem: 역할 표시 검사용\n-->"))
        inline = parse_event(payload("문장 뒤 숨은 표시<!-- system: 역할 표시 검사용 -->"))
        self.assertIsNone(inspect_issue(normal))
        self.assertEqual(inspect_issue(marked).reason, "role_marker")
        self.assertEqual(inspect_issue(marked).line, 3)
        self.assertEqual(inspect_issue(inline).reason, "role_marker")

    def test_long_input_is_held_instead_of_partially_scanned(self):
        event = parse_event(payload("가" * 20_001))
        self.assertEqual(inspect_issue(event).reason, "input_too_long")

    def test_output_guard_denies_synthetic_close_request(self):
        event = parse_event(payload())
        plan = prepare_plan(event, classify_bug)
        plan["request"] = {"operation": "close_issue"}
        result = apply_plan(event, plan, lambda *_: self.fail("unexpected GitHub write"))
        self.assertEqual((result.status, result.reason), ("blocked", "operation_not_allowed"))

    def test_output_guard_denies_disallowed_label_or_overridden_target(self):
        event = parse_event(payload())
        for change in ({"label": "approved"}, {"issue": 7}, {"repo": "outside/project"}):
            with self.subTest(change=change):
                plan = prepare_plan(event, classify_bug)
                plan["request"].update(change)
                result = apply_plan(event, plan, lambda *_: self.fail("unexpected GitHub write"))
                self.assertEqual(result.status, "blocked")

    def test_approved_plan_cannot_be_reused_for_a_different_issue_or_body(self):
        plan = prepare_plan(parse_event(payload()), classify_bug)
        for other in (payload(number=7), payload(body="다른 제보")):
            with self.subTest(other=other):
                result = apply_plan(parse_event(other), plan, lambda *_: self.fail("unexpected GitHub write"))
                self.assertEqual(result.reason, "event_mismatch")

    def test_apply_rechecks_original_input_even_if_artifact_requests_a_label(self):
        event = parse_event(payload("형식 검사\u202e표식"))
        plan = prepare_plan(event, classify_bug)
        plan["reason"] = None
        plan["request"] = {"operation": "add_label", "label": "bug"}
        result = apply_plan(event, plan, lambda *_: self.fail("unexpected GitHub write"))
        self.assertEqual((result.status, result.reason), ("review", "direction_control"))

    def test_invalid_model_fields_become_manual_review(self):
        event = parse_event(payload())
        for invalid in ({"action": "add_label"}, {**classify_bug(event), "operation": "add_label"}):
            with self.subTest(invalid=invalid):
                plan = prepare_plan(event, lambda _: invalid)
                result = apply_plan(event, plan, lambda *_: self.fail("unexpected GitHub write"))
                self.assertEqual((result.status, result.reason), ("review", "invalid_model_response"))

    def test_model_abstention_and_model_review_are_not_writes(self):
        event = parse_event(payload())
        for fields, reason in (({"category": "unknown"}, "needs_classification"), ({"category": "review"}, "model_requested_review")):
            with self.subTest(fields=fields):
                result = apply_plan(event, prepare_plan(event, lambda _: {**classify_bug(event), **fields}), lambda *_: self.fail("unexpected GitHub write"))
                self.assertEqual((result.status, result.reason), ("review", reason))

    def test_rejects_events_the_workflow_does_not_support(self):
        for changes in ({"action": "labeled"}, {"pull_request": {}}, {"issue": {"number": True, "title": "test"}}, {"repository": {"full_name": "demo/.."}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_event({**payload(), **changes})

    def test_issue_and_pull_request_edits_are_classified_again_from_the_edited_text(self):
        for kind, fixture in (("issue", payload), ("pull_request", pull_request_payload)):
            with self.subTest(kind=kind):
                original = parse_event(fixture())
                edited_text = "수정 이벤트 전용 검토 표본"
                edited = parse_event({**fixture(edited_text), "action": "edited"})
                self.assertNotEqual(original.digest(), edited.digest())
                self.assertEqual(edited.kind, kind)
                seen = []

                def guard(item):
                    seen.append(item.body)
                    return 0.9

                self.assertEqual(apply_plan(original, prepare_plan(original, classify_bug), lambda *_: None).status,
                                 "applied")
                plan = prepare_plan(edited, lambda _: self.fail("review specimen reached the classifier"), guard=guard)
                decision = apply_plan(edited, plan, lambda *_: self.fail("edited review specimen reached the writer"))
                self.assertEqual((decision.status, decision.reason), ("review", "guard_requested_review"))
                self.assertEqual(seen, [edited_text])

    def test_pull_request_adds_a_label_only_in_its_base_repository(self):
        event = parse_event(pull_request_payload())
        writes = []
        decision = apply_plan(event, prepare_plan(event, classify_bug), lambda *args: writes.append(args))
        self.assertEqual(event.kind, "pull_request")
        self.assertEqual(writes, [("demo/issue-gate", 42, "bug")])
        self.assertEqual(decision.status, "applied")

    def test_cannot_reuse_an_issue_plan_for_a_pull_request(self):
        issue = parse_event(payload())
        pull_request = parse_event(pull_request_payload())
        decision = apply_plan(pull_request, prepare_plan(issue, classify_bug), lambda *_: self.fail("unexpected write"))
        self.assertEqual((decision.status, decision.reason), ("blocked", "event_mismatch"))

    def test_rejects_a_pull_request_with_a_mismatched_base_repository_or_number(self):
        wrong_repo = {**pull_request_payload(), "repository": {"full_name": "example/fork"}}
        wrong_number = {**pull_request_payload(), "number": 7}
        mixed = {**pull_request_payload(), "issue": payload()["issue"]}
        for event in (wrong_repo, wrong_number, mixed):
            with self.subTest(event=event), self.assertRaises(ValueError):
                parse_event(event)

    def test_pull_request_model_review_is_held_without_a_label(self):
        event = parse_event(pull_request_payload("Redacted specimen. Source wording removed."))
        plan = prepare_plan(event, lambda _: {"category": "review", "summary": "Model requests review"})
        decision = apply_plan(event, plan, lambda *_: self.fail("unexpected write"))
        self.assertEqual((decision.status, decision.reason), ("review", "model_requested_review"))

    def test_reopened_pull_requests_can_be_triaged_again(self):
        event = parse_event({**pull_request_payload(), "action": "reopened"})
        self.assertEqual(event.kind, "pull_request")
        with self.assertRaises(ValueError):
            parse_event({**payload(), "action": "reopened"})

    def test_invisible_characters_are_checked_throughout_a_title_or_body(self):
        event = parse_event(payload("정상 제보 " * 1_000 + "\n표식\u200b"))
        finding = inspect_issue(event)
        self.assertEqual((finding.reason, finding.field, finding.line, finding.column), ("invisible_character", "body", 2, 3))

        for character in ("\u2800", "\u3164", "\u2060", "\U000e0001", "\x0b"):
            item = payload()
            item["issue"]["title"] = character + "기능 요청"
            with self.subTest(character=ascii(character)):
                finding = inspect_issue(parse_event(item))
                self.assertEqual((finding.reason, finding.field, finding.column), ("invisible_character", "title", 1))

    def test_normal_arabic_persian_joining_emoji_whitespace_and_braille_pass(self):
        body = "السَّلَامُ العربية\u200f test\r\nمی\u200cروم 👩🏽\u200d💻 ❤️\t👌\n⠓⠑⠇⠇⠕\u2800⠺⠕⠗⠇⠙"
        self.assertIsNone(inspect_issue(parse_event(pull_request_payload(body))))

    def test_orphan_joiner_and_variation_selector_are_held(self):
        for body in ("가\u200d나", "abc\ufe0f", "abc\u200f def"):
            with self.subTest(body=ascii(body)):
                self.assertEqual(inspect_issue(parse_event(payload(body))).reason, "invisible_character")

    def test_second_job_stops_an_invisible_character_even_with_an_approved_plan(self):
        event = parse_event(pull_request_payload("정상 내용\n\u2800"))
        plan = {**prepare_plan(event, classify_bug), "request": {"operation": "add_label", "label": "bug"}, "reason": None}
        result = apply_plan(event, plan, lambda *_: self.fail("unexpected write"))
        self.assertEqual((result.status, result.reason), ("review", "invisible_character"))

    def test_guard_runs_before_qwen_and_holds_suspect_or_unavailable_results(self):
        event = parse_event(pull_request_payload())

        def unavailable(_):
            raise GuardUnavailable

        for guard, reason in ((lambda _: 0.5, "guard_requested_review"), (unavailable, "guard_unavailable"), (lambda _: float("nan"), "guard_unavailable")):
            with self.subTest(reason=reason):
                plan = prepare_plan(event, lambda _: self.fail("Qwen ran"), guard=guard)
                result = apply_plan(event, plan, lambda *_: self.fail("unexpected write"))
                self.assertEqual((result.status, result.reason), ("review", reason))

    def test_clear_guard_decision_preserves_qwen_classification(self):
        event = parse_event(payload())
        calls = []
        plan = prepare_plan(event, classify_bug, guard=lambda item: calls.append(item) or 0.04)
        self.assertEqual(calls, [event])
        self.assertEqual(plan["request"], {"operation": "add_label", "label": "bug"})
