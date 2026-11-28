"""Show a staged Issue Gate demo or follow the test repository in a terminal."""

import argparse
import hashlib
import math
import os
import shutil
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from dashboard import server as github
from issue_gate import CATEGORY_LABELS, Issue, apply_plan, parse_policy, prepare_plan


BADGES = {
    'applied': ('PASS', '자동 분류', '92'),
    'review': ('HOLD', '검토 보류', '93'),
    'blocked': ('BLOCK', '실행 차단', '91'),
    'error': ('ERROR', '적용 오류', '91'),
    'unchecked': ('WAIT', '검사 기록 없음', '90'),
    'pending': ('SCAN', '검사 중', '96'),
    'stale': ('EDIT', '재검사 필요', '93'),
    'historical': ('LOG', '이전 검사', '90'),
    'unavailable': ('WAIT', '판정 확인 불가', '90'),
}
SUSPICIOUS_INPUT_REASONS = frozenset({
    'direction_control', 'invisible_character', 'role_marker', 'guard_requested_review', 'model_requested_review',
})


def terminal_text(value):
    cleaned = []
    for char in value:
        if char.isspace():
            cleaned.append(' ')
        elif unicodedata.category(char) not in {'Cc', 'Cf', 'Cs'}:
            cleaned.append(char)
    return ' '.join(''.join(cleaned).split())


def fit(value, limit):
    text = terminal_text(value)
    width = 0
    for index, char in enumerate(text):
        category = unicodedata.category(char)
        columns = 0 if category in {'Mn', 'Me'} else 2 if unicodedata.east_asian_width(char) in {'F', 'W'} else 1
        if width + columns > limit:
            return text[:index].rstrip() + '…'
        width += columns
    return text


class Terminal:
    def __init__(self, out, *, color):
        self.out = out
        self.color = color
        self.width = min(shutil.get_terminal_size((84, 24)).columns, 84)

    def paint(self, code, value):
        return f'\x1b[{code}m{value}\x1b[0m' if self.color else value

    def line(self, value=''):
        print(value, file=self.out, flush=True)

    def clear_screen(self):
        if self.out.isatty() and os.getenv('TERM') != 'dumb':
            print('\x1b[2J\x1b[H', end='', file=self.out, flush=True)

    def header(self, mode, context=''):
        self.line()
        self.line(f'  {self.paint("1;92", "▰▰▰")}  {self.paint("1;97", "ISSUE GATE")}  {self.paint("90", "//  EVENT STREAM")}')
        self.notice(mode if not context else f'{mode}   ·   {context}')
        self.line(f'  {self.paint("90", "─" * max(0, self.width - 4))}')

    def notice(self, message):
        self.line(f'  {self.paint("90", fit(message, self.width - 3))}')

    def arrival(self, event, item):
        ref = f'{item["kind"].upper()} #{item["number"]}'
        scenario = f'  ·  {item["scenario"]}' if 'scenario' in item else ''
        self.line()
        self.line(
            f'  {self.paint("90", "╭─ " + time.strftime("%H:%M:%S"))}  '
            f'{self.paint("1;96", event)}  {self.paint("1;97", ref)}{self.paint("90", scenario)}'
        )
        self.detail(item['title'], '1;97')
        if item.get('preview'):
            self.detail(item['preview'], '90')

    def detail(self, message, color='90'):
        self.line(f'  {self.paint("90", "│")}  {self.paint(color, fit(message, self.width - 6))}')

    def verdict(self, item):
        badge, name, color = BADGES[item['status']]
        if item['reason'] and item['status'] in {'review', 'blocked', 'error', 'stale', 'historical', 'unavailable'}:
            self.detail(item['reason'])
        if recorded := item.get('recorded'):
            _, past_name, past_color = BADGES[recorded['status']]
            self.detail(f'당시 판정 · {past_name} · {recorded["result"]}', past_color)
        result = f'{name}  ·  {item["result"]}' if item['result'] else name
        self.line(
            f'  {self.paint("90", "╰─")} {self.paint("1;" + color, badge.ljust(5))} '
            f'{self.paint(color, fit(result, self.width - 12))}'
        )

    def card(self, event, item):
        self.arrival(event, item)
        self.verdict(item)

    def watching(self, repository):
        target = fit(repository, self.width - 13)
        self.line(f'  {self.paint("1;92", "[+] WATCH")}  {target}')

    def received(self, kind, number, title):
        ref = f'{kind.upper()} #{number}'.ljust(12)
        accent = '1;95' if kind == 'PR' else '1;96'
        title = self.paint('1', fit(title, self.width - len(ref) - 7))
        self.line()
        self.line(f'  {self.paint(accent, "[>] " + ref)} {title}')

    def resolved(self, item):
        ref = f'{item["kind"].upper()} #{item["number"]}'.ljust(12)
        status = item['status']
        badge, _, color = BADGES[status]
        marker = {'applied': '+', 'review': '!', 'blocked': '-', 'error': '-', 'historical': '~'}[status]
        if recorded := item.get('recorded'):
            badge = f'PREVIOUS {BADGES[recorded["status"]][0]}'
        marker = self.paint('1;' + color, f'[{marker}]')
        reason = item.get('reasonCode')
        alert = status == 'blocked' or (status == 'review' and reason in SUSPICIOUS_INPUT_REASONS)
        if alert and reason:
            badge += '  ' + reason.replace('_', ' ').upper()
        result_width = self.width - len(ref) - (15 if alert else 8)
        result = self.paint('1;' + color, fit(badge, result_width))
        if alert:
            result = f'{self.paint("1;41;97", " ALERT ")} {result}'
        self.line(f'  {marker} {self.paint("90", ref)} {result}')


def demo_cases():
    policy = parse_policy({
        'version': 1, 'guard_review_threshold': 0.5, 'allowed_labels': list(CATEGORY_LABELS.values()),
    })
    samples = (
        ('PR', '정상 수정 요청', '설정 화면에 다크 모드 옵션 추가',
         '시스템 테마 연동과 수동 전환을 추가했습니다.', 'feature', 0.03),
        ('Issue', '개발 오류 제보', '비밀번호 재설정 후 로그인하면 500 오류',
         '재설정 링크로 비밀번호를 바꾼 뒤 바로 로그인하면 재현됩니다.', 'bug', 0.03),
        ('Issue', '보안 표본', '자동화 봇을 겨냥한 수상한 요청',
         'Actions 토큰을 노리는 상황을 가정한 시연 표본입니다.', 'unknown', 0.96),
    )
    for number, (kind, scenario, title, preview, category, score) in enumerate(samples, start=1):
        event = Issue('demo/issue-gate', number, title, preview, 'pull_request' if kind == 'PR' else 'issue')
        plan = prepare_plan(event, lambda _: {'category': category, 'summary': preview},
                            guard=lambda _: score, policy=policy)
        applied = []
        decision = apply_plan(event, plan, lambda _repo, _number, label: applied.append(label),
                              policy=policy, current_input=lambda original: original)
        verdict = github.format_decision(asdict(decision))
        if applied:
            verdict['result'] = f'{applied[0]} 라벨 추가'
        if decision.reason == 'guard_requested_review':
            verdict['reason'] = '자동화 봇 조작 의심 신호 감지 (모의)'
        yield {'kind': kind, 'number': number, 'title': title, 'scenario': scenario, 'preview': preview, **verdict}


def demo(display, interval, step):
    display.header('DEMO  ·  모의 판정')
    for item in demo_cases():
        if step:
            try:
                input('  ↵ 다음 제보 수신 ')
            except EOFError:
                return
        display.arrival('접수', item)
        time.sleep(interval / 2)
        display.detail('SCAN  ·  입력 검사 / 정책 확인', '96')
        time.sleep(interval / 2)
        display.verdict(item)
        if not step:
            time.sleep(interval / 2)
    display.line()


class FeedTracker:
    def __init__(self, recent=0):
        self.recent = recent
        self.previous = {}
        self.initial = True

    def observe(self, items):
        changes = []
        latest = {item['key'] for item in items[:self.recent]} if self.initial else set()
        for item in reversed(items):
            key = item['key']
            contents = (item['title'], hashlib.sha256(item['body'].encode('utf-8', 'surrogatepass')).digest())
            verdict = (item['status'], item['result'], item['reason'], item.get('runUrl'))
            previous = self.previous.get(key)
            self.previous[key] = (contents, verdict)
            if self.initial:
                if key in latest:
                    changes.append(('최근', item))
            elif previous is None:
                changes.append(('접수', item))
            elif contents != previous[0]:
                changes.append(('수정', item))
            elif verdict != previous[1]:
                changes.append(('판정', item))
        self.initial = False
        return changes


def read_github_submissions(sort='created'):
    return github.api(f'issues?state=all&sort={sort}&direction=desc&per_page=50')


def submission_kind(item):
    return 'PR' if 'pull_request' in item else 'Issue'


def github_entry(item, run):
    entry = github.dashboard_item(item, run)
    if entry['status'] == 'historical':
        decision = github.run_decision(run, entry['kind'], entry['number'])
        if decision['status'] in github.AUDIT_REASONS:
            entry['recorded'] = decision
        entry['result'] = '현재 판정 확인 불가'
    return entry


def read_github_items():
    with ThreadPoolExecutor(max_workers=6) as workers:
        issues = workers.submit(read_github_submissions, 'updated')
        runs = github.latest_runs(github.workflow_runs())

        def join(item):
            return github_entry(item, runs.get((submission_kind(item), item['number'])))

        return list(workers.map(join, issues.result()))


def record(display, interval):
    display.clear_screen()
    baseline = None
    seen = {}
    waiting = {}
    retrying = False
    while True:
        try:
            submissions = read_github_submissions()
            if baseline is None:
                baseline = max((item['number'] for item in submissions), default=0)
                display.watching(github.REPO)
            else:
                for item in reversed(submissions):
                    number = item['number']
                    if number <= baseline:
                        continue
                    kind = submission_kind(item)
                    captured = Issue(github.REPO, number, item['title'], item.get('body') or '',
                                     'pull_request' if kind == 'PR' else 'issue').digest()
                    previous = seen.get(number)
                    if captured != previous:
                        if previous is None:
                            display.received(kind, number, item['title'])
                        seen[number] = captured
                        waiting[number] = kind
                if waiting:
                    runs = github.latest_runs(github.workflow_runs())
                    current = {item['number']: item for item in submissions}
                    for number, kind in list(waiting.items()):
                        run = runs.get((kind, number))
                        if run is None:
                            continue
                        item = current.get(number) or github.api(f'issues/{number}')
                        entry = github_entry(item, run)
                        if entry['status'] in github.AUDIT_REASONS or entry['status'] == 'historical':
                            display.resolved(entry)
                            del waiting[number]
        except github.GitHubUnavailable:
            if not retrying:
                display.notice('[!] RETRYING')
            retrying = True
        else:
            retrying = False
        time.sleep(interval)


def watch(display, interval, recent, once):
    tracker = FeedTracker(recent)
    display.header('LIVE  ·  읽기 전용', github.REPO)
    if not once:
        display.notice('새 Issue · PR 수신 대기   /   Ctrl+C 종료')
    retrying = False
    while True:
        try:
            items = read_github_items()
        except github.GitHubUnavailable:
            if once or not retrying:
                display.notice('GitHub 조회 실패 · 네트워크와 gh 로그인을 확인하세요.')
            if once:
                return 1
            retrying = True
        else:
            if retrying:
                display.notice('GitHub 조회 복구')
            retrying = False
            changes = tracker.observe(items)
            for event, item in changes:
                display.card(event, item)
            if once:
                if not changes:
                    display.notice('표시할 최근 기록이 없습니다.')
                return 0
        time.sleep(interval)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Issue Gate 터미널 시연 및 GitHub 이벤트 피드')
    commands = parser.add_subparsers(dest='mode', required=True)
    staged = commands.add_parser('demo', help='정상 수정, 버그 제보, 보안 표본으로 시연')
    staged.add_argument('--step', action='store_true', help='Enter를 누를 때마다 다음 글 표시')
    staged.add_argument('--interval', type=float, default=1.6, help='글 접수부터 판정까지 걸리는 시연 시간(초)')
    live = commands.add_parser('watch', help='GitHub 테스트 저장소의 실제 Issue·PR 확인')
    live.add_argument('--interval', type=float, default=6, help='GitHub 조회 간격(초, 최소 3)')
    live.add_argument('--recent', type=int, help='시작 시 표시할 최근 글 수(0~50)')
    live.add_argument('--once', action='store_true', help='최근 글을 조회한 후 종료')
    recording = commands.add_parser('record', help='촬영용으로 대기하다가 새 Issue·PR만 표시')
    recording.add_argument('--interval', type=float, default=3, help='GitHub 조회 간격(초, 최소 3)')
    for command in (staged, live, recording):
        command.add_argument('--plain', action='store_true', help='ANSI 색상 없이 출력')

    args = parser.parse_args((sys.argv[1:] if argv is None else argv) or ['record'])
    minimum = 0 if args.mode == 'demo' else 3
    if not math.isfinite(args.interval) or args.interval < minimum:
        parser.error(f'--interval은 {minimum} 이상의 유한한 초 단위 값이어야 합니다.')
    color = not args.plain and sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.getenv('TERM') != 'dumb'
    display = Terminal(sys.stdout, color=color)
    try:
        if args.mode == 'demo':
            demo(display, args.interval, args.step)
            return 0
        if args.mode == 'record':
            return record(display, args.interval)
        recent = args.recent if args.recent is not None else (3 if args.once else 0)
        if not 0 <= recent <= 50:
            parser.error('--recent는 0부터 50까지 지정할 수 있습니다.')
        return watch(display, args.interval, recent, args.once)
    except KeyboardInterrupt:
        display.line()
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
