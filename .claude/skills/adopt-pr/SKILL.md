---
name: adopt-pr
description: Reopen a small pull request from an unvouched contributor as a maintainer PR, credit them as the commit author, and thank them on their vouch request. Use when asked to "apply #5943", "adopt this PR", or to land a closed first-time contribution without vouching its author.
argument-hint: "<PR number or URL>"
disable-model-invocation: true
---

# Adopting an unvouched contributor's PR

Pull requests from unvouched authors close automatically. When the change is small and good (a translation fix, a typo, a one-line bug fix), we land it ourselves instead of vouching for the author. Vouches are for people who'll make more substantial changes.

Run each `git` and `gh` command on its own, not chained with `&&` or loops.

## 1. Read the PR

```bash
gh pr view <n> --repo rommapp/romm --json title,body,author,state,headRefName,files,commits
gh api users/<login> --jq .id
```

Note the author's login, numeric id and name. Then fetch the head and read the whole diff:

```bash
git fetch origin master pull/<n>/head:pr-<n>
git diff origin/master...pr-<n>
```

Stop and ask the user if any of these hold:

- The diff touches CI, workflows, `.github/`, dependency manifests, Docker files or anything that runs code outside the app. That's a security review, not an adoption.
- The diff doesn't match the PR description, or the PR has more than one author.
- The change is more than a small fix. A larger change is a sign the author should be vouched, or should open an issue.
- The diff doesn't apply cleanly to current `master`.

## 2. Find the vouch request

```bash
gh issue list --repo rommapp/romm --state all --author <login> --search "Vouch in:title"
```

There's usually one open `[Vouch] <login>` issue that links the PR. If there's none, the thanks comment goes on the closed PR instead.

## 3. Apply and commit

Branch off `origin/master`, naming the branch after the change (not the PR number):

```bash
git switch -c <type>/<short-name> origin/master
git diff origin/master...pr-<n> | git apply
```

Run the checks the change needs: `trunk check` on the touched files, and `python3 frontend/src/locales/check_i18n_locales.py` and `check_i18n_sorted.py` for a locale change.

Commit with the contributor as author, using their GitHub noreply address so it counts on their profile:

```bash
git add <files>
git commit --author="<Name> <<id>+<login>@users.noreply.github.com>"
```

Use the PR's title as the subject if it's a valid conventional commit, else write one. The body says what changed in a sentence or two, then `From #<n> by @<login>.`, then the attribution trailer.

## 4. Open the PR

Push the branch to `origin` and open the PR with the body from `.github/PULL_REQUEST_TEMPLATE.md` (drop the `<sup>` hints):

- Description: `Applies #<n> by @<login>, which was closed automatically before they were vouched. They're credited as the commit author.`, then the contributor's own explanation of the change, trimmed.
- `Closes #<vouch issue>` when there is one, so merging also closes the request.
- An AI disclosure: Claude Code applied the diff and wrote the description; the change itself is the contributor's.
- Screenshots: only if the change is visible beyond text.

## 5. Thank them

Comment on the vouch request (or the closed PR), and don't close it. Keep it to the facts, with no apologies or reassuring filler:

```markdown
Thanks @<login>, I've applied your <short description> in #<new PR>, with you credited as the commit author. We save vouches for more substantial changes: for one of those, request again or open an issue.
```

Report the new PR link and the comment link to the user.
