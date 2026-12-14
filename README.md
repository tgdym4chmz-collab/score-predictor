# Score Predictor

A phone-friendly page that suggests scores for a weekly football prediction game (3 points
for an exact score, 1 for the right result, one game doubled).

Paste the fixtures from the email and the page:
- finds the games
- fills in the bookmakers' odds, shown UK-style (6/4, evs, 4/5)
- suggests a score for each game and which game to double
- writes a reply ready to copy.

## How it fits together

| Part | What it does |
|---|---|
| `index.html` | The page. Everything runs in your browser. |
| `scripts/update_data.py` | Collects odds and injury news, and saves them in `data/`. |
| `.github/workflows/update.yml` | Runs the script on a timetable (about 3 times a day) and publishes the site to GitHub Pages. |
| `data/odds.json` | Premier League and FA Cup odds: the median of UK bookmakers, from The Odds API. |
| `data/injuries.json` | Injury, doubt and suspension flags from the public Fantasy Premier League feed. |

Anything you type and the team names you confirm are stored **only in your browser**.

## One-off setup

1. **Make the repository public.** Settings → General → scroll to *Danger Zone* →
   *Change visibility* → *Public*. Free GitHub Pages needs this. Nothing personal is stored in the repository.
2. **Add the API key.** Settings → *Secrets and variables* → *Actions* → *New repository secret*.
   - Name: `ODDS_API_KEY`
   - Secret: your key from the-odds-api.com
3. **Switch on Pages.** Settings → *Pages* → under *Build and deployment*, set *Source* to **GitHub Actions**.
4. **Run it once.** Actions tab → *Update odds and publish* → *Run workflow*. When it shows a
   green tick, the site address appears on the run's *publish* step. It will look like
   `https://<your-username>.github.io/score-predictor/`.

## Odds API credits

The free plan gives 500 credits a month. The script:
- checks for upcoming games first, which costs nothing
- only buys odds for a competition that has games in the next 8 days (2 credits each time)
- stops completely at **360** credits in a month.

Expect roughly 150–220 credits in a normal month. The month's usage is saved in `data/odds.json` under `credits`.

## Prediction maths

1. The odds become percentages (using the exact prices; the fractions shown are the nearest standard UK price), with the bookmaker's margin taken out.
2. The page finds the expected goals for each side that best fit those percentages (and the over/under 2.5 price).
3. A Poisson model with the Dixon–Coles low-score adjustment gives the chance of every scoreline.
4. Each scoreline is ranked by expected points: chance of the right result + 2 × chance of the exact score.
5. The double goes on the game where the score you are actually sending is worth the most.

Injury flags are shown for information only and don't change the suggestions.
