# job-alerts

Checks LinkedIn's public job search and a list of company job boards for fresh early-career openings in India, and sends matches to Telegram.

- `watch.py`: the checker. Job types, filters and limits are at the top.
- `companies.json`: company boards to check (Greenhouse, Lever, Ashby).
- `.github/workflows/watch.yml`: runs it on a schedule.

Telegram details and other private settings are kept in GitHub secrets, not in this repository.
