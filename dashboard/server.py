"""Serve the Issue Gate dashboard using the local GitHub CLI session."""

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from gate_cli import REASONS, read_json
from issue_gate import CATEGORY_LABELS, REVIEW_REASONS, Issue, parse_policy


REPO = os.environ.get('ISSUE_GATE_REPO', 'eunseulhong/ossai')
GITHUB = f'https://github.com/{REPO}'
DIRECTORY = Path(__file__).resolve().parent
ASSETS = {
    '/': ('index.html', 'text/html'),
    '/index.html': ('index.html', 'text/html'),
    '/app.js': ('app.js', 'text/javascript'),
    '/styles.css': ('styles.css', 'text/css'),
    '/assets/SUIT-Variable.woff2': ('assets/SUIT-Variable.woff2', 'font/woff2'),
    '/assets/WantedSansVariable.woff2': ('assets/WantedSansVariable.woff2', 'font/woff2'),
}
WORKFLOW = '.github/workflows/issue-gate.yml'
RUN_TITLE = re.compile(r'Issue Gate · (Issue|PR) #([1-9][0-9]*)')
APPLY_STEP = 'Check the event target and apply approved labels'
AUDIT_STEP = 'Publish the final Issue Gate decision'
APPLY_JOBS = {'Issue': 'Validate and apply issue label', 'PR': 'Validate and apply PR label'}
EVENTS = {'Issue': 'issues', 'PR': 'pull_request_target'}
AUDIT_REASONS = {
    'applied': {None},
    'review': REVIEW_REASONS,
    'blocked': {'invalid_policy', 'policy_mismatch', 'plan_download_failed', 'invalid_plan',
                'event_mismatch', 'input_changed', 'input_unavailable', 'operation_not_allowed',
                'invalid_request', 'label_not_allowed'},
    'error': {'write_failed'},
}
SCAN_FINDING_REASONS = {'input_too_long', 'direction_control', 'invisible_character', 'role_marker'}
HISTORY_ROUTE = re.compile(r'/api/history/(Issue|PR)/([1-9][0-9]{0,9})')
CONTRIBUTION_ROUTE = re.compile(r'/api/contributions/([1-9][0-9]{0,9})')
CONTRIBUTOR_SCORE_ROUTE = re.compile(r'/api/contributor-score/([1-9][0-9]{0,9})')
GITHUB_LOGIN = re.compile(r'([A-Za-z0-9-]+)(\[bot\])?')
GITHUB_TIMESTAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
CONTRIBUTION_LIMIT = 20
PR_FILES_LIMIT = 3000
SCORE_RULES = (
    ('accountAge', 15, 1095),
    ('publicIssues', 15, 10),
    ('publicMerged', 30, 15),
    ('repositoryMerged', 40, 8),
)
PORT = 8765


class GitHubUnavailable(Exception):
    pass


def gh(*args):
    try:
        completed = subprocess.run(
            ['gh', *args], capture_output=True, text=True, check=True, timeout=25, encoding='utf-8',
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise GitHubUnavailable from error
    return completed.stdout


def github_json(endpoint, *flags):
    try:
        return json.loads(gh('api', '--hostname', 'github.com', '--method', 'GET', endpoint, *flags))
    except ValueError as error:
        raise GitHubUnavailable from error


def api(endpoint, *flags):
    return github_json(f'repos/{REPO}/{endpoint}', *flags)


def github_datetime(value):
    if not isinstance(value, str) or not GITHUB_TIMESTAMP.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None


def search_count(qualifiers):
    result = github_json(f"search/issues?{urlencode({'q': qualifiers, 'per_page': 1})}")
    count = result.get('total_count')
    if result.get('incomplete_results') is not False or type(count) is not int or count < 0:
        return None
    return count


def contributor_score(repository, number):
    """Score the author's visible activity before the selected PR was opened."""
    pull = github_json(f'repos/{repository}/pulls/{number}')
    author = pull.get('user') or {}
    if author.get('type') == 'Bot':
        return {'status': 'automation'}
    if type(author.get('id')) is not int or author['id'] <= 0:
        return {'status': 'unknown_author'}

    profile = github_json(f"user/{author['id']}")
    if profile.get('type') == 'Bot':
        return {'status': 'automation'}
    login = GITHUB_LOGIN.fullmatch(profile.get('login') or '')
    if profile.get('id') != author['id'] or login is None:
        return {'status': 'unknown_author'}
    if login[2]:
        return {'status': 'automation'}

    opened_at, joined_at = pull.get('created_at'), profile.get('created_at')
    opened, joined = github_datetime(opened_at), github_datetime(joined_at)
    if opened is None or joined is None or opened < joined:
        return {'status': 'partial'}

    actor = f'author:{login[1]}'
    merged = f'is:pr is:merged {actor} merged:<{opened_at}'
    queries = (
        f'is:public is:issue {actor} created:<{opened_at}',
        f'is:public is:pr is:merged -repo:{repository} {actor} merged:<{opened_at}',
        f'repo:{repository} {merged}',
    )
    with ThreadPoolExecutor(max_workers=3) as workers:
        counts = list(workers.map(search_count, queries))
    if None in counts:
        return {'status': 'partial'}

    values = [(opened - joined).days, *counts]
    factors = [
        {'key': key, 'value': value, 'points': min(value, cap) * maximum // cap, 'maximum': maximum, 'cap': cap}
        for (key, maximum, cap), value in zip(SCORE_RULES, values)
    ]
    return {
        'status': 'available', 'author': login[1], 'score': sum(factor['points'] for factor in factors),
        'maximum': sum(factor['maximum'] for factor in factors), 'joinedAt': joined_at, 'asOf': opened_at,
        'factors': factors,
    }


def pull_file_paths(repository, number):
    pages = github_json(f'repos/{repository}/pulls/{number}/files?per_page=100', '--paginate', '--slurp')
    paths = {}
    for page in pages:
        for file in page:
            filenames = {file['filename']}
            if file['status'] == 'renamed' and file.get('previous_filename'):
                filenames.add(file['previous_filename'])
            paths[file['filename']] = frozenset(filenames)
    return paths


@lru_cache(maxsize=200)
def merged_pull_paths(repository, number):
    paths = pull_file_paths(repository, number)
    return frozenset().union(*paths.values()), len(paths) >= PR_FILES_LIMIT


def contribution_history(repository, number):
    """Find this author's earlier merged PRs that touch the current PR's paths."""
    pull = github_json(f'repos/{repository}/pulls/{number}')
    author = pull.get('user') or {}
    login = GITHUB_LOGIN.fullmatch(author.get('login') or '')
    if login is None or type(author.get('id')) is not int:
        return {'status': 'unknown_author'}
    opened = pull['created_at']
    if not GITHUB_TIMESTAMP.fullmatch(opened):
        raise GitHubUnavailable
    qualifier = f'app/{login[1]}' if login[2] else login[1]
    search = urlencode({
        'q': f'repo:{repository} is:pr is:merged author:{qualifier} merged:<{opened}',
        'sort': 'updated', 'order': 'desc', 'per_page': CONTRIBUTION_LIMIT,
    })
    response = github_json(f'search/issues?{search}')
    total = response.get('total_count')
    if type(total) is not int or total < 0:
        raise GitHubUnavailable
    rows = response.get('items')
    incomplete = response.get('incomplete_results') is not False or not isinstance(rows, list)
    rows = rows if isinstance(rows, list) else []
    repository_url = f'https://api.github.com/repos/{repository}'.casefold()
    candidates = {}
    for candidate in rows:
        if not isinstance(candidate, dict):
            continue
        prior_number = candidate.get('number')
        prior = candidate.get('pull_request')
        user = candidate.get('user')
        url = candidate.get('repository_url')
        merged_at = prior.get('merged_at') if isinstance(prior, dict) else None
        if (type(prior_number) is int and 0 < prior_number != number
                and github_datetime(merged_at) is not None and merged_at < opened
                and isinstance(user, dict) and user.get('id') == author['id']
                and isinstance(url, str) and url.casefold() == repository_url
                and isinstance(candidate.get('title'), str)):
            candidates[prior_number] = candidate

    limited = total > CONTRIBUTION_LIMIT
    incomplete |= len(candidates) != min(total, CONTRIBUTION_LIMIT) or len(candidates) != len(rows)
    matches = []
    if candidates:
        current_paths = pull_file_paths(repository, number)
        incomplete |= len(current_paths) >= PR_FILES_LIMIT

        def compare(candidate):
            prior_number = candidate['number']
            try:
                old_paths, truncated = merged_pull_paths(repository, prior_number)
            except GitHubUnavailable:
                return None, True
            overlap = sorted(path for path, names in current_paths.items() if names & old_paths)
            if not overlap:
                return None, truncated
            return {
                'number': prior_number, 'title': candidate['title'],
                'url': f'https://github.com/{repository}/pull/{prior_number}',
                'files': overlap, 'mergedAt': candidate['pull_request']['merged_at'],
            }, truncated

        with ThreadPoolExecutor(max_workers=6) as workers:
            for match, truncated in workers.map(compare, candidates.values()):
                incomplete |= truncated
                if match:
                    matches.append(match)

    matches.sort(key=lambda row: (len(row['files']), row['mergedAt'], row['number']), reverse=True)
    return {
        'status': 'available', 'matches': matches, 'matchedFiles': len({name for result in matches for name in result['files']}),
        'limit': CONTRIBUTION_LIMIT, 'limited': limited, 'incomplete': incomplete,
    }


def grouped_runs(runs):
    groups = {}
    for run in sorted(runs, key=lambda row: (row['created_at'], row['id']), reverse=True):
        title = RUN_TITLE.fullmatch(run['display_title'])
        if title and run['path'] == WORKFLOW and run['event'] == EVENTS[title[1]]:
            groups.setdefault((title[1], int(title[2])), []).append(run)
    return groups


def latest_runs(runs):
    return {target: entries[0] for target, entries in grouped_runs(runs).items()}


def format_decision(value):
    if not isinstance(value, dict) or value.keys() != {'status', 'reason', 'label', 'finding'}:
        return None
    status, reason, label = value['status'], value['reason'], value['label']
    if status == 'applied' and label in CATEGORY_LABELS.values() and reason is None:
        return {'status': 'applied', 'reason': '허용된 분류 라벨을 적용했습니다.', 'result': f'{label} 라벨 추가'}
    if status not in ('review', 'blocked', 'error') or not isinstance(reason, str) or reason not in REASONS or label is not None:
        return None

    result = '라벨 적용 여부 확인 불가' if status == 'error' else '라벨 변경 없음'
    decision = {'status': status, 'reason': REASONS[reason], 'result': result}
    finding = value['finding']
    if isinstance(finding, dict) and finding.get('field') in ('title', 'body'):
        field = '제목' if finding['field'] == 'title' else '본문'
        line_number, column = finding.get('line'), finding.get('column')
        if type(line_number) is int and line_number > 0:
            field += f' {line_number}행'
            if type(column) is int and column > 0:
                field += f' {column}번째 문자'
        decision['location'] = field
    return decision


def read_decision(log, job):
    prefix = f'{job}\t{APPLY_STEP}\t'
    decisions = []
    for line in log.splitlines():
        if not line.startswith(prefix):
            continue
        _, _, payload = line.removeprefix(prefix).partition(' ')
        if not payload.startswith('{') or len(payload) > 4096:
            continue
        try:
            value = json.loads(payload)
        except (ValueError, RecursionError):
            continue
        decision = format_decision(value)
        if decision is not None:
            decisions.append(decision)
    return decisions[0] if len(decisions) == 1 else None


def valid_audit_finding(status, reason, finding):
    if finding is None:
        return True
    if status != 'review' or reason not in SCAN_FINDING_REASONS:
        return False
    if not isinstance(finding, dict) or finding.keys() != {'reason', 'field', 'line', 'column'}:
        return False
    if finding['reason'] != reason or finding['field'] not in ('title', 'body'):
        return False
    line, column = finding['line'], finding['column']
    if reason == 'input_too_long':
        return line is None and column is None
    if type(line) is not int or line <= 0:
        return False
    if reason == 'role_marker':
        return column is None
    return type(column) is int and column > 0


def read_audit(audit, kind, number):
    if not isinstance(audit, dict) or audit.keys() != {'version', 'target', 'event_digest', 'policy', 'decision'}:
        return None
    if type(audit['version']) is not int or audit['version'] != 1:
        return None
    target_kind = 'pull_request' if kind == 'PR' else 'issue'
    target = audit['target']
    if not isinstance(target, dict) or type(target.get('number')) is not int:
        return None
    if target != {'repository': REPO, 'kind': target_kind, 'number': number}:
        return None
    digest = audit['event_digest']
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        return None
    payload = audit['decision']
    decision = format_decision(payload)
    if decision is None:
        return None
    status, reason = decision['status'], payload['reason']
    if reason not in AUDIT_REASONS[status] or not valid_audit_finding(status, reason, payload['finding']):
        return None
    decision = {**decision, 'eventDigest': digest, 'reasonCode': reason}
    document = audit['policy']
    if reason == 'invalid_policy':
        return decision if document is None else None
    if not isinstance(document, dict):
        return None
    try:
        policy = parse_policy({key: value for key, value in document.items() if key != 'digest'})
    except ValueError:
        return None
    if document.get('digest') != policy.digest():
        return None
    if status == 'applied' and payload['label'] not in policy.allowed_labels:
        return None
    return {**decision, 'policy': policy.settings()}


def published_decision(run_id, attempt, kind, number):
    try:
        with TemporaryDirectory() as folder:
            gh('run', 'download', str(run_id), '--repo', REPO, '--name', f'issue-gate-decision-{attempt}', '--dir', folder)
            with (Path(folder) / 'decision.json').open('rb') as stream:
                return read_audit(read_json(stream, limit=4096), kind, number)
    except (GitHubUnavailable, OSError, ValueError, RecursionError):
        return None


@lru_cache(maxsize=100)
def completed_decision(run_id, attempt, kind, number):
    jobs = api(f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100')['jobs']
    name = APPLY_JOBS[kind]
    job = next((row for row in jobs if row['name'] == name), None)
    if not job or job['conclusion'] not in ('success', 'failure'):
        raise GitHubUnavailable
    audit_step = next((step for step in job['steps'] if step['name'] == AUDIT_STEP), None)
    if audit_step is not None:
        if audit_step['conclusion'] != 'success':
            raise GitHubUnavailable
        decision = published_decision(run_id, attempt, kind, number)
    else:
        decision = read_decision(gh('run', 'view', '--repo', REPO, '--job', str(job['id']), '--log'), name)
    if decision is None:
        raise GitHubUnavailable
    if decision['status'] == 'error' and job['conclusion'] != 'failure':
        raise GitHubUnavailable
    if decision['status'] != 'error' and job['conclusion'] != 'success':
        # A validated decision from a failed job can still confirm a successful enforcement step.
        if not any(step['name'] == APPLY_STEP and step['conclusion'] == 'success' for step in job['steps']):
            raise GitHubUnavailable
    return decision


def run_decision(run, kind, number):
    info = {
        'runUrl': f'{GITHUB}/actions/runs/{run["id"]}/attempts/{run["run_attempt"]}',
        'runTime': run['updated_at'],
    }
    if run['status'] != 'completed':
        return {**info, 'status': 'pending', 'reason': 'Actions 검사가 진행 중입니다.', 'result': '판정 대기'}
    try:
        return {**info, **completed_decision(run['id'], run['run_attempt'], kind, number)}
    except GitHubUnavailable:
        return {**info, 'status': 'unavailable', 'reason': 'Actions 실행에서 최종 판정을 읽을 수 없습니다.', 'result': '확인 불가'}


def dashboard_item(issue, run):
    kind = 'PR' if 'pull_request' in issue else 'Issue'
    number = issue['number']
    item = {
        'key': f'{kind}-{number}', 'number': number, 'kind': kind,
        'title': issue['title'], 'body': issue['body'] or '',
        'labels': [label['name'] for label in issue['labels']],
        'source': f'{GITHUB}/{"pull" if kind == "PR" else "issues"}/{number}',
    }
    if run is None:
        return {**item, 'status': 'unchecked', 'reason': '연결된 검사 기록을 찾지 못했습니다.', 'result': '확인된 작업 없음'}

    decision = run_decision(run, kind, number)
    inspected = decision.pop('eventDigest', None)
    run_info = {key: decision[key] for key in ('runUrl', 'runTime') if key in decision}
    if inspected is not None:
        current = Issue(REPO, number, item['title'], item['body'], 'pull_request' if kind == 'PR' else 'issue')
        if current.digest() != inspected:
            return {**item, **run_info, 'inputChanged': True, 'status': 'stale',
                    'reason': '수정된 제목·본문에 대한 판정이 없습니다.', 'result': '재검사 결과 없음'}
    elif decision['status'] in AUDIT_REASONS:
        return {**item, **run_info, 'status': 'historical',
                'reason': '현재 제목·본문과 일치하는지 확인할 수 없는 이전 검사입니다.', 'result': '이전 검사 이력에서 확인'}
    return {**item, **decision}


def workflow_runs():
    return api('actions/workflows/issue-gate.yml/runs?per_page=100')['workflow_runs']


def history_from_github(kind, number):
    entries = grouped_runs(workflow_runs()).get((kind, number), [])
    with ThreadPoolExecutor(max_workers=6) as workers:
        return list(workers.map(lambda run: run_decision(run, kind, number), entries))


def items_from_github():
    with ThreadPoolExecutor(max_workers=6) as workers:
        issue_request = workers.submit(api, 'issues?state=all&per_page=100', '--paginate', '--slurp')
        run_request = workers.submit(workflow_runs)
        issues = [issue for page in issue_request.result() for issue in page]
        runs = latest_runs(run_request.result())
        return list(workers.map(
            lambda issue: dashboard_item(issue, runs.get(('PR' if 'pull_request' in issue else 'Issue', issue['number']))),
            issues,
        ))


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get('Host') not in (f'127.0.0.1:{PORT}', f'localhost:{PORT}'):
            self.send_error(400)
            return
        if asset := ASSETS.get(self.path):
            filename, content_type = asset
            self.respond(200, content_type, (DIRECTORY / filename).read_bytes())
        elif (self.path == '/api/items' or (history := HISTORY_ROUTE.fullmatch(self.path))
              or (contribution := CONTRIBUTION_ROUTE.fullmatch(self.path))
              or (score := CONTRIBUTOR_SCORE_ROUTE.fullmatch(self.path))):
            if self.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site'):
                self.send_error(403)
                return
            try:
                if self.path == '/api/items':
                    data = {'repository': REPO, 'items': items_from_github()}
                elif history:
                    data = {'history': history_from_github(history[1], int(history[2]))}
                elif contribution:
                    data = contribution_history(REPO, int(contribution[1]))
                else:
                    data = contributor_score(REPO, int(score[1]))
            except GitHubUnavailable:
                self.respond_json(502, {'error': 'GitHub 정보를 읽을 수 없습니다. gh auth status와 테스트 저장소 접근 권한을 확인해 주세요.'})
            else:
                self.respond_json(200, data)
        elif self.path == '/favicon.ico':
            self.respond(204, 'image/x-icon', b'')
        else:
            self.send_error(404)

    def respond_json(self, status, data):
        self.respond(status, 'application/json', json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def respond(self, status, content_type, body):
        self.send_response(status)
        if content_type.startswith('text/') or content_type == 'application/json':
            content_type += '; charset=utf-8'
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    with ThreadingHTTPServer(('127.0.0.1', PORT), DashboardHandler) as server:
        print(f'Issue Gate dashboard: http://127.0.0.1:{PORT}/index.html', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
