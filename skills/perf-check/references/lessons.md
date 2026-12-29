# Lessons

Each of these was learned from a check that first gave the wrong answer.

## Where to look

- **The worst problem may not be on the home page.** One app's home page was 146 KB, and its image gallery was 35 MB. The home page is the one everybody has already looked at. That is why step 1 lists every kind of page.
- **Small test data hides slow queries.** A search took 6 ms on 1,590 rows locally, and 286 ms on 40,164 rows live. A missing index or a scan costs nothing until the table grows, so reproduce with data the size of the live site's.
- **A footer drawn under a short "Loading" message, then pushed down, causes a large shift.** The content arrives, the page grows, and everything below it moves. Reserving the page's height (a `min-height` on the container that fills later) fixes most of it, with no change to how the data loads.

## Whether to believe the number

- **Count every layout-shift entry.** Phone emulation marks early shifts as `hadRecentInput`, as if a finger had caused them. The usual advice is to filter those out, and on the phone profile that reports zero on a page that jumps. Nothing in this check touches the page, so every shift counts.
- **A login page can answer 200.** The status and the host are then both right, and the numbers are those of a small, fast form. Check that the page is really the app: the config's `marker` does that, and it must not be on the sign-in page.
- **Check the cache headers the browser receives.** A CDN can replace the app's own, so reading the app's code does not say what a repeat visit costs. The run prints what arrived, and the saved file has it for each file.
- **Correct any earlier number that a script bug made wrong, and say so.** An issue filed on a wrong number has a wrong target, and the fix is then judged against it. In the script, raise `MEASURES` when a change makes the same page give another number: runs from before and after are then never compared.

- **A doubt about every page is a doubt about none.** One run over 13 apps gave 56 clean rows no verdict: a CDN's script posts its own timings, and a signed-out visit rightly gets a 401. The first is now a note on its own, and the second is once the config expects it. Both name one path and one answer, because a broader rule would also cover the day that path really breaks.

## Whether the fix is proved

- **A scratch copy can miss what makes the live page jump.** One fix passed its local tests, then failed on the live page twice. First, the data was fetched in two round trips, and it arrived after the space reserved for it had been given up. Then a web font arrived late, widened a label, and wrapped the row below it. The copy had neither cause. That is why a page fix is tried on the live page before its pull request is opened.
- **A trial that changes nothing still prints numbers.** Hand-made scripts twice reported on a page they had never changed. One way it happens: Playwright passes the request to any handler with room for a second argument, so in `h(route, path=path)` the path is overwritten, and the edit is skipped without a word. `prove_page.py` counts what reached the browser, and gives no numbers when an edit is missing.
- **A changed file skips the simulated network.** A stylesheet that took 0.75 s on the simulated phone took 0.16 s once Playwright delivered it, so the trial itself made the page faster. `prove_page.py` holds the file back for the time the network would take.

## What to put in the issue

- **Regression tests should count work (calls, requests, bytes), not time.** Timing tests fail at random on busy CI machines. "The list makes 2 queries for 500 items" and "the page downloads under 300 KB" stay true on any machine.

## What the script's numbers cover

- **Layout shift is the total of all entries.** Other tools show the worst window of a few seconds, which can be lower for a page that keeps moving. Compare it only with this script's own numbers. Shifts inside an iframe are not in it.
- **Requests and bytes come from the browser's network events.** The list a page can read about itself stops at 250 entries, and gives 0 bytes for files from another origin: one page with 300 images reported 251 requests instead of 301. Files taken from the cache count as requests, with 0 bytes.
- **Layout shift is the worst visit's, not the median.** Whether an image arrives before or after the text is drawn is luck. On one page the median of three visits passed at 0.078, one of them was 0.156, and the live app gave 0.200. A page that jumps once can jump for anyone. The same holds for accepting a fix: largest paint and size are medians for finding problems, and `--worst` judges them on the worst visit.
- **Images that wait for scrolling are not in the numbers.** An `<img loading="lazy">` below the screen is not downloaded until someone scrolls. A note says how many there were: on a long page, they can weigh more than everything above them.
- **"none" is not zero.** A page with no largest-paint entry (a canvas, a blank page) has no number, and no verdict.
- **A page that polls** never goes quiet. The wait is capped, the numbers stand, and a note says that the request count depends on the wait. A request that is held open (a long poll, or a stream read with `fetch`) can't be told from a slow file, so it is a doubt: if the URL it names is one, say so in the report, and read the other numbers as they are.
- **A page that needs a POST to show its data** has no verdict. The script stops everything but GET inside the page, so what it measured may be an error message.
- **A host in `block_hosts` is left out completely.** Its name does not resolve in the whole browser, so the page, its frames, and its workers all fail to reach it, and the HTTP cache still works. DevTools' `Network.setBlockedURLs` was tried first: it let through a worker's requests, a WebSocket, a speculative load, and a frame's own address. The page may draw differently without that host, so what it shows, its largest paint, and its shifts are those of a page whose outside service is down.
- **Service workers are blocked**, so a repeat visit shows what the HTTP cache alone does. An app with a service worker may do better than its number here.
- **The phone is simulated**: a 390 px screen, a 4G connection, and a CPU four times slower than the machine the check runs on. Its times are comparable only between runs from the same machine. A comparison says when the machine or the browser changed.
- **An API route that a cache in front of the app answers** is marked with a note. Its time is what a visitor gets, and says nothing about the server. To time the server, measure the internal address.
