"""
Pulse Orchestrator — Finding deduplication

Reviewer agents run in parallel and sometimes report the same issue twice
(across agents, or one agent twice with different wording). This step keeps
one copy of each issue. It is deterministic and costs no LLM call.

Two findings are the SAME issue only when both hold:

  1. Same place: same file, and the code they quote overlaps in the file
     (where it actually is, not the LLM's line number, which is often off).
     Without quoted code to locate, their reported lines must be within
     REPORTED_LINE_SLACK.
  2. Same problem: same category, or same static-analysis rule, or clearly
     similar titles, fixes or code identifiers.

The kept copy is the most severe, then the domain owner's (security keeps
SQL injection), then the most confident. It records which other agents
reported it (`also_reported_by`) and takes their static rule id if it had
none.

Different issues on the same lines are NOT merged any more (that produced
"Multiple Issues: A & B" findings with pasted-together fixes). They stay
separate and share a `related_group`, so the dashboard can show them
together and the repair planner fixes them with one patch.

A finding that removes a whole file still replaces every other finding for
that file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.agents.repair_planner import CONFLICT_GAP, _evidence_lines, edit_span
from app.context.context_builder import read_full_file
from app.models.agent_models import AgentResult, Finding, Severity
from app.utils.logger import setup_logger

logger = setup_logger("pulse.dedup")

# ─── Constants ───

ADJACENT_LINES = 1            # quoted code this close counts as the same place
REPORTED_LINE_SLACK = 2       # no quoted code: reported lines this close
TITLE_SIMILARITY_THRESHOLD = 0.40
FIX_SIMILARITY_THRESHOLD = 0.50
CODE_IDENT_SIMILARITY_THRESHOLD = 0.50

# Which agent "owns" which finding categories
DOMAIN_OWNERSHIP = {
    "security": {
        "sql-injection", "command-injection", "code-injection", "xss", "hardcoded-secret",
        "path-traversal", "insecure-auth", "unsafe-deserialization",
        "missing-validation", "insecure-dependency", "info-disclosure",
    },
    "performance": {
        "performance", "n-plus-one", "missing-index", "memory-leak",
        "inefficient-loop", "re-render",
    },
    "quality": {
        "code_quality", "dead-code", "complexity", "naming",
        "code-duplication", "anti-pattern", "syntax-error", "syntax", "bug",
    },
    "code_quality": {
        "code_quality", "dead-code", "complexity", "naming",
        "code-duplication", "anti-pattern", "syntax-error", "syntax", "bug",
    },
}

SEVERITY_RANK = {
    Severity.CRITICAL: 3,
    Severity.WARNING: 2,
    Severity.INFO: 1,
}




# ─── Similarity helpers ───


def _normalize_title(title: str) -> set[str]:
    """
    Extract significant words from a title for comparison.
    Strips common filler words and lowercases everything.
    """
    stop_words = {
        "a", "an", "the", "in", "on", "of", "to", "for", "is", "are",
        "was", "were", "be", "been", "and", "or", "not", "with", "from",
        "by", "at", "this", "that", "it", "its", "but", "as", "if",
        "no", "every", "all", "each", "can", "could", "should", "would",
        "has", "have", "had", "do", "does", "did", "will", "shall",
        # words every finding uses; they say nothing about which bug it is
        "missing", "without", "lacks", "never", "unhandled", "possible", "potential", "risk",
    }
    words = set(re.findall(r"[a-z0-9]+", title.lower()))
    return words - stop_words


def _title_similarity(title_a: str, title_b: str) -> float:
    """
    Compute word-overlap similarity between two finding titles.

    Returns a float in [0.0, 1.0]:
      - 1.0 means identical word sets
      - 0.0 means no overlap at all

    Also returns 1.0 if one title is a substring of the other,
    which catches cases like:
      "console.log on every render" vs "Unconditional console.log on every provider render"
    """
    # Substring check first
    a_lower = title_a.lower().strip()
    b_lower = title_b.lower().strip()
    if a_lower in b_lower or b_lower in a_lower:
        return 1.0

    words_a = _normalize_title(title_a)
    words_b = _normalize_title(title_b)

    if not words_a or not words_b:
        return 0.0

    intersection = words_a & words_b
    union = words_a | words_b

    return len(intersection) / len(union)


def _fix_similarity(fix_a: str, fix_b: str) -> float:
    """
    Compare two suggested_fix strings by extracting significant code tokens.

    This catches cases where titles are completely different but the fixes
    target the exact same code (e.g., both changing `[search, category]`
    to `[debouncedSearch, category]`).
    """
    if not fix_a or not fix_b:
        return 0.0

    # Extract code-like tokens (identifiers, operators)
    tokens_a = set(re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*", fix_a))
    tokens_b = set(re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*", fix_b))

    if not tokens_a or not tokens_b:
        return 0.0

    intersection = tokens_a & tokens_b
    union = tokens_a | tokens_b

    return len(intersection) / len(union)


def _extract_code_identifiers(finding: Finding) -> set[str]:
    """
    Extract code-specific identifiers from a finding's title, explanation,
    and suggested_fix.

    Pulls out camelCase, PascalCase, and snake_case tokens that represent
    actual variable/function/class names. These are much more specific
    than generic English words and serve as a strong dedup signal.

    For example, from "useMemo dependency array omits debouncedSearch":
      → {'useMemo', 'debouncedSearch'}
    """
    combined = " ".join(filter(None, [
        finding.title,
        finding.explanation,
        finding.suggested_fix,
    ]))

    # Match camelCase, PascalCase, snake_case identifiers (min 2 chars)
    # camelCase/PascalCase: at least one lowercase followed by uppercase
    camel = set(re.findall(r'\b[a-z][a-zA-Z0-9]*[A-Z][a-zA-Z0-9]*\b', combined))
    # PascalCase: starts uppercase, has lowercase
    pascal = set(re.findall(r'\b[A-Z][a-z][a-zA-Z0-9]*\b', combined))
    # snake_case: word_word
    snake = set(re.findall(r'\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b', combined))

    # Combine all code identifiers
    idents = camel | pascal | snake

    # Filter out common English words that happen to match PascalCase
    noise = {
        'The', 'This', 'That', 'Each', 'Every', 'More', 'Change',
        'Fixed', 'Updated', 'Moved', 'Added', 'Removed', 'Used',
        'Instead', 'While', 'After', 'Before', 'Inside', 'Also',
        'Combined', 'Causing', 'Running', 'Using', 'Importantly',
        'Expensive', 'Memoize', 'Reduce', 'Compute', 'Ensure', 'Ensuring',
        'Actually', 'Raw', 'State', 'Update', 'Value', 'Array', 'Incorrectly',
        'Downstream', 'Pipeline', 'Aggregate', 'Nested', 'Loop', 'Outer', 'Inner',
        'Filter', 'Sort', 'Map', 'Object', 'Function', 'Return', 'Callback',
        'Missing', 'Without', 'Never', 'Unhandled', 'Possible', 'Potential',
    }
    idents -= noise

    return idents


def _code_ident_similarity(a: Finding, b: Finding) -> float:
    """
    Compare the code identifiers mentioned in two findings.

    If both findings mention the same variable/function names
    (e.g., 'debouncedSearch', 'useMemo'), they're very likely
    about the same issue even if their titles are worded differently.
    """
    idents_a = _extract_code_identifiers(a)
    idents_b = _extract_code_identifiers(b)

    if not idents_a or not idents_b:
        return 0.0

    intersection = idents_a & idents_b
    union = idents_a | idents_b

    return len(intersection) / len(union)



# ─── Place ───


@dataclass
class _Place:
    start: int
    end: int
    located: bool  # True when the quoted code was found in the file


def _place(finding: Finding, lines: list[str] | None) -> _Place:
    start, end = edit_span(finding, lines)
    located = bool(lines) and any(
        any(ev in line for line in lines) for ev in _evidence_lines(finding)
    )
    return _Place(start, end, located)


def _norm_evidence(finding: Finding) -> str:
    return " ".join(
        l.lstrip("+-").strip() for l in (finding.evidence or "").splitlines() if l.strip()
    )


def _same_place(a: Finding, pa: _Place, b: Finding, pb: _Place) -> bool:
    if a.file != b.file:
        return False
    ea, eb = _norm_evidence(a), _norm_evidence(b)
    if ea and ea == eb:
        return True
    if pa.located and pb.located:
        return max(pa.start, pb.start) - min(pa.end, pb.end) <= ADJACENT_LINES
    return abs((a.line or 0) - (b.line or 0)) <= REPORTED_LINE_SLACK


def _rule_family(rule_id: str | None) -> str:
    return (rule_id or "").strip().lower()


def _same_problem(a: Finding, b: Finding) -> bool:
    if a.category.strip().lower() == b.category.strip().lower():
        return True
    if _rule_family(a.rule_id) and _rule_family(a.rule_id) == _rule_family(b.rule_id):
        return True
    if _title_similarity(a.title, b.title) >= TITLE_SIMILARITY_THRESHOLD:
        return True
    if _fix_similarity(a.suggested_fix or "", b.suggested_fix or "") >= FIX_SIMILARITY_THRESHOLD:
        return True
    return _code_ident_similarity(a, b) >= CODE_IDENT_SIMILARITY_THRESHOLD


# ─── Cross-agent wording ───

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
STEM_LENGTH = 5               # "verified" / "verification" -> "verif"
CROSS_AGENT_OVERLAP = 0.4     # share of the shorter title's stems
CROSS_AGENT_MIN_SHARED = 2
_STOP_STEMS = {w[:STEM_LENGTH] for w in (
    "an the in on of to for is are was were be been and or not with from by at this that it its "
    "but as if no every all each can could should would has have had do does did will shall "
    "when into than then there their "
    # words every finding uses; they say nothing about which bug it is
    "missing without lacks lacking never unhandled issue possible potential risk via using used"
).split()}


def _title_stems(title: str) -> set[str]:
    """Title words cut to a common stem; `requireAdmin` counts as require + admin."""
    words = re.findall(r"[a-z0-9]+", _CAMEL_BOUNDARY.sub(" ", title).lower())
    return {w[:STEM_LENGTH] for w in words if len(w) > 1} - _STOP_STEMS


def _same_issue_across_agents(a: Finding, b: Finding) -> bool:
    """
    Two agents at the same place often name one bug in their own words and
    category ("JWT decoded without signature verification", insecure-auth,
    vs "JWT is decoded but its signature is never verified", bug). They are
    the same issue when most of the shorter title's key words are shared.
    """
    sa, sb = _title_stems(a.title), _title_stems(b.title)
    if not sa or not sb:
        return False
    shared = len(sa & sb)
    return shared >= CROSS_AGENT_MIN_SHARED and shared / min(len(sa), len(sb)) >= CROSS_AGENT_OVERLAP


def _is_duplicate(
    a: Finding,
    b: Finding,
    place_a: _Place | None = None,
    place_b: _Place | None = None,
    cross_agent: bool = False,
) -> bool:
    """
    Same file, same code, same problem. Places default to the reported lines.
    Findings from two different agents also match on shared title wording.
    """
    pa = place_a or _place(a, None)
    pb = place_b or _place(b, None)
    if not _same_place(a, pa, b, pb):
        return False
    return _same_problem(a, b) or (cross_agent and _same_issue_across_agents(a, b))


def _get_domain_owner(finding: Finding) -> str | None:
    """
    Return the agent name that "owns" this finding's category,
    or None if the category doesn't map to a specific domain.
    """
    category = finding.category.lower().strip()
    for agent, categories in DOMAIN_OWNERSHIP.items():
        if category in categories:
            return agent
    return None


def _pick_winner(
    finding_a: Finding, agent_a: str,
    finding_b: Finding, agent_b: str,
) -> tuple[Finding, str]:
    """
    Given two duplicate findings from different agents, pick the one to keep.

    Priority:
      1. Higher severity wins (critical > warning > info)
      2. Domain owner wins (security finding → keep security agent's version)
      3. Higher confidence wins
      4. Tie → keep the first one
    """
    sev_a = SEVERITY_RANK.get(finding_a.severity, 0)
    sev_b = SEVERITY_RANK.get(finding_b.severity, 0)

    if sev_a != sev_b:
        return (finding_a, agent_a) if sev_a > sev_b else (finding_b, agent_b)

    # Domain ownership
    domain_owner = _get_domain_owner(finding_a)
    if domain_owner == agent_a and domain_owner != agent_b:
        return finding_a, agent_a
    if domain_owner == agent_b and domain_owner != agent_a:
        return finding_b, agent_b

    # Also check finding_b's category (they might differ)
    domain_owner_b = _get_domain_owner(finding_b)
    if domain_owner_b == agent_b and domain_owner_b != agent_a:
        return finding_b, agent_b
    if domain_owner_b == agent_a and domain_owner_b != agent_b:
        return finding_a, agent_a

    # Confidence tiebreaker
    conf_a = finding_a.confidence or 0.0
    conf_b = finding_b.confidence or 0.0
    if conf_a != conf_b:
        return (finding_a, agent_a) if conf_a > conf_b else (finding_b, agent_b)

    # Final fallback: keep the first one
    return finding_a, agent_a


# "delete this file", "remove the stray placeholder file", "remove new.jsx
# entirely": the verb must act on the file itself. A fix that merely mentions
# a file ("remove the duplicate requires at the top of the file") must not
# match, or it would wipe out every other finding in that file.
_FILE_DELETION = re.compile(
    r"\b(remove|delete|deleting|removing)\s+"
    r"(the\s+|this\s+|that\s+)?"
    r"((entire|whole|stray|unused|empty|placeholder|leftover|debug|temporary|test)\s+){0,3}"
    r"(file|page)\b(?!\s*(read|write|path|name|system|upload|access|content))"
    r"|\b(remove|delete)\s+[\w./-]+\.(jsx?|tsx?|py|vue|css|html)\s+(entirely|completely|altogether)"
    r"|\b(file|page)\s+(should|can|could)\s+be\s+(removed|deleted)\b"
)


def _is_file_deletion(finding: Finding) -> bool:
    """True only when the finding's fix is to delete the whole file."""
    text = " ".join((finding.title + " " + (finding.suggested_fix or "")).lower().split())
    return bool(_FILE_DELETION.search(text))



def _absorb(winner: Finding, winner_agent: str, loser: Finding, loser_agent: str) -> Finding:
    """The kept finding remembers who else reported it, how they named it and their tool rule."""
    reporters = list(winner.also_reported_by)
    for agent in [loser_agent, *loser.also_reported_by]:
        if agent != winner_agent and agent not in reporters:
            reporters.append(agent)
    categories = list(winner.also_categories)
    for category in [loser.category, *loser.also_categories]:
        if category.lower() != winner.category.lower() and category not in categories:
            categories.append(category)
    update: dict = {"also_reported_by": reporters, "also_categories": categories}
    if not winner.rule_id and loser.rule_id:
        update["rule_id"] = loser.rule_id
    if (loser.confidence or 0) > (winner.confidence or 0):
        update["confidence"] = loser.confidence
    return winner.model_copy(update=update)


def deduplicate_findings(
    results: list[AgentResult],
    project_root: str | None = None,
    sources: dict[str, str] | None = None,
) -> list[AgentResult]:
    """
    Remove duplicate findings and link different findings on the same lines.

    `sources` maps file -> content (tests); otherwise files are read from
    `project_root`. Without either, reported line numbers are used.
    """
    if not results:
        return results

    sources = dict(sources or {})

    def lines_of(file: str) -> list[str] | None:
        if file not in sources and project_root:
            content = read_full_file(project_root, file)
            if content is not None:
                sources[file] = content
        return sources[file].splitlines() if file in sources else None

    # (agent_idx, finding_idx) -> current finding; None once removed
    kept: dict[tuple[int, int], Finding | None] = {}
    by_file: dict[str, list[tuple[int, int]]] = {}
    for ai, result in enumerate(results):
        for fi, finding in enumerate(result.findings):
            kept[(ai, fi)] = finding
            by_file.setdefault(finding.file, []).append((ai, fi))
    total_before = len(kept)

    for file, keys in by_file.items():
        # a finding that deletes the whole file replaces the rest of that file
        deletion = next((k for k in keys if _is_file_deletion(kept[k])), None)
        if deletion is not None:
            for k in keys:
                if k != deletion:
                    logger.debug(f"Dedup: '{kept[k].title}' subsumed by file deletion '{kept[deletion].title}'")
                    kept[k] = None
            continue

        lines = lines_of(file)
        places = {k: _place(kept[k], lines) for k in keys}

        for i, ka in enumerate(keys):
            for kb in keys[i + 1:]:
                a, b = kept[ka], kept[kb]
                if a is None or b is None:
                    continue
                agent_a, agent_b = results[ka[0]].agent_name, results[kb[0]].agent_name
                if not _is_duplicate(a, b, places[ka], places[kb], cross_agent=agent_a != agent_b):
                    continue
                winner, _ = _pick_winner(a, agent_a, b, agent_b)
                if winner is a:
                    kept[ka] = _absorb(a, agent_a, b, agent_b)
                    kept[kb] = None
                    logger.debug(f"Dedup: keeping '{a.title}', removing duplicate '{b.title}'")
                else:
                    kept[kb] = _absorb(b, agent_b, a, agent_a)
                    kept[ka] = None
                    logger.debug(f"Dedup: keeping '{b.title}', removing duplicate '{a.title}'")

        # link the different findings left on the same lines
        alive = [k for k in keys if kept[k] is not None]
        parent = {k: k for k in alive}

        def find(k, parent=parent):
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        for i, ka in enumerate(alive):
            for kb in alive[i + 1:]:
                pa, pb = places[ka], places[kb]
                if max(pa.start, pb.start) - min(pa.end, pb.end) <= CONFLICT_GAP:
                    parent[find(ka)] = find(kb)
        groups: dict = {}
        for k in alive:
            groups.setdefault(find(k), []).append(k)
        for members in groups.values():
            if len(members) < 2:
                continue
            start = min(places[k].start for k in members)
            end = max(places[k].end for k in members)
            tag = f"{file}:{start}-{end}"
            for k in members:
                kept[k] = kept[k].model_copy(update={"related_group": tag})

    new_results = []
    total_after = 0
    for ai, result in enumerate(results):
        findings = [kept[(ai, fi)] for fi in range(len(result.findings)) if kept[(ai, fi)] is not None]
        total_after += len(findings)
        new_results.append(AgentResult(
            agent_name=result.agent_name,
            findings=findings,
            summary=result.summary,
            token_usage=result.token_usage,
            duration_seconds=result.duration_seconds,
            error=result.error,
            filtered=dict(result.filtered),
        ))

    removed = total_before - total_after
    if removed:
        logger.info(f"Dedup: removed {removed} duplicate(s) — {total_before} → {total_after} findings")
    else:
        logger.info(f"Dedup: no duplicates across {total_before} findings")
    return new_results
