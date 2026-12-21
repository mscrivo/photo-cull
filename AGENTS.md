# Notes for coding agents

CONTRIBUTING.md covers setup, checks and the release steps. The README is for the people who use photo-cull.

## Release notes

Write them by hand for the people who use photo-cull, not from the list of pull requests. Read the last few with
`gh release view` first and match them.

- Title: `photo-cull X.Y.Z`
- If one thing stands out, open with a sentence about it. Then a few bullets saying what is different for the user, in
  plain words
- Leave out dependency updates, CI and refactoring, unless the release has little else. Then say that it works the same
- Say plainly what has not been tested
- If an update changes how something works, say how to get the old behaviour back
- End with "To update, run the install line again."
- No pull request links, author names or "Full Changelog"
