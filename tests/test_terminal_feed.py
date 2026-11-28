import io
import unittest
from unittest.mock import patch

from dashboard.server import REPO
from terminal_feed import FeedTracker, Terminal, demo_cases, read_github_items, record, terminal_text


def item(**fields):
    return {
        'key': 'Issue-12', 'kind': 'Issue', 'number': 12, 'title': '로그인 오류',
        'body': '재현 절차', 'status': 'pending', 'reason': '', 'result': '', **fields,
    }


class TerminalFeedTests(unittest.TestCase):
    def test_demo_labels_a_feature_and_bug_and_holds_the_suspicious_sample(self):
        cases = list(demo_cases())
        self.assertEqual([(case['kind'], case['status'], case['result']) for case in cases], [
            ('PR', 'applied', 'enhancement 라벨 추가'),
            ('Issue', 'applied', 'bug 라벨 추가'),
            ('Issue', 'review', '라벨 변경 없음'),
        ])
        self.assertIn('모의', cases[2]['reason'])

    def test_watch_observes_changes_without_repeating_a_poll(self):
        tracker = FeedTracker()
        record = item()
        self.assertEqual(tracker.observe([record]), [])
        new = item(key='PR-13', number=13, kind='PR')
        self.assertEqual(tracker.observe([new, record]), [('접수', new)])
        self.assertEqual(tracker.observe([new, record]), [])

        settled = {**new, 'status': 'applied', 'result': 'bug 라벨 추가'}
        self.assertEqual(tracker.observe([settled, record]), [('판정', settled)])
        edited = {**settled, 'body': '수정한 재현 절차', 'status': 'stale'}
        self.assertEqual(tracker.observe([edited, record]), [('수정', edited)])
        self.assertEqual(tracker.observe([edited, record]), [])

    def test_watch_recents_use_snapshot_label_in_chronological_order(self):
        tracker = FeedTracker(recent=2)
        records = [item(key=f'Issue-{number}', number=number) for number in (13, 12, 11)]
        self.assertEqual(tracker.observe(records), [('최근', records[1]), ('최근', records[0])])
        self.assertEqual(tracker.observe(records), [])

    def test_github_reader_matches_pr_and_issue_to_their_own_workflow(self):
        issue = {'number': 12, 'title': 'issue'}
        pr = {'number': 13, 'title': 'pr', 'pull_request': {}}
        with patch('terminal_feed.github.api', return_value=[pr, issue]) as api, \
             patch('terminal_feed.github.workflow_runs', return_value=[]), \
             patch('terminal_feed.github.latest_runs', return_value={('PR', 13): 'pr', ('Issue', 12): 'issue'}), \
             patch('terminal_feed.github.dashboard_item', side_effect=lambda row, run: {
                 'status': 'pending', 'number': row['number'], 'run': run,
             }):
            self.assertEqual([(row['number'], row['run']) for row in read_github_items()], [(13, 'pr'), (12, 'issue')])
            self.assertIn('sort=updated', api.call_args.args[0])

    def test_terminal_escapes_input_and_keeps_status_legible_without_color(self):
        payload = '정상\x1b[2J\u202e\x07\n제목'
        self.assertEqual(terminal_text(payload), '정상[2J 제목')
        output = io.StringIO()
        display = Terminal(output, color=False)
        display.card('판정', item(title=payload, status='review', result='라벨 변경 없음'))
        self.assertIn('HOLD', output.getvalue())
        self.assertIn('검토 보류', output.getvalue())
        self.assertIn('라벨 변경 없음', output.getvalue())
        self.assertNotIn('\x1b', output.getvalue())
        self.assertNotIn('\u202e', output.getvalue())

    def test_historical_verdict_is_not_presented_as_current(self):
        output = io.StringIO()
        Terminal(output, color=False).card('최근', item(
            status='historical', recorded={'status': 'applied', 'result': 'bug 라벨 추가'},
        ))
        self.assertIn('이전 검사', output.getvalue())
        self.assertIn('당시 판정 · 자동 분류 · bug 라벨 추가', output.getvalue())
        self.assertNotIn('PASS', output.getvalue())

    def test_record_arms_silently_and_follows_new_issue_and_pr_once(self):
        output = io.StringIO()
        old = {'number': 12, 'title': '기존 글'}
        issue = {'number': 13, 'title': '로그인 화면에서 500 오류'}
        pr = {'number': 14, 'title': '설정 화면 개선', 'pull_request': {}}
        snapshots = iter(([old], [{**old, 'title': '기존 글 수정'}], [issue, old], [pr, issue, old], [pr, issue, old]))
        runs = {('Issue', 13): 'issue-run', ('PR', 14): 'pr-run'}

        def wait(_):
            if reader.call_count == 2:
                self.assertEqual(' '.join(output.getvalue().split()), f'[+] WATCH {REPO}')
                workflow_runs.assert_not_called()
            if reader.call_count == 3:
                self.assertIn('ISSUE #13', output.getvalue())
                self.assertIn('로그인 화면에서 500 오류', output.getvalue())
                self.assertNotIn('PASS', output.getvalue())
            if reader.call_count == 5:
                raise KeyboardInterrupt

        with patch('terminal_feed.read_github_submissions', side_effect=snapshots) as reader, \
             patch('terminal_feed.github.workflow_runs', return_value=[]) as workflow_runs, \
             patch('terminal_feed.github.latest_runs', side_effect=[{}, runs]), \
             patch('terminal_feed.github_entry', side_effect=[
                 item(number=13, status='applied', result='bug 라벨 추가'),
                 item(number=14, kind='PR', status='review', result='라벨 변경 없음'),
             ]), patch('terminal_feed.time.sleep', side_effect=wait):
            with self.assertRaises(KeyboardInterrupt):
                record(Terminal(output, color=False), interval=3)

        text = output.getvalue()
        lines = [' '.join(line.split()) for line in text.splitlines() if line.strip()]
        self.assertEqual(lines, [
            f'[+] WATCH {REPO}',
            '[>] ISSUE #13 로그인 화면에서 500 오류',
            '[>] PR #14 설정 화면 개선',
            '[+] ISSUE #13 PASS',
            '[!] PR #14 HOLD',
        ])

    def test_record_clears_terminal_once_before_watching(self):
        output = io.StringIO()
        with patch.object(output, 'isatty', return_value=True), \
             patch.dict('os.environ', {'TERM': 'xterm-256color'}), \
             patch('terminal_feed.read_github_submissions', return_value=[]), \
             patch('terminal_feed.time.sleep', side_effect=[None, KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                record(Terminal(output, color=False), interval=3)

        self.assertEqual(output.getvalue(), f'\x1b[2J\x1b[H  [+] WATCH  {REPO}\n')

    def test_record_alerts_when_a_previously_passed_issue_is_edited(self):
        output = io.StringIO()
        original = {'number': 15, 'title': '로그인 오류', 'body': '재현 정보'}
        edited = {**original, 'body': '새 검사 표본'}
        with patch('terminal_feed.read_github_submissions', side_effect=[[], [original], [edited], [edited], [edited]]), \
             patch('terminal_feed.github.workflow_runs', return_value=[]), \
             patch('terminal_feed.github.latest_runs', return_value={('Issue', 15): 'run'}), \
             patch('terminal_feed.github_entry', side_effect=[
                 item(number=15, status='applied'),
                 item(number=15, status='stale'),
                 item(number=15, status='review', reasonCode='direction_control'),
             ]) as entry, patch('terminal_feed.time.sleep', side_effect=[None] * 4 + [KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                record(Terminal(output, color=True), interval=3)

        screen = output.getvalue()
        self.assertEqual(screen.count('[>] ISSUE #15'), 1)
        self.assertEqual(screen.count('\x1b[1;41;97m ALERT '), 1)
        self.assertIn('HOLD DIRECTION CONTROL', screen)
        self.assertLess(screen.index('PASS'), screen.index('ALERT'))
        self.assertEqual(entry.call_count, 3)
