/**
 * Pulse CLI — `pulse init`
 *
 * Interactive setup wizard that creates .pulse/config.json
 * with the user's API keys and preferences. Run once per project.
 */

import { existsSync } from "node:fs";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { join } from "node:path";
import { randomBytes } from "node:crypto";
import { input, select, confirm, password } from "@inquirer/prompts";
import { gitSays } from "../utils/git.js";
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

  // Check if config already exists
  if (existsSync(configPath) && !options.force) {
    const overwrite = await confirm({
      message: "Configuration already exists (.pulse/config.json). Overwrite?",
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
    default: "anthropic",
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
    message: "Do you want to set up GitHub integration? (for PR reviews & comments)",
    default: false,
  });

  let githubToken = "";
  if (wantsGitHub) {
    githubToken = await password({
      message: "Enter your GitHub Personal Access Token:",
      mask: "*",
    });
  }

  // 4. Auto-generate webhook secret
  const webhookSecret = randomBytes(32).toString("hex");

  // 5. Build config
  const config: Record<string, string> = {
    llm_provider: llmProvider,
    llm_api_key: llmApiKey,
    github_webhook_secret: webhookSecret,
  };

  if (githubToken) {
    config.github_token = githubToken;
  }

  // 6. Auto Push Review
  const wantsPushReview = await confirm({
    message: "Enable automatic code review before every git push?",
    default: false,
  });

  // 7. Write config
  await mkdir(pulseDir, { recursive: true });
  await writeFile(configPath, JSON.stringify(config, null, 2), "utf-8");

  // 8. Write settings (for push review toggle)
  if (wantsPushReview) {
    const settingsPath = join(pulseDir, "settings.json");
    const settings: Record<string, unknown> = {
      auto_review_push: true,
      block_push: true,
      auto_repair: true,
      fix_delivery: "ask",
      repair_max_attempts: 3,
    };
    await writeFile(settingsPath, JSON.stringify(settings, null, 2), "utf-8");
  }

  // 9. Ensure .pulse/ is in .gitignore
  await ensureGitignore(projectRoot);

  // 10. Install pre-push hook (if requested)
  if (wantsPushReview) {
    try {
      const { hooksCommand } = await import("./hooks.js");
      await hooksCommand("install");
    } catch {
      printWarning("Could not auto-install hook. Run `pulse hooks install` manually.");
    }
  }

  // 11. Print styled success output
  printInitSuccess({
    wantsGitHub,
    wantsPushReview,
    webhookSecret,
  });
}

// ─── Helpers ───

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
