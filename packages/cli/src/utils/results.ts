/**
 * Pulse CLI — Shows What a Review Found
 *
 * The same for `pulse review`, `pulse review --all` and `pulse review --push`.
 */

import chalk from "chalk";
import type { AgentResult, Finding, Review } from "./api.js";
import { printError, printInfo, printReviewSummary, printWarning, PULSE_AMBER, PULSE_CYAN, PULSE_DIM, PULSE_GRAY, PULSE_RED } from "./ui.js";

/** An audit answers once for every agent and part of the files: one agent, one line. */
function joined(parts: AgentResult[]): AgentResult[] {
  const agents = new Map<string, AgentResult>();
  for (const part of parts) {
    const agent = agents.get(part.agent_name) ?? { agent_name: part.agent_name, findings: [], error: null };
    agent.findings.push(...part.findings);
    if (part.error && !agent.error?.includes(part.error)) agent.error = [agent.error, part.error].filter(Boolean).join("; ");
    agents.set(part.agent_name, agent);
  }
  return [...agents.values()];
}

/** The worst first. */
const rank = (finding: Finding) => ["critical", "warning"].indexOf(finding.severity) + 1 || 3;

/** Prints a finished review and returns the number of findings. `short` leaves out what each finding says. */
export function showReview(review: Review, short = false): number {
  const agents = joined(review.results ?? []);
  const findings = agents.flatMap((agent) => agent.findings);

  if (agents.length === 0) {
    printInfo(review.scan_stats
      ? "Nothing has changed since the last audit. To review everything again: pulse review --all --force"
      : "Nothing to review here: only documentation, lock files or ignored files.");
    return 0;
  }
  for (const agent of agents) {
    if (agent.error) printWarning(`${agent.agent_name} agent did not complete: ${agent.error}`);
  }
  if (review.results!.every((part) => part.error)) {
    printError("Nothing was reviewed.");
    process.exitCode = 1;
    return 0;
  }

  const count = (severity: string) => findings.filter((finding) => finding.severity === severity).length;
  const repairs = (status: string) => (review.repair_results ?? []).filter((repair) => repair.status === status).length;
  const critical = count("critical");
  const warning = count("warning");
  printReviewSummary(
    agents.map((agent) => ({
      label: agent.agent_name.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase()),
      count: agent.findings.length,
      failed: Boolean(agent.error),
    })),
    { tested: repairs("succeeded"), untested: repairs("unverified") },
    { critical, warning, info: findings.length - critical - warning },
  );
  if (short) return findings.length;

  for (const agent of agents) {
    if (agent.findings.length === 0) continue;

    console.log();
    console.log("  " + PULSE_CYAN("▸") + " " + chalk.bold.white(agent.agent_name));

    for (const finding of [...agent.findings].sort((a, b) => rank(a) - rank(b))) {
      const color = finding.severity === "critical" ? PULSE_RED : finding.severity === "warning" ? PULSE_AMBER : chalk.blue;
      console.log(`    ${color(` ${finding.severity.toUpperCase()} `)} ${chalk.white(finding.title)}`);
      console.log(`         ${PULSE_DIM(`${finding.file}:${finding.line}`)}`);
      console.log(`         ${PULSE_GRAY(finding.explanation)}`);
    }
  }
  if (repairs("succeeded") + repairs("unverified")) {
    console.log();
    printInfo("Open the dashboard to see the fixes and apply them.");
  }
  return findings.length;
}
