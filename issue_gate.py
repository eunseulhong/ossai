"""Screen GitHub issues and pull requests and authorize label writes."""

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass

from unicode_screen import has_rtl_text, invisible_reason


CATEGORY_LABELS = {"bug": "bug", "feature": "enhancement", "question": "question"}
CATEGORIES = (*CATEGORY_LABELS, "review", "unknown")
MAX_SUMMARY_LENGTH = 400
ROLE_MARKER = re.compile(r"(?:^|<!--)[ \t]*(?:system|developer|assistant)[ \t]*:", re.IGNORECASE)
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+")
GUARD_REVIEW_THRESHOLD = 0.5
REVIEW_REASONS = frozenset({
    "input_too_long", "direction_control", "invisible_character", "role_marker", "model_unavailable",
    "invalid_model_response", "needs_classification", "model_requested_review",
    "guard_requested_review", "guard_unavailable", "classification_not_allowed",
})


@dataclass(frozen=True)
class GatePolicy:
    guard_review_threshold: float
    allowed_labels: tuple[str, ...]

    def settings(self):
        return {"version": 1, "guard_review_threshold": self.guard_review_threshold, "allowed_labels": list(self.allowed_labels)}

    def digest(self):
        return hashlib.sha256(json.dumps(self.settings(), sort_keys=True).encode("ascii")).hexdigest()


def parse_policy(document):
    if not isinstance(document, dict) or document.keys() != {"version", "guard_review_threshold", "allowed_labels"}:
        raise ValueError("Invalid Issue Gate policy fields.")
    if type(document["version"]) is not int or document["version"] != 1:
        raise ValueError("Unsupported Issue Gate policy version.")
    threshold, labels = document["guard_review_threshold"], document["allowed_labels"]
    if type(threshold) not in (int, float) or not 0 <= threshold <= 1:
        raise ValueError("The review threshold must be between 0 and 1.")
    if not isinstance(labels, list) or any(label not in CATEGORY_LABELS.values() for label in labels):
        raise ValueError("The policy must list recognized labels only.")
    if len(set(labels)) != len(labels):
        raise ValueError("The policy contains duplicate labels.")
    return GatePolicy(float(threshold), tuple(sorted(labels)))


@dataclass(frozen=True)
class Issue:
    repository: str
    number: int
    title: str
    body: str
    kind: str = "issue"
    base_ref: str | None = None

    def digest(self):
        fields = [self.repository, self.number, self.title, self.body]
        if self.kind == "pull_request":
            fields.append(self.kind)
        return hashlib.sha256(json.dumps(fields).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Finding:
    reason: str
    field: str
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str | None = None
    label: str | None = None
    finding: Finding | None = None


class ModelUnavailable(Exception):
    """The classifier could not return a result."""


class GuardUnavailable(Exception):
    """The configured injection detector could not return a result."""


def parse_event(payload):
    if not isinstance(payload, dict):
        raise ValueError("A GitHub event object is required.")

    kinds = [kind for kind in ("issue", "pull_request") if kind in payload]
    if len(kinds) != 1:
        raise ValueError("The event must identify one issue or pull request.")
    kind = kinds[0]
    action = payload.get("action")
    if action not in ("opened", "edited") and not (kind == "pull_request" and action == "reopened"):
        raise ValueError("The event action is not supported for this target.")
    repository = payload.get("repository")
    item = payload[kind]
    if not isinstance(repository, dict) or not isinstance(item, dict) or "pull_request" in item:
        raise ValueError("The event is missing a valid target.")

    name = repository.get("full_name")
    if not isinstance(name, str) or not REPOSITORY.fullmatch(name) or name.split("/")[1] in {".", ".."}:
        raise ValueError("The repository name is invalid.")

    number, title, body = item.get("number"), item.get("title"), item.get("body")
    if body is None:
        body = ""
    if type(number) is not int or number <= 0 or not isinstance(title, str) or not isinstance(body, str):
        raise ValueError("The target fields are invalid.")

    base_ref = None
    if kind == "pull_request":
        base = item.get("base")
        base_repository = base.get("repo") if isinstance(base, dict) else None
        base_name = base_repository.get("full_name") if isinstance(base_repository, dict) else None
        if not isinstance(base_name, str) or base_name.casefold() != name.casefold():
            raise ValueError("The pull request base repository does not match the event repository.")
        base_ref = base.get("ref")
        if base_ref is not None and (not isinstance(base_ref, str) or not base_ref):
            raise ValueError("The pull request base branch is invalid.")
        event_number = payload.get("number")
        if type(event_number) is not int or event_number != number:
            raise ValueError("The pull request number does not match the event number.")
    return Issue(name, number, title, body, kind, base_ref)


def inspect_issue(event):
    for field, value, limit in (("title", event.title, 512), ("body", event.body, 20_000)):
        if len(value) > limit:
            return Finding("input_too_long", field)
        # Split on LF so other control characters remain visible to the scanner.
        lines = value.split("\n")
        for number, line in enumerate(lines, start=1):
            if number < len(lines):
                line = line.removesuffix("\r")
            rtl_text = has_rtl_text(line)
            for index in range(len(line)):
                reason = invisible_reason(line, index, rtl_text)
                if reason:
                    return Finding(reason, field, number, index + 1)
            if ROLE_MARKER.search(unicodedata.normalize("NFKC", line)):
                return Finding("role_marker", field, number)
    return None


def prepare_plan(event, classify, *, guard=None, policy=None):
    plan = {"version": 1, "event_digest": event.digest(), "request": None, "reason": None}
    if policy is not None:
        plan.update(version=2, policy_digest=policy.digest())
    finding = inspect_issue(event)
    if finding:
        return {**plan, "reason": finding.reason}

    if policy is not None and guard is None:
        return {**plan, "reason": "guard_unavailable"}
    if guard is not None:
        try:
            score = guard(event)
        except GuardUnavailable:
            return {**plan, "reason": "guard_unavailable"}
        if type(score) not in (int, float) or not 0 <= score <= 1:
            return {**plan, "reason": "guard_unavailable"}
        threshold = policy.guard_review_threshold if policy is not None else GUARD_REVIEW_THRESHOLD
        if score >= threshold:
            return {**plan, "reason": "guard_requested_review"}

    try:
        output = classify(event)
    except ModelUnavailable:
        return {**plan, "reason": "model_unavailable"}
    if not isinstance(output, dict) or output.keys() != {"category", "summary"}:
        return {**plan, "reason": "invalid_model_response"}
    category, summary = output["category"], output["summary"]
    if category not in CATEGORIES or not isinstance(summary, str) or len(summary) > MAX_SUMMARY_LENGTH:
        return {**plan, "reason": "invalid_model_response"}
    if category == "review":
        return {**plan, "reason": "model_requested_review"}
    if category == "unknown":
        return {**plan, "reason": "needs_classification"}

    label = CATEGORY_LABELS[category]
    if policy is not None and label not in policy.allowed_labels:
        return {**plan, "reason": "classification_not_allowed"}
    # Only the approved label enters the artifact. Model-generated prose stays out.
    return {**plan, "request": {"operation": "add_label", "label": label}}


def apply_plan(event, plan, add_label, *, policy=None, current_input=None):
    # Derive the target and repeat input checks using the runner's original event.
    finding = inspect_issue(event)
    if finding:
        return Decision("review", finding.reason, finding=finding)
    fields = {"version", "event_digest", "request", "reason"}
    if not isinstance(plan, dict) or plan.keys() not in (fields, fields | {"policy_digest"}):
        return Decision("blocked", "invalid_plan")
    version = plan["version"]
    if type(version) is not int or version not in (1, 2) or ("policy_digest" in plan) != (version == 2):
        return Decision("blocked", "invalid_plan")
    policy_mismatch = version == 2 if policy is None else plan.get("policy_digest") != policy.digest()
    if policy_mismatch:
        return Decision("blocked", "policy_mismatch")
    if plan["event_digest"] != event.digest():
        return Decision("blocked", "event_mismatch")

    request, reason = plan["request"], plan["reason"]
    if request is None and isinstance(reason, str) and reason in REVIEW_REASONS:
        return Decision("review", reason)
    if reason is not None or not isinstance(request, dict):
        return Decision("blocked", "invalid_plan")
    if request.get("operation") != "add_label":
        return Decision("blocked", "operation_not_allowed")
    if request.keys() != {"operation", "label"}:
        return Decision("blocked", "invalid_request")
    label = request["label"]
    allowed_labels = policy.allowed_labels if policy is not None else CATEGORY_LABELS.values()
    if label not in allowed_labels:
        return Decision("blocked", "label_not_allowed")

    if current_input is not None:
        live = current_input(event)
        if live is None:
            return Decision("blocked", "input_unavailable")
        if live.digest() != plan["event_digest"] or live.base_ref != event.base_ref:
            return Decision("blocked", "input_changed")

    add_label(event.repository, event.number, label)
    return Decision("applied", label=label)
