import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dashboard.server import latest_runs, read_decision


class DashboardTests(unittest.TestCase):
    def test_dashboard_replaces_an_outdated_verdict_with_recheck_status(self):
        from dashboard.server import REPO, dashboard_item
        from issue_gate import Issue

        issue = {'number': 7, 'title': '로그인 오류', 'body': '수정된 본문', 'labels': [{'name': 'bug'}]}
        previous = {'status': 'applied', 'result': 'bug 라벨 추가', 'reason': '이전 결과',
                    'policy': {'allowed_labels': ['bug']}, 'runUrl': 'https://github.com/example/run'}
        current_digest = Issue(REPO, 7, issue['title'], issue['body']).digest()
        with patch('dashboard.server.run_decision', return_value={**previous, 'eventDigest': current_digest}):
            self.assertEqual(dashboard_item(issue, {})['status'], 'applied')
        with patch('dashboard.server.run_decision', return_value={**previous, 'eventDigest': 'a' * 64}):
            item = dashboard_item(issue, {})
        self.assertEqual(item['status'], 'stale')
        self.assertTrue(item['inputChanged'])
        self.assertEqual(item['labels'], ['bug'])
        self.assertNotEqual(item['result'], previous['result'])
        self.assertNotIn('policy', item)
        self.assertEqual(item['runUrl'], previous['runUrl'])
        with patch('dashboard.server.run_decision', return_value=previous.copy()):
            legacy = dashboard_item(issue, {})
        self.assertEqual(legacy['status'], 'historical')
        self.assertNotEqual(legacy['result'], previous['result'])
        self.assertEqual(legacy['runUrl'], previous['runUrl'])

    def test_contributor_score_exposes_each_factor_without_double_counting_the_current_repo(self):
        from urllib.parse import parse_qs, urlsplit

        from dashboard.server import REPO, contributor_score

        opened = '2026-11-27T14:00:00Z'
        created = '2025-11-27T14:00:00Z'
        search_counts = {
            f'is:public is:issue author:contributor created:<{opened}': 6,
            f'is:public is:pr is:merged -repo:{REPO} author:contributor merged:<{opened}': 4,
            f'repo:{REPO} is:pr is:merged author:contributor merged:<{opened}': 3,
        }

        def github(endpoint, *flags):
            if endpoint == f'repos/{REPO}/pulls/8':
                return {'created_at': opened, 'user': {'id': 17}}
            if endpoint == 'user/17':
                return {'id': 17, 'login': 'contributor', 'created_at': created, 'type': 'User'}
            query = parse_qs(urlsplit(endpoint).query)
            self.assertEqual(query['per_page'], ['1'])
            return {'total_count': search_counts[query['q'][0]], 'incomplete_results': False}

        with patch('dashboard.server.github_json', side_effect=github):
            result = contributor_score(REPO, 8)
        self.assertEqual((result['status'], result['score'], result['joinedAt'], result['asOf']),
                         ('available', 37, created, opened))
        self.assertEqual([(factor['value'], factor['points'], factor['maximum']) for factor in result['factors']],
                         [(365, 5, 15), (6, 9, 15), (4, 8, 30), (3, 15, 40)])

    def test_contributor_score_caps_activity_and_keeps_partial_counts_unscored(self):
        from dashboard.server import REPO, contributor_score

        incomplete = False

        def github(endpoint, *flags):
            if endpoint == f'repos/{REPO}/pulls/9':
                return {'created_at': '2026-11-27T14:00:00Z', 'user': {'id': 18}}
            if endpoint == 'user/18':
                return {'id': 18, 'login': 'contributor', 'created_at': '2015-01-01T00:00:00Z', 'type': 'User'}
            return {'total_count': 900, 'incomplete_results': incomplete and 'is%3Aissue' in endpoint}

        with patch('dashboard.server.github_json', side_effect=github):
            self.assertEqual(contributor_score(REPO, 9)['score'], 100)
            incomplete = True
            self.assertEqual(contributor_score(REPO, 9), {'status': 'partial'})
        with patch('dashboard.server.github_json', return_value={'user': {'id': 18, 'type': 'Bot'}}):
            self.assertEqual(contributor_score(REPO, 9), {'status': 'automation'})

    def test_contribution_history_connects_only_matching_prior_merged_prs(self):
        from urllib.parse import parse_qs, urlsplit

        from dashboard.server import contribution_history, REPO

        author = {'login': 'octocat', 'id': 8}
        created_at = '2026-11-27T14:00:00Z'
        repository_url = f'https://api.github.com/repos/{REPO}'
        def candidate(number, *, user=author, merged='2026-11-26T14:00:00Z', repo_url=repository_url):
            return {'number': number, 'title': f'Changes in #{number}', 'user': user,
                    'repository_url': repo_url, 'pull_request': {'merged_at': merged}}

        candidates = [
            candidate(7), candidate(6), candidate(5), candidate(4, user={'login': 'other', 'id': 10}),
            candidate(3, merged=None), candidate(2, merged=created_at),
            candidate(1, repo_url='https://api.github.com/repos/other/project'),
        ]
        files = {
            7: [[{'filename': 'auth/login.py', 'status': 'renamed', 'previous_filename': 'auth/old.py'}]],
            6: [[{'filename': 'auth/old.py', 'status': 'modified'}]],
            5: [[{'filename': 'docs/login.py', 'status': 'modified'}]],
        }
        def github(endpoint, *flags):
            if endpoint.startswith('search/issues?'):
                query = parse_qs(urlsplit(endpoint).query)['q'][0]
                self.assertIn(f'repo:{REPO} is:pr is:merged author:octocat merged:<{created_at}', query)
                return {'total_count': len(candidates), 'incomplete_results': False, 'items': candidates}
            if endpoint == f'repos/{REPO}/pulls/7':
                return {'user': author, 'created_at': created_at}
            number = int(endpoint.rsplit('/files', 1)[0].rsplit('/', 1)[1])
            return files[number]

        with patch('dashboard.server.github_json', side_effect=github):
            result = contribution_history(REPO, 7)
        self.assertEqual(result['matchedFiles'], 1)
        self.assertEqual(result['matches'], [{
            'number': 6, 'title': 'Changes in #6', 'url': f'https://github.com/{REPO}/pull/6',
            'files': ['auth/login.py'], 'mergedAt': '2026-11-26T14:00:00Z',
        }])

    def test_incomplete_lookups_are_visible_and_missing_author_has_its_own_status(self):
        from dashboard.server import contribution_history, GitHubUnavailable, REPO

        with patch('dashboard.server.github_json', return_value={'user': None}):
            self.assertEqual(contribution_history(REPO, 10), {'status': 'unknown_author'})

        author = {'login': 'test-user', 'id': 99}
        def github(endpoint, *flags):
            if endpoint == f'repos/{REPO}/pulls/11':
                return {'user': author, 'created_at': '2026-11-27T14:00:00Z'}
            if endpoint.startswith('search/issues?'):
                return {'total_count': 400, 'incomplete_results': True, 'items': [{
                    'number': 10, 'title': 'Bug fix', 'user': author, 'repository_url': f'https://api.github.com/repos/{REPO}',
                    'pull_request': {'merged_at': '2026-11-26T14:00:00Z'},
                }]}
            if f'repos/{REPO}/pulls/11/files?' in endpoint:
                return [[{'filename': 'auth/login.py', 'status': 'modified'}]]
            raise GitHubUnavailable

        with patch('dashboard.server.github_json', side_effect=github):
            result = contribution_history(REPO, 11)
        self.assertEqual(result['matches'], [])
        self.assertTrue(result['limited'])
        self.assertTrue(result['incomplete'])

    def test_latest_run_is_bound_to_the_item_number_and_event_type(self):
        run = {
            'path': '.github/workflows/issue-gate.yml',
            'display_title': 'Issue Gate · Issue #12',
            'created_at': '2026-11-27T14:00:00Z',
            'event': 'issues',
            'run_attempt': 1,
        }
        runs = [
            {**run, 'id': 1},
            {**run, 'id': 2, 'created_at': '2026-11-27T14:01:00Z'},
            {**run, 'id': 3, 'event': 'pull_request_target'},
            {**run, 'id': 4, 'display_title': 'Issue Gate · PR #12', 'event': 'pull_request_target'},
            {**run, 'id': 5, 'path': '.github/workflows/other.yml'},
        ]
        self.assertEqual({key: value['id'] for key, value in latest_runs(runs).items()}, {
            ('Issue', 12): 2, ('PR', 12): 4,
        })

    def test_only_the_final_apply_step_can_confirm_a_review(self):
        payload = json.dumps({'status': 'review', 'reason': 'guard_requested_review', 'label': None, 'finding': None})
        job = 'Validate and apply issue label'
        line = f'{job}\tCheck the event target and apply approved labels\t2026-11-27T14:00:00Z {payload}'
        other_step = line.replace('Check the event target and apply approved labels', 'Set up job')
        self.assertIsNone(read_decision(other_step, job))
        self.assertEqual(read_decision(f'{other_step}\n{line}', job), {
            'status': 'review',
            'reason': '전용 탐지 모델이 프롬프트 인젝션 의심으로 판정함',
            'result': '라벨 변경 없음',
        })

    def test_published_decision_requires_the_matching_target_and_policy(self):
        from dashboard.server import read_audit
        from issue_gate import parse_policy

        settings = {'version': 1, 'guard_review_threshold': 0.4, 'allowed_labels': ['bug']}
        audit = {
            'version': 1,
            'target': {'repository': 'eunseulhong/ossai', 'kind': 'pull_request', 'number': 7},
            'event_digest': 'a' * 64,
            'policy': {**settings, 'digest': parse_policy(settings).digest()},
            'decision': {'status': 'applied', 'reason': None, 'label': 'bug', 'finding': None},
        }
        self.assertIsNone(read_audit(audit, 'PR', 6))
        self.assertIsNone(read_audit(audit, 'Issue', 7))
        self.assertEqual(read_audit(audit, 'PR', 7)['policy'], settings)
        unapproved = {**audit, 'decision': {**audit['decision'], 'label': 'question'}}
        self.assertIsNone(read_audit(unapproved, 'PR', 7))

    def test_history_keeps_older_matching_runs(self):
        from dashboard.server import grouped_runs

        base = {'path': '.github/workflows/issue-gate.yml', 'event': 'pull_request_target', 'run_attempt': 1}
        runs = [
            {**base, 'id': 1, 'created_at': '2026-11-27T14:00:00Z', 'display_title': 'Issue Gate · PR #7'},
            {**base, 'id': 3, 'created_at': '2026-11-27T14:02:00Z', 'display_title': 'Issue Gate · PR #6'},
            {**base, 'id': 2, 'created_at': '2026-11-27T14:01:00Z', 'display_title': 'Issue Gate · PR #7'},
        ]
        self.assertEqual([run['id'] for run in grouped_runs(runs)['PR', 7]], [2, 1])

    def test_history_prefers_the_final_job_artifact_and_preserves_legacy_logs(self):
        from dashboard.server import REPO, completed_decision
        from gate_cli import report_decision
        from issue_gate import Decision, Issue, parse_policy

        settings = {'version': 1, 'guard_review_threshold': 0.4, 'allowed_labels': ['bug']}
        job = {'id': 40, 'name': 'Validate and apply issue label', 'conclusion': 'success', 'steps': [
            {'name': 'Check the event target and apply approved labels', 'conclusion': 'success'},
            {'name': 'Publish the final Issue Gate decision', 'conclusion': 'success'},
        ]}
        with TemporaryDirectory() as folder:
            artifact = Path(folder) / 'decision.json'
            with patch('builtins.print'), patch.dict('os.environ', {'GITHUB_STEP_SUMMARY': ''}):
                report_decision(Issue(REPO, 12, 'title', 'body'), Decision('applied', label='bug'),
                                audit_path=artifact, policy=parse_policy(settings))
            log = 'Validate and apply issue label\tCheck the event target and apply approved labels\t2026-11-27T14:00:00Z '
            log += json.dumps({'status': 'review', 'reason': 'guard_requested_review', 'label': None, 'finding': None})

            def github_cli(command, *args):
                if command == 'run' and args[0] == 'download':
                    (Path(args[-1]) / 'decision.json').write_bytes(artifact.read_bytes())
                    return ''
                return log

            with patch('dashboard.server.api', return_value={'jobs': [job]}), patch('dashboard.server.gh', side_effect=github_cli):
                self.assertEqual(completed_decision(500, 1, 'Issue', 12)['policy'], settings)
                job['steps'].pop()
                self.assertEqual(completed_decision(500, 2, 'Issue', 12)['status'], 'review')
        completed_decision.cache_clear()

    def test_current_runs_never_replace_an_unavailable_audit_with_legacy_logs(self):
        from dashboard.server import REPO, GitHubUnavailable, run_decision
        from gate_cli import report_decision
        from issue_gate import Decision, Issue, parse_policy

        name = 'Validate and apply issue label'
        apply_step = {'name': 'Check the event target and apply approved labels', 'conclusion': 'success'}
        audit_step = 'Publish the final Issue Gate decision'
        log = f'{name}\t{apply_step["name"]}\t2026-11-27T14:00:00Z '
        log += json.dumps({'status': 'review', 'reason': 'guard_requested_review', 'label': None, 'finding': None})
        settings = {'version': 1, 'guard_review_threshold': 0.4, 'allowed_labels': ['bug']}
        with TemporaryDirectory() as folder:
            wrong_target = Path(folder) / 'wrong-target.json'
            with patch('builtins.print'), patch.dict('os.environ', {'GITHUB_STEP_SUMMARY': ''}):
                report_decision(Issue(REPO, 99, 'title', 'body'), Decision('applied', label='bug'),
                                audit_path=wrong_target, policy=parse_policy(settings))
            for attempt, case in enumerate(('missing', 'malformed', 'wrong target', 'upload failed', 'upload skipped'), 1):
                with self.subTest(case=case):
                    def github_cli(command, subcommand, *args):
                        if subcommand == 'view':
                            return log
                        if case == 'missing':
                            raise GitHubUnavailable
                        artifact = Path(args[-1]) / 'decision.json'
                        artifact.write_bytes(wrong_target.read_bytes() if case == 'wrong target' else b'invalid json')
                        return ''

                    conclusion = {'upload failed': 'failure', 'upload skipped': 'skipped'}.get(case, 'success')
                    job = {'id': 40, 'name': name, 'conclusion': 'success' if conclusion == 'success' else 'failure',
                           'steps': [apply_step, {'name': audit_step, 'conclusion': conclusion}]}
                    run = {'id': 501, 'run_attempt': attempt, 'updated_at': '2026-11-27T14:00:00Z', 'status': 'completed'}
                    with patch('dashboard.server.api', return_value={'jobs': [job]}), patch(
                        'dashboard.server.gh', side_effect=github_cli,
                    ) as gh:
                        actual = run_decision(run, 'Issue', 12)
                    self.assertEqual(actual['status'], 'unavailable')
                    expected_calls = [('run', 'download')] if conclusion == 'success' else []
                    self.assertEqual([call.args[:2] for call in gh.call_args_list], expected_calls)

    def test_contribution_search_gaps_are_not_a_verified_empty_history(self):
        from dashboard.server import REPO, contribution_history, merged_pull_paths

        self.addCleanup(merged_pull_paths.cache_clear)

        author = {'login': 'contributor', 'id': 17}
        opened = '2026-11-27T14:00:00Z'
        candidate = {'number': 11, 'user': author, 'repository_url': f'https://api.github.com/repos/{REPO}',
                     'title': 'Previous edit', 'pull_request': {'merged_at': '2026-11-26T14:00:00Z'}}
        cases = (
            ('true zero', 0, [], False),
            ('verified candidate with no overlap', 1, [candidate], False),
            ('missing rows', 1, [], True),
            ('missing items', 1, None, True),
            ('malformed row', 1, [None], True),
            ('filtered row', 1, [{**candidate, 'user': {'id': 99}}], True),
            ('duplicate after filtering', 2, [candidate, candidate], True),
            ('filtered extra row', 1, [candidate, {**candidate, 'number': 10, 'user': {'id': 99}}], True),
        )
        for name, total, rows, incomplete in cases:
            with self.subTest(case=name):
                def github(endpoint, *flags):
                    if endpoint.startswith('search/issues?'):
                        result = {'total_count': total, 'incomplete_results': False}
                        if rows is not None:
                            result['items'] = rows
                        return result
                    if endpoint == f'repos/{REPO}/pulls/12':
                        return {'user': author, 'created_at': opened}
                    number = endpoint.split('/files', 1)[0].rsplit('/', 1)[1]
                    return [[{'filename': f'file-{number}.txt', 'status': 'modified'}]]

                with patch('dashboard.server.github_json', side_effect=github):
                    result = contribution_history(REPO, 12)
                self.assertEqual(result['matches'], [])
                self.assertIs(result['incomplete'], incomplete)

    def test_versioned_audit_rejects_inconsistent_decisions_and_policy(self):
        from dashboard.server import REPO, read_audit
        from issue_gate import parse_policy

        settings = {'version': 1, 'guard_review_threshold': 0.4, 'allowed_labels': ['bug']}
        policy = {**settings, 'digest': parse_policy(settings).digest()}
        decision = {'status': 'review', 'reason': 'role_marker', 'label': None, 'finding': None}
        finding = {'reason': 'role_marker', 'field': 'title', 'line': 1, 'column': None}
        audit = {'version': 1, 'target': {'repository': REPO, 'kind': 'issue', 'number': 12},
                 'event_digest': 'a' * 64, 'policy': policy}
        cases = (
            ('write unconfirmed is not review', {'reason': 'write_failed'}, policy),
            ('write unconfirmed is not blocked', {'status': 'blocked', 'reason': 'write_failed'}, policy),
            ('error requires write reason', {'status': 'error'}, policy),
            ('blocked requires block reason', {'status': 'blocked'}, policy),
            ('applied has no reason', {'status': 'applied', 'label': 'bug'}, policy),
            ('applied has no finding', {'status': 'applied', 'reason': None, 'label': 'bug', 'finding': finding}, policy),
            ('review reason cannot claim invalid policy', {'reason': 'invalid_policy'}, None),
            ('invalid policy has no policy document', {'status': 'blocked', 'reason': 'invalid_policy'}, policy),
            ('other outcomes require a policy document', {}, None),
            ('non-scanner cannot locate finding', {'reason': 'guard_requested_review', 'finding': finding}, policy),
            ('finding must match the reason', {'finding': {**finding, 'reason': 'direction_control'}}, policy),
            ('finding must use current shape', {'finding': {**finding, 'extra': True}}, policy),
            ('finding must include the coordinates keys', {'finding': {'reason': 'role_marker', 'field': 'title'}}, policy),
            ('finding must have real field', {'finding': {**finding, 'field': 'comment'}}, policy),
            ('finding line must be positive', {'finding': {**finding, 'line': 0}}, policy),
            ('finding line cannot be Boolean', {'finding': {**finding, 'line': True}}, policy),
            ('finding column must be positive', {'finding': {**finding, 'column': -1}}, policy),
            ('finding column requires line', {'finding': {**finding, 'line': None, 'column': 2}}, policy),
            ('role marker requires line', {'finding': {**finding, 'line': None}}, policy),
            ('role marker has no column', {'finding': {**finding, 'column': 2}}, policy),
            ('long input has no line', {'reason': 'input_too_long', 'finding': {**finding, 'reason': 'input_too_long'}}, policy),
            ('long input has no column', {'reason': 'input_too_long',
                                          'finding': {**finding, 'reason': 'input_too_long', 'column': 2}}, policy),
            ('direction control requires line', {'reason': 'direction_control',
                                                  'finding': {**finding, 'reason': 'direction_control', 'line': None}}, policy),
            ('direction control requires column', {'reason': 'direction_control',
                                                    'finding': {**finding, 'reason': 'direction_control'}}, policy),
            ('invisible character requires coordinates', {'reason': 'invisible_character',
                                                           'finding': {**finding, 'reason': 'invisible_character', 'line': None}}, policy),
            ('scanner column cannot be Boolean', {'reason': 'invisible_character',
                                                  'finding': {**finding, 'reason': 'invisible_character', 'column': True}}, policy),
            ('finding must be structured', {'finding': 'title'}, policy),
        )
        for name, overrides, document in cases:
            with self.subTest(case=name):
                self.assertIsNone(read_audit({**audit, 'decision': {**decision, **overrides}, 'policy': document}, 'Issue', 12))

    def test_versioned_audit_round_trips_writer_outcomes(self):
        from dashboard.server import REPO, read_audit
        from gate_cli import report_decision
        from issue_gate import Decision, Finding, Issue, REVIEW_REASONS, parse_policy

        settings = {'version': 1, 'guard_review_threshold': 0.4, 'allowed_labels': ['bug']}
        policy = parse_policy(settings)
        event = Issue(REPO, 12, 'Ordinary fixture title', 'Ordinary fixture body')
        blocked_reasons = (
            'invalid_plan', 'policy_mismatch', 'event_mismatch', 'operation_not_allowed',
            'invalid_request', 'label_not_allowed', 'plan_download_failed',
        )
        cases = [
            (Decision('applied', label='bug'), policy, None, 'bug 라벨 추가'),
            (Decision('blocked', 'invalid_policy'), None, None, '라벨 변경 없음'),
            (Decision('error', 'write_failed'), policy, None, '라벨 적용 여부 확인 불가'),
            (Decision('review', 'role_marker', finding=Finding('role_marker', 'title', 2)), policy, '제목 2행', '라벨 변경 없음'),
            (Decision('review', 'invisible_character', finding=Finding('invisible_character', 'body', 2, 3)),
             policy, '본문 2행 3번째 문자', '라벨 변경 없음'),
            (Decision('review', 'direction_control', finding=Finding('direction_control', 'title', 1, 1)),
             policy, '제목 1행 1번째 문자', '라벨 변경 없음'),
            (Decision('review', 'input_too_long', finding=Finding('input_too_long', 'body')), policy, '본문', '라벨 변경 없음'),
            *((Decision('review', reason), policy, None, '라벨 변경 없음') for reason in sorted(REVIEW_REASONS)),
            *((Decision('blocked', reason), policy, None, '라벨 변경 없음') for reason in blocked_reasons),
        ]
        with TemporaryDirectory() as folder, patch('builtins.print'), patch.dict('os.environ', {'GITHUB_STEP_SUMMARY': ''}):
            artifact = Path(folder) / 'decision.json'
            for decision, document, location, expected_result in cases:
                with self.subTest(status=decision.status, reason=decision.reason, location=location):
                    report_decision(event, decision, audit_path=artifact, policy=document)
                    actual = read_audit(json.loads(artifact.read_text()), 'Issue', event.number)
                    self.assertIsNotNone(actual)
                    self.assertEqual((actual['status'], actual['result']), (decision.status, expected_result))
                    self.assertEqual(actual.get('location'), location)
                    self.assertEqual(actual.get('policy'), settings if document is not None else None)
                    self.assertEqual(actual['eventDigest'], event.digest())
                    self.assertEqual(actual.get('reasonCode'), decision.reason)
