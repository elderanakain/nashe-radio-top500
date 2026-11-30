# Nashe radio: 500 top

Nashe Radio's chart of its 500 best songs, voted by its listeners, matched to Spotify tracks.

- Source: <http://www.nashe.ru/2013/top500/> ([Web Archive copy](https://web.archive.org/web/20180924154021/http://www.nashe.ru/2013/top500/))
- Spotify playlist: <https://open.spotify.com/playlist/1cWd0EDNj7bRd44a8KH5sE>

[`playlist.csv`](playlist.csv) has one row per song:

- **Position** — the song's place in the chart.
- **Original song** — artist and title as the chart lists them.
- **Spotify song** — the track used on Spotify. `(S)` marks a substitute: another recording of the song (a live version or another artist's) in place of the chart's. `Removed by artist` marks the four songs whose artist took them off Spotify; the playlist keeps them, greyed out.
- **Spotify song id** — the track id; the track is at `https://open.spotify.com/track/<id>`.

Some tracks don't play in some countries. They stay in the list.

## Proposing a change

Edit `playlist.csv` in a pull request. Keep one row per song, positions 1 to 500 and the header. A pull request that changes any other file is closed: merged code runs with the playlist's Spotify access.

The check runs and shows what would change on Spotify. The owner merges. The Spotify playlist then follows the CSV and changes only what differs, so unchanged tracks keep their date added.

A change that removes more than 10 tracks is held back until the owner runs the sync by hand.

## Setup

For the owner.

1. Create an app at <https://developer.spotify.com/dashboard> with the Web API and the redirect URI `http://127.0.0.1:8888/callback`. The account needs Spotify Premium for an app in development mode.
2. From the repo root, run `python3 sync/authorize.py`. It needs the GitHub CLI (`gh`) signed in to the repo owner's account. It asks for the app's client id and secret and opens Spotify's page. After you approve, the browser can't connect to 127.0.0.1: paste its address into the terminal, and the script stores the secrets. Then run the Sync playlist workflow with dry_run ticked to see the plan.

The sign-in lasts 6 months. When a sync fails with "Spotify sign-in expired", run the command again, then re-run the latest sync.

## License

The scripts and workflows are under the [MIT License](LICENSE). The chart itself is Nashe Radio's; this repo matches it to Spotify tracks.
