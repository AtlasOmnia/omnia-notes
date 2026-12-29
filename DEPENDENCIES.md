# Dependencies and credits

The plugin relies on Hermes Agent (plugin loader, profile configuration, tool registration and dashboard), the Desktop plugin SDK, React and the host query client. Use the host’s Python environment, not a global interpreter. The backend uses FastAPI, PyYAML and the operating system's file locking (`fcntl` on macOS and Linux, `msvcrt` on Windows). The isolated macOS test environment used Python 3.11, FastAPI 0.133.1, httpx 0.28.1, pytest 9.1.1 and PyYAML 6.0.3. These are test observations, not supported minimum versions. Verify your own Hermes build. Do not install the development package into an active notebook.

Optional connections: Omnia Inbox is a separate plugin. Poppler provides pdfinfo and pdftoppm as external executables. Apple Reminders uses remindctl. Todoist uses its remote API. None of these products is bundled. See [setup](README.md#optional-connections).

## Development only

Node 24 was used to run the local tests. See harness/package.json and harness/package-lock.json for pinned dependencies, integrity records and license metadata. React, React DOM, TanStack Query, jsdom, Playwright, esbuild and Codicons are development dependencies. No node_modules, browser binary or dependency cache is included. The browser fixture is a representative SDK boundary, not a live Hermes session.

The example screenshots show [VS Code Codicons](https://github.com/microsoft/vscode-codicons) by Microsoft, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Icons rendered in context, with theme colors and sizes; no modified icon font is distributed. Brand names refer to their respective owners. Third-party licenses do not license the first-party plugin.
