# Senko CLI

To use this checkout's CLI from any directory on Linux, prepare the project
environment and add the launcher to your user command directory:

```bash
uv sync --all-packages
mkdir -p "$HOME/.local/bin"
ln -s "$(pwd)/scripts/senko" "$HOME/.local/bin/senko"
```

Run these installation commands from the repository root. Ensure
`$HOME/.local/bin` is on your `PATH`; if needed, add
`export PATH="$HOME/.local/bin:$PATH"` to `~/.zshrc` and open a new terminal.
The launcher uses this checkout's `.venv` without requiring activation.
Keep the checkout in place; recreate the symlink if you move it.

From any directory:

```bash
senko --help
senko microphone on
senko microphone off
senko microphone switch
```

Microphone commands require a running Senko server and connected audio client.
A successful response confirms command forwarding. The `status` command
currently prints a fixed message rather than checking the running assistant.
