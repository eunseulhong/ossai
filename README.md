
[Issue_Gate_발표.pdf](https://github.com/user-attachments/files/35535679/Issue_Gate_.pdf)

https://github.com/eunseulhong/ossai/blob/main/구현.mp4
# Issue Gate

GitHub Issue와 PR을 읽는 AI 자동화 앞에서 외부 입력을 검사하고, 허용된 라벨 작업만 수행하는 해커톤 프로젝트입니다. 정상 입력은 `bug`, `enhancement`, `question`으로 분류합니다. 숨은 문자나 프롬프트 인젝션이 의심되는 입력은 검토 대상으로 남겨 자동 작업에 전달하지 않습니다.

## 동작 방식

```text
Issue·PR 작성 또는 수정
  → 원문 문자 검사
  → Horizon 입력 탐지 모델
  → 로컬 Qwen 분류 모델
  → 정책에 맞는 작업 요청 생성
  → 현재 GitHub 원문과 재대조
  → 허용 라벨 적용 또는 검토 보류
```

읽기 전용 분류 작업과 라벨 쓰기 작업은 서로 다른 GitHub Actions 작업에서 실행됩니다. 쓰기 작업은 정책 파일, 대상 번호, 입력 해시, 허용 라벨을 다시 검사합니다. 검사 후 제목이나 본문이 수정되면 이전 결과로 라벨을 붙이지 않습니다.

## 빠른 실행

Python 3.10 이상에서 외부 서비스 없이 기본 시연과 테스트를 실행할 수 있습니다.

```bash
python3 -B demo.py
python3 -B -m unittest discover -s tests -v
```

실제 GitHub 연동에는 [GitHub CLI](https://cli.github.com/) 로그인과 저장소의 Actions 사용 권한이 필요합니다. `.github/workflows/issue-gate.yml`은 새 Issue와 기본 브랜치를 대상으로 한 PR을 검사합니다. 최초 실행에는 고정 버전의 llama.cpp, Qwen3-0.6B GGUF, Horizon 모델 다운로드가 포함됩니다. 저장소에 `bug`, `enhancement`, `question` 라벨을 준비해 주세요.

검사 기준과 허용 라벨은 [`.github/issue-gate-policy.json`](.github/issue-gate-policy.json)에서 바꿀 수 있습니다. Actions의 최종 판정은 실행 요약과 `issue-gate-decision-*` 아티팩트에 남습니다. 토큰 원문, Issue·PR 본문, 모델 요약은 판정 아티팩트에 저장하지 않습니다.

## 웹 검토함과 터미널 피드

```bash
gh auth login
python3 -B -m dashboard.server
```

[웹 검토함](http://127.0.0.1:8765/index.html)은 Issue·PR의 현재 상태와 Actions 판정을 마인드맵 형태로 보여줍니다. PR을 선택하면 작성자의 기여 활동 점수와 가입 기간, 공개 Issue, 다른 저장소의 병합 PR, 이 저장소의 병합 PR 근거를 표시합니다. 이 점수는 참고 정보이며 보안 판정이나 저장소 권한에 사용하지 않습니다.

다른 저장소를 보려면 서버와 터미널 피드 실행 전에 `ISSUE_GATE_REPO=owner/repo`를 설정하세요. 기본 대상은 `eunseulhong/ossai`입니다.

```bash
python3 -B terminal_feed.py record
```

`record`는 실행 후 새 Issue·PR을 기다렸다가 접수와 판정을 터미널에 표시합니다. `demo --step`은 고정된 세 가지 입력을 순서대로 보여줍니다. `watch --recent 3`은 최근 실제 기록을 표시합니다.

## 구현 범위

- 입력 검사는 제목과 본문에 적용합니다. PR 코드 차이와 댓글은 검사하지 않습니다.
- 의심 판정은 자동 작업을 보류하는 신호입니다. 모든 프롬프트 인젝션을 탐지한다고 보장하지 않습니다.
- GitHub API의 글 조회와 라벨 적용은 별도 요청입니다. 그 사이의 수정은 새 수정 이벤트로 재검사합니다.
- 기여 활동 점수는 작성자의 품질이나 신뢰성을 보증하지 않습니다.

실험용 토큰 유출 봇, 공격용 Issue 원문, 비공개 저장소의 기록은 이 공개 저장소에 포함하지 않았습니다.
