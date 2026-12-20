# adtech-feeds

Samler offentlige ad tech-feeds til én lille fil, `data/latest.md`, på hverdage via GitHub Actions.

Der gemmes kun titel, link, dato og et kort uddrag fra feedet; artiklerne læses hos kilden. `robots.txt` respekteres. Kilderne står i `sources.json`. `data/state.json` husker, hvad der allerede er set på sider uden feed.
