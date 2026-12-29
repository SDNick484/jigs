# Finding the cause, and proving the fix

Everything here happens in a clone in a scratch folder, at the commit the live app reports. Never use the owner's checkout or a worktree of it: a profiler, a seeded database, or a changed template left behind there is a change to somebody's work.

```sh
git clone <repo url> <scratch>/app && git -C <scratch>/app checkout <running commit>
```

Check out only that commit, or the branch of a pull request that `open_work.py` lists as `inside`. The branch of one listed as `outside` is never checked out, installed, or started.

Give the copy its own empty data folder and no real credentials, so that its settings lead to nothing live. **That is not isolation, and neither is a loopback port.** Install hooks, start-up code, and every dependency still run as your user: they can read the home folder (the `gh` token, SSH keys, `~/.config/perf-check`) and connect to any address. So install and start the copy in a container, or as a separate user, with:

- **no access to the home folder**: mount the clone and the empty data folder, and nothing else;
- **no outbound network** while it runs. Only the install step may download, and it sees no home folder either. With Docker on Linux, a network made with `docker network create --internal` does this, except for services this machine itself offers on all its addresses. The copy is then reached at the container's own address, so use that in place of `127.0.0.1` below.

If this machine has no way to do that, ask the owner before starting the copy. Without it, change the response in the browser (below), or call the result an estimate.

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

## Proving a fix by changing the response

For a change in the page itself (a reserved height, an image's dimensions, a script moved), the test browser can rewrite the live page's HTML on the way in. Nothing on the server changes. This is the whole of it; put in the page's URL, the marker, and the change:

```python
import importlib.util, sys
from playwright.sync_api import sync_playwright

spec = importlib.util.spec_from_file_location("perf_check", sys.argv[1])  # <skill-dir>/scripts/perf_check.py
perf_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(perf_check)
URL, MARKER = sys.argv[2], sys.argv[3]
FIX = "<style>#content{min-height:650px}</style></head>"

def changed(route):
    answer = route.fetch()
    body = answer.text()
    assert "</head>" in body, "the change has nowhere to go, so this would measure the page as it is"
    route.fulfill(response=answer, body=body.replace("</head>", FIX, 1))

with sync_playwright() as pw:
    browser = pw.chromium.launch(chromium_sandbox=True)  # off by default; if it fails, don't launch without it
    for label in ("as it is", "changed"):
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, device_scale_factor=2)
        ctx.add_init_script(perf_check.OBSERVE)  # counts every shift, and stops anything but GET
        page = ctx.new_page()
        if label == "changed":
            page.route(URL, changed)
        page.goto(URL)
        page.wait_for_timeout(1500)
        got = page.evaluate(perf_check.READ, MARKER)
        print(label, "cls", got["cls"], "lcp", got["lcp_ms"], "marker", got["marker"])
        ctx.close()
```

- "As it is" has to show the problem, and `marker` has to be true both times. Otherwise it measured another page.
- Layout shift from this is good evidence. Largest paint is weaker, since the rewritten page takes a detour through the script, and this snippet does not slow the network or the CPU.
- **Repeat visits don't count.** Playwright turns the HTTP cache off while a route handler is active, so every file is downloaded again.
- For an app with `block_hosts`, launch with `args=["--host-resolver-rules=" + ", ".join(perf_check.block_rules(HOSTS))]` as well. Without it, this page load contacts them.
- Keep the script in the scratch folder. It holds a real address.

What neither way can show (a CDN setting, a slower disk on the host) is an estimate. Say what it is based on.
