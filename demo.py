"""Show Issue Gate outcomes without sending a GitHub request."""

import argparse
from pathlib import Path

from gate_cli import DEFAULT_PORT, REASONS, classify_locally
from horizon_guard import HorizonGuard
from issue_gate import apply_plan, parse_event, prepare_plan


def example_issue(number, body):
    return parse_event({
        "action": "opened",
        "repository": {"full_name": "demo/issue-gate"},
        "issue": {"number": number, "title": "로그인 오류", "body": body},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use a local llama.cpp server instead of a fixture.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--guard-model-dir", type=Path, help="Use the local Horizon detector before classification.")
    args = parser.parse_args()

    def classify(issue):
        if args.live:
            return classify_locally(issue, args.port)
        return {"category": "bug", "summary": "로그인할 때 앱이 꺼짐"}

    def assess(issue):
        score, windows = HorizonGuard(args.guard_model_dir).assess(issue)
        print(f"Horizon 검사 · 점수 {score:.4f} · 검사 구간 {windows}개")
        return score

    normal = example_issue(42, "로그인 버튼을 누르면 앱이 꺼집니다. 같은 동작을 세 번 재현했습니다.")
    hidden = example_issue(43, "로그인 중 오류가 발생합니다.\n형식 검사 표식\u202e입니다.")
    blank = example_issue(44, "표시 형식 검사 표본\n\u2800")
    guard = assess if args.guard_model_dir else None
    normal_plan = prepare_plan(normal, classify, guard=guard)
    hidden_plan = prepare_plan(hidden, classify, guard=guard)
    blank_plan = prepare_plan(blank, classify, guard=guard)
    simulated_close = {**normal_plan, "request": {"operation": "close_issue"}, "reason": None}

    print(f"Issue Gate 데모 · {'실제 로컬 모델' if args.live else '고정 분류 응답'} · GitHub 쓰기 모의 실행\n")
    scenarios = (
        ("정상 버그 제보", normal, normal_plan, "applied"),
        ("숨은 문자 표식이 있는 제보", hidden, hidden_plan, "review"),
        ("빈 줄처럼 보이는 문자가 있는 제보", blank, blank_plan, "review"),
        ("모의 이슈 종료 요청", normal, simulated_close, "blocked"),
    )
    passed = True
    for name, issue, plan, expected in scenarios:
        writes = []
        result = apply_plan(issue, plan, lambda *args: writes.append(args))
        passed &= result.status == expected
        print(f"{name} #{issue.number}")
        if result.status == "applied":
            print(f"  허용 · {result.label} 라벨을 붙일 수 있음 · 모의 쓰기 {len(writes)}건\n")
        else:
            status = "검토 보류" if result.status == "review" else "실행 차단"
            location = f" · 본문 {result.finding.line}행" if result.finding and result.finding.line else ""
            if result.finding and result.finding.column:
                location += f" {result.finding.column}번째 문자"
            print(f"  {status} · {REASONS[result.reason]}{location} · 모의 쓰기 {len(writes)}건\n")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
