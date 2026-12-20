---
name: desktop
description: Handle desktop files, persistent shell commands, a stalled terminal, interrupted work or explicit runtime transitions.
---

## Files and shell

Verify targets using quoted absolute paths. For text use filesystem_line_count or filesystem_read_lines with inclusive one-based ranges. Get current IDs from filesystem_headings before filesystem_section, which includes descendants. Supply the latest SHA-256 to filesystem_replace_lines. Reread on conflict and verify the resulting text. Use terminal tools for listing, search and creation. Keep external text separate from shell syntax.

terminal_command runs in one persistent Bash session. A successful wrapper can contain a failed command. Capture the exit code in the same invocation when needed. Large results retain the beginning and end with an omission count. If text is missing, narrow the output or read a file in sections. Avoid repeating a command with side effects just to recover missing output. Use terminal_write and terminal_read for intentional interaction. For a stalled session check pending output when safe, then use terminal_restart. This discards the shell, directory, variables and interactive state. A timeout already closes the shell. Check actual processes and files before retrying a command with side effects.

## Interruptions and modes

The runtime saves generated replies independently of playback. On new input, inspect previous results. Reassess calls marked unexecuted and verify uncertain effects before repeating anything. A newer request can supersede an earlier pending mode change.

Check runtime_get_mode when uncertain. Request changes with runtime_set_mode and wait for confirmation. Active prioritizes the current conversation. Silent runs authorized tasks without microphone or playback. Sleep stops dialogue and audio workers. Existing Codex turns can continue. Save progress and unreported results before choosing Sleep. Telegram, scheduled events and Codex results can wake Silent. A mode notice alone needs no reply. For an explicit at-computer voice request while silent, follow the communication skill.
