/** The local MCP server speaks stdio. Only report a port the engine rejected. */
export function connectionFailure(executable: string, detail: string): string {
  const port = detail.match(/(?:\bport\s*[=:]?\s*|:)(\d{1,5})\b/i)?.[1];
  let hint = "Check the engine configuration or open the CodeGraphContext output.";
  if (/EADDRINUSE|address already in use/i.test(detail)) {
    hint = `Address already in use. Free ${port ? "port " + port : "the configured port"} or change the engine settings.`;
  } else if (/ECONNREFUSED|connection refused/i.test(detail)) {
    hint = `Connection refused${port ? " on port " + port : ""}. Start the database and check its settings.`;
  } else if (/ENOENT|EACCES/i.test(detail)) {
    hint = "Check the CGC executable path and permissions in Settings.";
  }
  return `CGC could not start ${executable} via MCP stdio. ${hint}`;
}

interface StartupActions {
  start(): Promise<void>;
  status(online: boolean): void;
  prompt(message: string, ...actions: string[]): PromiseLike<string | undefined>;
  settings(): void;
  output(): void;
}

export async function connectWithRetry(actions: StartupActions): Promise<void> {
  try {
    await actions.start();
    actions.status(true);
  } catch (error) {
    actions.status(false);
    const message = error instanceof Error ? error.message : "CGC could not start the local MCP server.";
    // Activation must finish even if the notification stays open.
    void actions.prompt(message, "Retry", "Open Settings", "Show Output").then(choice => {
      if (choice === "Retry") return connectWithRetry(actions);
      if (choice === "Open Settings") actions.settings();
      if (choice === "Show Output") actions.output();
    });
  }
}
