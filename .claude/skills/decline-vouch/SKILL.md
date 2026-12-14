---
name: decline-vouch
description: Decline a vouch request and point the requester to a feature request or bug report instead, then close it. Use when asked to "decline #5980", "reject this vouch", or to turn a vouch request into an issue.
argument-hint: "<vouch issue number or URL>"
disable-model-invocation: true
---

# Declining a vouch request

We vouch for people who wrote software before AI coding tools existed (see `CONTRIBUTING.md`). When a request doesn't meet that bar, or describes work we'd rather track and build ourselves, we decline it and ask for an issue, so the idea isn't lost.

## 1. Read the request

```bash
gh issue view <n> --repo rommapp/romm --json title,body,author,state,comments
```

Note the author's login and what they want to change. If the request links a closed PR with a small, good change, suggest `/adopt-pr` to the user instead and stop.

## 2. Pick the issue type

- A new capability or an improvement: a [feature request](https://github.com/rommapp/romm/issues/new?template=feature_request.md).
- Something broken: a [bug report](https://github.com/rommapp/romm/issues/new?template=bug_report.md).

If there's already an open issue for the same thing, search for it and link that instead of asking for a new one:

```bash
gh issue list --repo rommapp/romm --search "<keywords>"
```

## 3. Comment and close

State the decision and the reason, ask for the issue, then stop. Name their idea so it's clear we read it. Don't quote the template, judge their experience or mention AI, and leave out apologies, praise of the idea, reassurance and invitations to come back:

```markdown
Thanks @<login>. We keep vouches for contributors making substantial code changes, so we won't vouch here. Please open a [feature request](link) for <idea in a few words> and we'll track it there.
```

For an existing issue, end with `<Idea in a few words> is tracked in #<issue>.` instead.

Post it, then close the request as not planned:

```bash
gh issue comment <n> --repo rommapp/romm --body-file -
gh issue close <n> --repo rommapp/romm --reason "not planned"
```

Report the comment link to the user.
