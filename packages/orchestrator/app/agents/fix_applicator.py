"""
Pulse Orchestrator — Fix Applicator

Handles the three methods of delivering a verified fix to the user:
  1. Apply Locally  — changes the files on the user's local filesystem
  2. PR Comment     — posts the patch as a GitHub PR comment
  3. Commit to Branch — pushes the fix to a pulse/fix-{id} branch on GitHub

Each method is independent and safe:
  - "Apply locally" modifies files but does NOT commit
  - "PR comment" only adds a comment, no code changes
  - "Commit to branch" creates a NEW branch, never touches the user's branch
"""

import subprocess
import base64
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from app.agents.formatter import code_block, plain
from app.models.agent_models import FixApplicationResponse
from app.integrations.github_client import github_client, in_plain_words
from app.utils.logger import setup_logger
from app.validation import patches
from app.validation.secret_scrub import is_scrubbed, scrub

logger = setup_logger("pulse.fix")

SCRUBBED_PATCH = (
    "This fix was loaded from history, where its secret was removed, so it can't be applied. "
    "Repair the finding again to get a new one."
)


async def apply_locally(
    patch: str,
    project_root: str,
) -> FixApplicationResponse:
    """
    Apply a patch to the user's local filesystem: all of its files or none.
    """
    logger.info(f"Applying fix locally to {project_root}...")

    if is_scrubbed(patch):
        return FixApplicationResponse(success=False, method="local", message=SCRUBBED_PATCH)

    root = Path(project_root)
    if not root.is_dir():
        return FixApplicationResponse(
            success=False,
            method="local",
            message=f"Project directory not found: {project_root}",
        )
    if patches.is_applied(patch, root):
        return FixApplicationResponse(success=True, method="local", message="This fix is already in your files.")

    def applied(files: list[str]) -> FixApplicationResponse:
        logger.info(f"Fix applied locally ({len(files)} file(s) changed)")
        return FixApplicationResponse(
            success=True,
            method="local",
            message=f"Fix applied to {len(files)} file(s). "
                    f"Changes are unstaged — commit when ready.",
            files_changed=files,
        )

    # Step 1: find the place by the code itself; the files get exactly the change that was tested
    try:
        fitted = patches.fit(patch, root)
        for path, content in fitted.contents.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return applied(list(fitted.contents))
    except patches.DoesNotFit as e:
        reason = str(e)
    except OSError as e:
        return FixApplicationResponse(success=False, method="local", message=f"Could not write the fix: {e}")

    # Step 2: let git try, which also accepts code that was indented differently
    files = [c.path for c in patches.parse(patch)]
    if any(patches.inside(root, f) is None for f in files):
        return FixApplicationResponse(success=False, method="local", message=f"Could not apply patch: {reason}")

    def on_disk() -> list[Optional[bytes]]:
        return [(root / f).read_bytes() if (root / f).is_file() else None for f in files]

    before = on_disk()
    for flags in (
        ["--whitespace=fix", "--ignore-space-change", "--ignore-whitespace"],
        ["--whitespace=nowarn", "--ignore-space-change", "--ignore-whitespace", "-C1"],
        ["--whitespace=nowarn", "--ignore-space-change", "--ignore-whitespace", "-C0", "--unidiff-zero"],
    ):
        try:
            done = subprocess.run(
                ["git", "apply", *flags, "-"],
                input=patches.clean(patch).encode("utf-8"), cwd=root, capture_output=True, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            break
        # git can skip a patch and still report success
        changed = [f for f, old, new in zip(files, before, on_disk()) if old != new]
        if done.returncode == 0 and changed:
            return applied(changed)

    logger.error(f"Failed to apply patch: {reason}")
    return FixApplicationResponse(
        success=False,
        method="local",
        message=f"Could not apply patch: {reason}",
    )


async def post_as_pr_comment(
    patch: str,
    explanation: str,
    finding_title: str,
    repo: str,
    pr_number: int,
) -> FixApplicationResponse:
    """
    Post the fix as a formatted comment on a GitHub PR.

    Args:
        patch: Unified diff patch text
        explanation: What the fix does
        finding_title: Title of the finding being fixed
        repo: GitHub repo full name (e.g. 'tuaha/acme-shop')
        pr_number: PR number to comment on

    Returns:
        FixApplicationResponse with the comment URL
    """
    logger.info(f"Posting fix as PR comment on {repo}#{pr_number}...")

    # A comment stays when the commit with the secret is removed
    shown = scrub(patch)
    how_to_apply = (
        "*To apply this fix locally, run:*\n"
        "```bash\n"
        "# Save the patch from above to a file, then:\n"
        "git apply fix.patch\n"
        "```\n"
    ) if shown == patch else "*The secret was removed from this patch, so it can't be applied as it is.*\n"

    # Format the comment
    comment_body = (
        f"## 🔧 Pulse Repair Agent — Suggested Fix\n\n"
        f"**Finding:** {plain(finding_title)}\n\n"
        f"**Explanation:** {plain(explanation)}\n\n"
        f"<details>\n"
        f"<summary>📋 View Patch</summary>\n\n"
        f"{code_block(shown, 'diff')}\n\n"
        f"</details>\n\n"
        f"---\n"
        f"{how_to_apply}"
    )

    try:
        result = await github_client.post_pr_comment(repo, pr_number, comment_body)
        comment_url = result.get("html_url", "")

        logger.info(f"Fix posted as comment: {comment_url}")
        return FixApplicationResponse(
            success=True,
            method="pr_comment",
            message=f"Fix posted as PR comment on {repo}#{pr_number}",
            comment_url=comment_url,
        )

    except Exception as e:
        logger.error(f"Failed to post PR comment: {e}")
        return FixApplicationResponse(
            success=False,
            method="pr_comment",
            message=f"Failed to post PR comment: {in_plain_words(e, f'PR #{pr_number} of {repo}')}",
        )


async def commit_to_branch(
    patch: str,
    explanation: str,
    finding_title: str,
    review_id: str,
    repo: str,
    pr_number: int,
) -> FixApplicationResponse:
    """
    Commit the fix to a new branch on GitHub.

    Creates a branch named 'pulse/fix-{review_id}' from the PR's head,
    applies the patch via Git Data API (blob → tree → commit → ref). Further
    fixes of the same review are added on top of the earlier ones.
    """
    logger.info(f"Committing fix to new branch for {repo}#{pr_number}...")

    if is_scrubbed(patch):
        return FixApplicationResponse(success=False, method="branch", message=SCRUBBED_PATCH)

    branch_name = f"pulse/fix-{review_id}"
    changes = patches.parse(patch)

    if not changes:
        return FixApplicationResponse(
            success=False,
            method="branch",
            message="Could not parse patch — no file changes found.",
        )

    try:
        client = github_client._get_client()

        # An existing branch holds earlier fixes of this review: build on it
        ref_response = await client.get(f"/repos/{repo}/git/ref/heads/{branch_name}")
        branch_exists = ref_response.status_code != 404
        if branch_exists:
            ref_response.raise_for_status()
            head_sha = ref_response.json()["object"]["sha"]
        else:
            pr_response = await client.get(f"/repos/{repo}/pulls/{pr_number}")
            pr_response.raise_for_status()
            head_sha = pr_response.json()["head"]["sha"]

        commit_response = await client.get(f"/repos/{repo}/git/commits/{head_sha}")
        commit_response.raise_for_status()
        base_tree_sha = commit_response.json()["tree"]["sha"]

        # a script stays executable
        tree_info = await client.get(f"/repos/{repo}/git/trees/{base_tree_sha}", params={"recursive": "1"})
        entries = tree_info.json().get("tree", []) if tree_info.status_code == 200 else []
        modes = {e["path"]: e["mode"] for e in entries if e.get("type") == "blob"}

        tree_entries = []
        for change in changes:
            content_resp = await client.get(
                f"/repos/{repo}/contents/{quote(change.path)}",
                params={"ref": head_sha},
            )
            if content_resp.status_code == 404:
                current_content = ""
            else:
                content_resp.raise_for_status()
                encoded = content_resp.json().get("content", "")
                # bytes that are not UTF-8 go back as they came
                current_content = base64.b64decode(encoded).decode("utf-8", errors="surrogateescape")

            if branch_exists and patches.is_in_text(current_content, change.hunks):
                continue
            try:
                new_content = patches.apply_to_text(current_content, change.hunks)
            except patches.DoesNotFit as e:
                return FixApplicationResponse(
                    success=False,
                    method="branch",
                    message=f"Failed to apply patch to {change.path}: {e}",
                )

            blob_response = await client.post(
                f"/repos/{repo}/git/blobs",
                json={
                    "content": base64.b64encode(new_content.encode("utf-8", errors="surrogateescape")).decode(),
                    "encoding": "base64",
                },
            )
            blob_response.raise_for_status()
            blob_sha = blob_response.json()["sha"]
            tree_entries.append({
                "path": change.path,
                "mode": modes.get(change.path, "100644"),
                "type": "blob",
                "sha": blob_sha,
            })

        if not tree_entries:
            return FixApplicationResponse(
                success=True,
                method="branch",
                message=f"This fix is already on branch '{branch_name}'.",
                branch_name=branch_name,
            )

        tree_response = await client.post(
            f"/repos/{repo}/git/trees",
            json={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        tree_response.raise_for_status()
        new_tree_sha = tree_response.json()["sha"]

        commit_message = f"fix: [pulse] {finding_title}\n\n{explanation}"
        new_commit_response = await client.post(
            f"/repos/{repo}/git/commits",
            json={
                "message": commit_message,
                "tree": new_tree_sha,
                "parents": [head_sha],
            },
        )
        new_commit_response.raise_for_status()
        new_commit_sha = new_commit_response.json()["sha"]

        # Never forced: if the branch moved meanwhile this fails, and no fix is lost
        if branch_exists:
            moved = await client.patch(
                f"/repos/{repo}/git/refs/heads/{branch_name}",
                json={"sha": new_commit_sha, "force": False},
            )
        else:
            moved = await client.post(
                f"/repos/{repo}/git/refs",
                json={"ref": f"refs/heads/{branch_name}", "sha": new_commit_sha},
            )
        moved.raise_for_status()

        logger.info(f"Fix committed to branch {branch_name} ({new_commit_sha[:7]})")
        return FixApplicationResponse(
            success=True,
            method="branch",
            message=(
                f"Fix committed to branch '{branch_name}' "
                f"({len(tree_entries)} file(s) changed)."
            ),
            branch_name=branch_name,
            files_changed=[e["path"] for e in tree_entries],
        )

    except Exception as e:
        logger.error(f"Failed to commit to branch: {e}")
        return FixApplicationResponse(
            success=False,
            method="branch",
            message=f"Failed to commit to branch: {in_plain_words(e, f'PR #{pr_number} of {repo}')}",
        )


async def auto_deliver_repairs(
    repair_results: list,
    review_id: str,
    project_root: str,
    repo: Optional[str] = None,
    pr_number: Optional[int] = None,
) -> list[FixApplicationResponse]:
    """
    Auto-deliver verified repairs based on fix_delivery setting.

    Skips when fix_delivery is 'ask' (manual dashboard flow).
    """
    from app.models.agent_models import RepairStatus
    from app.settings_store import get_setting

    delivery_mode = get_setting("fix_delivery", "ask")
    if delivery_mode == "ask":
        return []
    if delivery_mode == "local" and repo and pr_number:
        logger.info(f"Fixes for {repo}#{pr_number} are not written into the local copy, which is other code")
        return []

    delivered: list[FixApplicationResponse] = []

    for repair in repair_results:
        eligible_statuses = {RepairStatus.SUCCEEDED}
        if delivery_mode == "local":
            eligible_statuses.add(RepairStatus.UNVERIFIED)

        if repair.status not in eligible_statuses or not repair.patch:
            continue

        result: Optional[FixApplicationResponse] = None

        if delivery_mode == "local":
            if not project_root:
                logger.warning("fix_delivery=local but no project_root — skipping")
                continue
            result = await apply_locally(repair.patch, project_root)
        elif delivery_mode == "pr_comment":
            if not repo or not pr_number:
                logger.warning("fix_delivery=pr_comment but no repo/pr_number — skipping")
                continue
            result = await post_as_pr_comment(
                patch=repair.patch,
                explanation=repair.explanation,
                finding_title=repair.finding_title,
                repo=repo,
                pr_number=pr_number,
            )
        elif delivery_mode == "branch":
            if not repo or not pr_number:
                logger.warning("fix_delivery=branch but no repo/pr_number — skipping")
                continue
            result = await commit_to_branch(
                patch=repair.patch,
                explanation=repair.explanation,
                finding_title=repair.finding_title,
                review_id=review_id,
                repo=repo,
                pr_number=pr_number,
            )

        if result:
            delivered.append(result)
            logger.info(
                f"Auto-delivered fix for '{repair.finding_title}' "
                f"via {delivery_mode}: success={result.success}"
            )

    return delivered
