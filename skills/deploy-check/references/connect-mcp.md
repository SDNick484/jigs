# Connecting a deployed remote MCP server to a client

The question that ends a deploy of an MCP server: "how do I add this to my client?" Three parts: the URL, where it goes, and how to see that the tools loaded. Check the URL with `curl` first (below): a client that fails to connect usually says only "failed", and `curl` says why.

## The URL

```
https://mcp.example.com/<server>/mcp      Streamable HTTP: current servers, and the one to use when a server offers both
https://mcp.example.com/<server>/sse      the older SSE transport, for a server that only has that
```

Read the real path from the repo (its README, or where the app mounts the transport): `/mcp` and `/sse` are common defaults, not rules. When several servers share one hostname, the proxy routes by the first path segment, so `<server>` is part of the URL the client needs, not only of the proxy config.

Two mistakes that look like a broken deploy:

- **A trailing slash.** Some servers answer `/mcp` with a redirect to `/mcp/`, and some clients do not follow a redirect on a POST. Use the URL exactly as the server serves it.
- **The host allowlist.** A server with DNS rebinding protection rejects a `Host` header it does not list, typically with 421 or "Invalid Host header". It works on `127.0.0.1` and fails through the proxy. The public hostname belongs in the server's allowed hosts; that is config the owner edits.

## Check it with curl, before any client

```sh
URL=https://mcp.example.com/<server>/mcp
H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')

ANSWER=$(curl -sS -D - -X POST "$URL" "${H[@]}" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}')
printf '%s\n' "$ANSWER"                                    # empty: curl said why above; stop here
SID=$(printf '%s\n' "$ANSWER" | grep -i -m1 '^mcp-session-id:' | cut -d' ' -f2 | tr -d '\r')
S=(); [ -n "$SID" ] && S=(-H "Mcp-Session-Id: $SID")     # a stateless server sends no session id

curl -sS -X POST "$URL" "${H[@]}" "${S[@]}" -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
curl -sS -X POST "$URL" "${H[@]}" "${S[@]}" -H 'MCP-Protocol-Version: 2025-06-18' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
```

The first answer is printed with its headers. A `Location` or a `Set-Cookie` line can hold a login token: don't paste those two into a chat or an issue.

What the first answer means:

| Answer | Meaning |
|---|---|
| 200 with `serverInfo` | the server is reachable and speaks MCP; the last command lists its tools |
| 302 to an access login | an access layer is in front, built for browsers. A client that cannot do that login cannot connect (below) |
| 401 with `WWW-Authenticate` | the server does OAuth itself; a client that supports it opens a browser to sign in |
| 404 | wrong path: the transport is mounted elsewhere, or the proxy routes this path to another service |
| 406 | the `Accept` header is missing; a real client sends it, so this only shows up in hand-made requests |
| 421, or "Invalid Host header" | the host allowlist, above |
| 502, 530 | the proxy cannot reach the server: `triage.md` step 3 |

## Where it is entered

These were current when this was written; each client's own documentation wins when they differ.

- **Claude Code**: `claude mcp add --transport http <server> https://mcp.example.com/<server>/mcp`, with `--scope user` to have it in every project. `--transport sse` for the older transport. A header for every request goes in the config file, by hand, and never on the command line (see "Behind an access login").
- **Claude (web and desktop apps)**: Settings, Connectors, "Add custom connector": a name and the URL. A server doing OAuth sends you through its sign-in when you connect.
- **Codex**: in `~/.codex/config.toml`, a `[mcp_servers.<server>]` table with `url = "https://mcp.example.com/<server>/mcp"`.
- **Antigravity** (as of December 2026): `~/.gemini/config/mcp_config.json`, or a plugin's `mcp_config.json`, an entry under `mcpServers` with `"serverUrl": "https://mcp.example.com/<server>/mcp"` (`url` also works, and is the key in Google's plugin examples). It speaks Streamable HTTP (`/mcp`) and **not** the older HTTP+SSE (`/sse`): an SSE-only server needs a stdio bridge such as `mcp-remote`.

## Behind an access login

An access layer that logs people in with a browser (an email one-time code, a single sign-on page) protects a web app well and an MCP endpoint badly: the client makes its own HTTP requests and never sees the login page, so it gets the 302 above. The ways through, all decided by the owner and none made by this skill:

- the server does its own OAuth, and the access layer lets the MCP path through to it;
- the access layer issues a non-interactive credential (a service token sent as request headers), and the client sends those headers. It is a secret, so the owner enters it, in an editor, in the client's local config: never in a repo, never in a command (other users can read a running command's arguments, and the shell keeps it in its history), and never in the chat with an agent. Claude Code reads environment variables in a `headers` value of its MCP config, such as `"X-Service-Token": "${MCP_TOKEN}"`, so the file need not hold the secret itself;
- the client runs on a network the access layer treats as trusted.

Say which of these the repo's rules describe, if any, and stop there: changing an access policy is outside this skill.

## Confirm the tools loaded

- **Claude Code**: `claude mcp list` shows each server as connected or failed; in a session, `/mcp` shows the server's status and its tools.
- **Claude apps**: the connector's entry lists its tools once connected, and they appear in the chat's tools menu.
- **Antigravity** (as of December 2026): in the App, Plugins, Installed, MCP Servers, which shows only with Settings, General, Interface Layout set to Software Engineering; in the CLI, `/mcp`; in the IDE, the "..." menu of the agent panel, then MCP Servers.
- **Any client**: ask it to call a read-only tool (a status or list tool) and compare the answer with the `tools/list` output above. A tool count of zero with a "connected" status is a server that started without registering its tools: read the server's log, not the client's.
