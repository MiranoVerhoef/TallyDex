# TallyDex release calendar

A separate read-only service for upcoming and recent Pokémon TCG releases.
The official Pokémon press schedule is checked every six hours, along with
the Pokémon news index for Happy Meal promotions and the two TCGdex sources.
The last good data survives failed requests and restarts. Flowing Fists and
McDonald's 2026 are included as verified initial entries. The news index can
occasionally be unavailable, and new promotional formats may need a manual
entry until a parser supports them.

## Deploy

Log in to ghcr.io with a GitHub classic PAT that has read:packages access and
run `docker compose up -d` from this directory. The private image is
`ghcr.io/miranoverhoef/tallydex-releases:latest` with AMD64 and ARM64 support.
The example binds to localhost port 8080 for a reverse proxy such as
releases.tallydex.nl. Configure TLS on your proxy.

## API

- GET /v1/releases returns schemaVersion, updatedAt, source health, and releases.
  Each entry has a stable id, releaseDate (ISO date), region, sourceURL,
  optional artworkURL, previewImages and tcgdexSetID, status and catalogStatus.
  Preview images include id, title, HTTPS URL and kind (card or product), from
  official Pokémon article and press-image sources. Known previews are kept
  when a source becomes unavailable. The image URLs point directly to the
  publisher’s image servers.
  Responses support ETag and 304.
- GET /health/live checks the process.
- GET /health/ready checks whether a refresh has written a persistent calendar.

To manually add or correct entries, place an array of release objects in
/data/overrides.json on the persistent volume. Use a matching id to override
fields, a new id with name, kind, releaseDate, region and sourceURL to add an
entry, or {"id":"example","disabled":true} to hide an entry. Changes take
effect on the next refresh or container restart. The service does not expose
a public write endpoint.

TCGdex matches use unique normalized set names and aliases. The admin override
file may also supply a verified tcgdexSetID. The feed provides release metadata
only; applications still use TCGdex for cards and ownership.
