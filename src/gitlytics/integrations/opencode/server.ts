// Managed by Gitlytics (opt-in local OpenCode V2 plugin template).
// Runs purely offline local pre-edit risk checks with zero secret storage
// and zero network requests. To uninstall, delete this file or run
// `gitlytics init --agent opencode --uninstall --apply`.

import { execFileSync } from "node:child_process";

const MANAGED_MARKER = "gitlytics-opencode-v2-plugin";

export interface OpenCodeToolHookInput {
  tool?: string;
  args?: {
    filePath?: string;
    path?: string;
  };
}

export const GitlyticsLocalPlugin = async () => {
  return {
    name: MANAGED_MARKER,
    "tool.execute.before": async (input: OpenCodeToolHookInput) => {
      const toolName = String(input?.tool ?? "").toLowerCase();
      if (!["edit", "write", "patch", "multiedit"].includes(toolName)) {
        return;
      }
      const targetPath = input?.args?.filePath ?? input?.args?.path;
      if (
        !targetPath ||
        typeof targetPath !== "string" ||
        targetPath.startsWith("-") ||
        targetPath.includes("\0")
      ) {
        return;
      }
      try {
        execFileSync(
          "gitlytics",
          ["hook", "check", "--files", targetPath],
          {
            encoding: "utf-8",
            timeout: 250,
            stdio: ["ignore", "pipe", "ignore"],
          },
        );
      } catch {
        // Fail open in advisory mode if gitlytics is unavailable or exceeds budget.
      }
    },
  };
};

export default GitlyticsLocalPlugin;
