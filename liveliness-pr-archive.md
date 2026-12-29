# liveliness pull requests, archived

The original `Civic-Tech-Field-Guide/liveliness` repository was deleted on 2026-09-30 and recreated with the same commit history. These are the pull request descriptions from the deleted repository.

## #1 Find a blog's feed when the stored link is the blog page

Opened 2026-09-25, merged 2026-09-25, branch `stored-blog-page-feed`.

A listing whose blog link points at the blog page rather than its feed now gets its real post dates, so a blog that stopped years ago scores as stopped instead of as absent.
The stored link used to stop feed discovery from running, and the page itself has no entries to read.

## #2 Score listings on the dated items in their own news, blog and events pages

Opened 2026-09-25, merged 2026-09-25, branch `read-news-pages`.

Listings are now scored on the newest item their own news, blog, updates or events pages list, in the directory's main languages, not just on the homepage and a feed.
A homepage often carries no date while the page one click away lists every post, so live projects read as undatable and quiet ones read as current.

## #3 Check public DNS before calling a listing's website gone

Opened 2026-09-26, merged 2026-09-26, branch `second-dns-opinion`.

A website whose name the checker's own DNS cannot find is now looked up through public resolvers first, and left unjudged when they find it.
A lookup failure on the machine running the check was being scored as the site no longer existing, which retires a listing for good.

## #4 Describe how the scoring works, rule by rule

Opened 2026-09-30, merged 2026-09-30, branch `readme-how-scoring-works`.

The README now sets out every signal, the points each age earns, the adjustments in the order they apply, and when a project is reported as Unknown, Active, Inactive or N/A.
It is written from the current code so anyone reading it can work out a project's score from its breakdown.
