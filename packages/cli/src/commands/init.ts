/**
 * Pulse CLI — `pulse init`
 *
 * Interactive setup wizard that creates .pulse/config.json
 * with the user's API keys and preferences. Run once per project.
 */

import { existsSync } from "node:fs";
import { chmod, readFile, writeFile, mkdir } from "node:fs/promises";
import { join } from "node:path";
import { randomBytes } from "node:crypto";
import { input, select, confirm, password } from "@inquirer/prompts";
import { gitSays } from "../utils/git.js";
import { installHere } from "./hooks.js";
import { readJson } from "../utils/json.js";
import {
  printBanner,
  printCompactBanner,
  printSectionHeader,
  printSuccess,
  printWarning,
  printInfo,
  printError,
  printInitSuccess,
  PULSE_CYAN,
  PULSE_DIM,
} from "../utils/ui.js";

// ─── Init Command ───

export async function initCommand(options: { force?: boolean }): Promise<void> {
  const projectRoot = process.cwd();
  const pulseDir = join(projectRoot, ".pulse");
  const configPath = join(pulseDir, "config.json");

  printBanner();

  const before = options.force ? null : await readJson(configPath); // --force starts from scratch
  const settings = await readJson(join(pulseDir, "settings.json"));

  // Check if config already exists
  if (existsSync(configPath) && !options.force) {
    const overwrite = await confirm({
      message: "Configuration already exists (.pulse/config.json). Change it?",
      default: false,
    });

    if (!overwrite) {
      printInfo("Keeping existing configuration.");
      return;
    }
  }

  printSectionHeader("Project Setup");
  console.log();

  // 1. LLM Provider
  const llmProvider = await select({
    message: "Which LLM provider do you want to use?",
    choices: [
      { name: "Anthropic (Claude)", value: "anthropic" },
      { name: "OpenAI (GPT)", value: "openai" },
      { name: "Groq (fast inference)", value: "groq" },
    ],
    default: String(before?.llm_provider ?? "anthropic"),
  });

  // 2. LLM API Key
  const llmApiKey = await password({
    message: `Enter your ${llmProvider} API key:`,
    mask: "*",
    validate: (val) => {
      if (!val || val.trim().length === 0) {
        return "API key is required for Pulse to work.";
      }
      return true;
    },
  });

  // 3. GitHub Token (optional)
  const wantsGitHub = await confirm({
    message: before?.github_token
      ? "Do you want to enter a new GitHub token? (No keeps the one you have)"
      : "Do you want to set up GitHub integration? (for PR reviews & comments)",
    default: false,
  });

  let githubToken = "";
  if (wantsGitHub) {
    githubToken = await password({
      message: "Enter your GitHub Personal Access Token:",
      mask: "*",
    });
  }

  // 4. Auto Push Review
  const wantsPushReview = await confirm({
    message: "Enable automatic code review before every git push?",
    default: Boolean(settings?.auto_review_push),
  });

  // 5. Write both files. What they held before stays
  const config = newConfig(before, { provider: llmProvider, key: llmApiKey, githubToken });
  await mkdir(pulseDir, { recursive: true });
  await writeFile(configPath, JSON.stringify(config, null, 2), { encoding: "utf-8", mode: 0o600 });
  await chmod(configPath, 0o600); // only you may read the keys, also when the file was there before
  if (wantsPushReview || settings?.auto_review_push) {
    const changed = { ...settings, auto_review_push: wantsPushReview };
    await writeFile(join(pulseDir, "settings.json"), JSON.stringify(changed, null, 2), "utf-8");
  }

  // 6. Ensure .pulse/ is in .gitignore
  await ensureGitignore(projectRoot);

  // 7. Install pre-push hook (if requested)
  const hookInstalled = wantsPushReview && await installHere().catch(() => false);
  if (wantsPushReview && !hookInstalled) {
    printWarning("Pushes are not reviewed yet: this folder has no git repository, or a hook of its own. Run `pulse hooks install` when that is solved.");
  }

  // 8. Print styled success output
  printInitSuccess({
    wantsGitHub: Boolean(config.github_token),
    wantsPushReview: hookInstalled,
    webhookSecret: String(config.github_webhook_secret),
  });
}

// ─── Helpers ───

/** Sets the answers and keeps everything else, such as the webhook secret that GitHub already knows. */
export function newConfig(
  before: Record<string, unknown> | null,
  answers: { provider: string; key: string; githubToken: string },
): Record<string, unknown> {
  const config: Record<string, unknown> = { ...before, llm_provider: answers.provider, llm_api_key: answers.key.trim() };
  if (before?.llm_provider !== answers.provider) delete config.llm_model; // the old provider's
  config.github_webhook_secret ||= randomBytes(32).toString("hex");
  if (answers.githubToken.trim()) config.github_token = answers.githubToken.trim();
  return config;
}

/**
 * Keeps .pulse/, which holds the API keys, out of git. Asks git itself: other
 * lines can look alike, such as .pulseignore.
 */
export async function ensureGitignore(projectRoot: string): Promise<void> {
  const gitignorePath = join(projectRoot, ".gitignore");
  const content = existsSync(gitignorePath) ? await readFile(gitignorePath, "utf-8") : "";

  const ignored = (await gitSays(projectRoot, "rev-parse", "--git-dir"))
    ? await gitSays(projectRoot, "check-ignore", "-q", "--no-index", ".pulse/config.json")
    : content.split(/\r?\n/).some((line) => /^\/?\.pulse\/?$/.test(line.trim()));

  if (!ignored) {
    const newline = content.includes("\r\n") ? "\r\n" : "\n";
    const kept = content.trim() ? [content.trimEnd(), "", "# Pulse local data"] : [];
    await writeFile(gitignorePath, [...kept, ".pulse/", ""].join(newline), "utf-8");
    printInfo("Added .pulse/ to .gitignore");
  }

  if (await gitSays(projectRoot, "ls-files", "--error-unmatch", ".pulse/config.json")) {
    printWarning("Your keys are already in git. Run: git rm --cached .pulse/config.json");
    printWarning("If you have pushed them, make new keys: anyone with access can read the old ones.");
  }
}
