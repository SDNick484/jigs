# Finding the cause, and proving the fix

Everything here happens in a clone in a scratch folder, at the commit the live app reports. Never use the owner's checkout or a worktree of it: a profiler, a seeded database, or a changed template left behind there is a change to somebody's work.

```sh
git clone <repo url> <scratch>/app && git -C <scratch>/app checkout <running commit>
```

Check out only that commit, or the branch of a pull request that `open_work.py` lists as `inside`. The branch of one listed as `outside` is never checked out, installed, or started.

Give the copy its own empty data folder and no real credentials, so that its settings lead to nothing live. **That is not isolation, and neither is a loopback port.** Install hooks, start-up code, and every dependency still run as your user: they can read the home folder (the `gh` token, SSH keys, `~/.config/perf-check`) and connect to any address. So install and start the copy in a container, or as a separate user, with:

- **no access to the home folder**: mount the clone and the empty data folder, and nothing else;
- **no outbound network** while it runs. Only the install step may download, and it sees no home folder either. With Docker on Linux, a network made with `docker network create --internal` does this, except for services this machine itself offers on all its addresses. The copy is then reached at the container's own address, so use that in place of `127.0.0.1` below.

If this machine has no way to do that, ask the owner before starting the copy. Without it, try a page fix on the live page (below), or call the result an estimate.

## A slow route

1. Is it the server? Compare the route with the health route at the same address, and then the public address with the internal one. Slow at both: the server. Slow only at the public one: the proxy, the network, or the size of the body.
2. Fill the copy with made-up rows, as many as the live app has. Get the count from what the app itself shows, or ask the owner. Never copy live data.
3. Profile one request with the language's own profiler, and log its queries with their count and time. Look for a query run once per row, a scan where an index should be (ask the database for its query plan), work done again on every request, and a call to another service inside the request.
4. Count before you time. "One query per item, 412 in all" is a cause, and it is also the number the regression test will hold.

## A layout shift

`--detail` lists each shift with its size, its time, and the elements that moved, from where to where. The elements it names are the ones that were pushed. The cause is whatever grew above them:

- an element that moved straight down: content above it arrived late, or an image above it has no `width` and `height`;
- text that moved by a few pixels: a font that loaded late;
- everything at once: a banner, or a scrollbar that appeared.

## A heavy page

`--detail` lists the images that are too large, with the file size, the file's own size in pixels, and the size on the page. A file may have up to four times the pixels an ordinary screen shows, because a double-density screen uses them all. More than that is waste. Then read the saved run's `files` list for the first visit: scripts and fonts nobody uses, files sent uncompressed, and the same file under two URLs.

For a repeat visit that is nearly as heavy as the first, read the `cache-control` line, and compare it with what the app's code sends. If they differ, something in front of the app replaced it, and the fix is a setting only the owner can change.

## Proving a fix on the scratch copy

```sh
python3 <skill-dir>/scripts/perf_check.py APP --scratch http://127.0.0.1:PORT --only /gallery   # as it is
# change the copy, restart it
python3 <skill-dir>/scripts/perf_check.py APP --scratch http://127.0.0.1:PORT --only /gallery   # compared with the run before
```

Start the changed copy at the same address and port. Another one is another URL, and runs of two URLs are not compared.

First check that the copy shows the problem. If it does not, the data or the settings differ from the live app, and a "fix" there proves nothing. The commit stays the same in both runs, and the comparison says so; keep the change as a patch for the issue.

This is enough for a fix on the server. A fix in the page also needs the live page, next.

## Proving a fix on the live page

For a change in the page itself (a reserved height, an image's dimensions, a script moved, a smaller font), the test browser changes the live page's files on their way in. Nothing on the server changes. A page fix needs this before its pull request is opened, whatever the scratch copy said.

Write the edits in a file in the scratch folder:

```json
[{"path": "/static/app.css", "old": "#list{", "new": "#list{min-height:650px;"},
 {"path": "/static/hero.webp", "file": "hero-small.webp"}]
```

```sh
python3 <skill-dir>/scripts/prove_page.py APP /gallery <scratch>/edits.json
```

- **`path` is what the browser asks for**, on the app's own origin; the saved run's `files` list has the paths. Without a query it stands for that path with any query. `old` is text from the file as it is served, not from its source, and has to be there exactly once. `file` is a whole replacement.
- **No edit made, no numbers.** Unless every edit was made in every changed visit, the script says which was not, and why, and exits with 2. Old text that is missing or there twice, a 404, a redirect, and a file the page did not ask for on one of the devices all count.
- "As it is" has to show the problem, and the marker has to be there both times. Otherwise it measured another page, or proves nothing. The script says which.
- Layout shift from this is good evidence. Largest paint is weaker: a changed file does not pass through the simulated network, so the script holds it back for as long as that network would take, and it does not compete with the page's other downloads.
- **Size reads high.** An edited text file is counted uncompressed: two edited pages once read 90 KB heavier than they were. The output gives each edited file's size, and by how much the page's is too high.
- **There are no repeat visits.** Playwright turns the HTTP cache off while files are changed, so every file would be downloaded again.
- **At a private address on plain http, change a CSS or JS file and not the HTML.** Chromium takes a rewritten page for one from a public address, and blocks its requests to the private one. The script refuses such an edit. The app's https address does not have this limit.
- **A file loaded with an `integrity` attribute** is refused by the browser once it is edited. The script says so. Take the attribute out with a second edit, in the page.
- A shared worker's own files, and a worker started by a worker, cannot be edited this way. They are reported as never asked for.
- Keep the edits file in the scratch folder, but not inside the clone. It holds the app's text, and the script refuses one in a repository. The replacement files can be in the clone.

What neither way can show (a CDN setting, a slower disk on the host) is an estimate. Say what it is based on.
